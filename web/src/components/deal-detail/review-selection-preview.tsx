"use client";

import { useEffect, useState, type ReactNode } from "react";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import type { ReviewCoverageGroup, ReviewReadiness } from "@/lib/types";
import { readinessCheckLabels } from "./review-coverage";

export type ReviewSelection = {
  draft_id: string;
  expected_revision: number;
  paths: string[];
  candidate_ids: string[];
  coverage_groups: ReviewCoverageGroup[];
  finding_ids: string[];
  apply_return_crosscheck: boolean;
};

type Change<Key, Value> = { key: Key; label: string; before: Value; after: Value };
type ReadinessStatus = ReviewReadiness["checks"][number]["status"];
type ReturnKey = "cash_on_cash" | "target_irr" | "target_equity_multiple";
type DecisionPreview = {
  draft_id: string;
  revision: number;
  checks: Change<string, { status: ReadinessStatus; detail: string }>[];
  returns: Change<ReturnKey, { value: number | null; context: string }>[];
};
type PreviewState =
  | { status: "loading" | "stale" | "unavailable" }
  | { status: "ready"; preview: DecisionPreview };

export function ReviewSelectionActions({ dealId, selection, children }: {
  dealId: number;
  selection: ReviewSelection | null;
  children: ReactNode;
}) {
  return <div className="flex flex-wrap items-center gap-2">
    {children}
    {selection && <SelectionPreview key={JSON.stringify([dealId, selection])} dealId={dealId} selection={selection} />}
  </div>;
}

function SelectionPreview({ dealId, selection: initialSelection }: { dealId: number; selection: ReviewSelection }) {
  // This component is keyed by the full selection. Equivalent parent rerenders
  // preserve the request, while changes discard its result and cancel it.
  const [selection] = useState(initialSelection);
  const [view, setView] = useState<PreviewState>({ status: "loading" });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    async function loadPreview() {
      try {
        const result = await api.post<DecisionPreview>(`/api/deals/${dealId}/review/preview`, selection, {
          signal: controller.signal, timeoutMs: 15_000,
        });
        if (controller.signal.aborted) return;
        if (!Array.isArray(result?.checks) || !Array.isArray(result?.returns)) {
          setView({ status: "unavailable" });
        } else if (result.draft_id !== selection.draft_id || result.revision !== selection.expected_revision) {
          setView({ status: "stale" });
        } else {
          setView({ status: "ready", preview: result });
        }
      } catch (error) {
        if (!controller.signal.aborted) {
          setView({ status: (error as { status?: number })?.status === 409 ? "stale" : "unavailable" });
        }
      }
    }
    const timer = setTimeout(() => void loadPreview(), 300);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [dealId, selection, attempt]);

  if (view.status === "loading") return <p className="basis-full text-xs text-muted-foreground" role="status">Checking selections…</p>;
  if (view.status === "stale") return <p className="basis-full text-xs text-destructive" role="alert">The review changed. Reload to preview the current selections.</p>;
  if (view.status !== "ready") return <div className="flex basis-full flex-wrap items-center gap-2">
    <p className="text-xs text-destructive" role="alert">The preview could not be loaded.</p>
    <Button size="sm" type="button" variant="outline" onClick={() => {
      setView({ status: "loading" });
      setAttempt(current => current + 1);
    }}>Retry preview</Button>
  </div>;

  const { preview } = view;
  return <section aria-label="Decision preview" className="min-w-0 basis-full space-y-2 rounded-lg border border-border/70 p-3 text-xs">
    <h6 className="text-sm font-medium">Decision preview</h6>
    <ul className="divide-y divide-border/70">
      {preview.checks.map(({ key, label, before, after }) => <PreviewRow key={key} label={label}
        before={{ value: readinessCheckLabels[before.status], detail: before.detail }}
        after={{ value: readinessCheckLabels[after.status], detail: after.detail }} />)}
      {preview.returns.map(({ key, label, before, after }) => <PreviewRow key={key} label={label}
        before={{ value: returnValue(key, before.value), detail: before.context }}
        after={{ value: returnValue(key, after.value), detail: after.context }} />)}
    </ul>
    {!preview.returns.length && <p className="text-muted-foreground">No published return changes.</p>}
  </section>;
}

function returnValue(key: ReturnKey, value: number | null) {
  if (value == null) return "Withheld";
  const number = value.toLocaleString("en-US", { maximumFractionDigits: 6 });
  return number + (key === "target_equity_multiple" ? "×" : "%");
}

function PreviewRow({ label, before, after }: {
  label: string;
  before: { value: string; detail: string };
  after: { value: string; detail: string };
}) {
  return <li className="space-y-1 py-2">
    <p className="font-medium">{label}</p>
    <dl className="grid gap-2 sm:grid-cols-2">
      <div className="min-w-0 break-words">
        <dt className="text-muted-foreground">Current</dt>
        <dd><span>{before.value}</span>{before.detail && <p className="text-muted-foreground">{before.detail}</p>}</dd>
      </div>
      <div className="min-w-0 break-words">
        <dt className="text-muted-foreground">After applying</dt>
        <dd><span>{after.value}</span>{after.detail && <p className="text-muted-foreground">{after.detail}</p>}</dd>
      </div>
    </dl>
  </li>;
}
