import Link from "next/link";
import type { DealAnalysis, ReviewCoverage, ReviewCoverageGroup } from "@/lib/types";

export const coverageLabels: Record<ReviewCoverageGroup, string> = {
  project_details: "Project details",
  construction_budget: "Construction budget",
  primary_return: "Primary return",
  scoring_inputs: "Scoring inputs",
};

const groupStates = {
  available: "Available",
  partial: "Partial coverage",
  needs_review: "Needs review",
  not_stated: "Not stated in the reviewed sources",
  not_applicable: "Not applicable",
};

const sourceStates = {
  read: "Sources read",
  partial: "Some source material could not be read",
  unread: "Some sources still need to be read",
  unknown: "Source reading has not been checked",
  no_documents: "Add the deal documents",
};

export const readinessCheckLabels = {
  checked: "Checked",
  incomplete: "Needs evidence",
  attention: "Check figures or context",
  not_stated: "Not stated in reviewed sources",
  not_applicable: "Not applicable",
};

type ReviewSource = ReviewCoverage["sources"]["documents"][number];

function sourceExceptions(coverage?: ReviewCoverage) {
  return coverage?.sources.documents.filter(document =>
    !document.reading_in_progress && (document.status !== "read" || document.issues.length > 0),
  ) ?? [];
}

function onlyReadingInProgress(coverage: ReviewCoverage | undefined, exceptions: ReviewSource[]) {
  return exceptions.length === 0 && Boolean(coverage?.sources.documents.some(document => document.reading_in_progress));
}

function SourceExceptions({ documents, dealId }: { documents: ReviewSource[]; dealId: number }) {
  return <ul className="space-y-2 text-xs">
    {documents.map(document => (
      <li key={document.id}>
        <Link href={`/deals/${dealId}?tab=documents#document-${document.id}`} className="break-words font-medium text-primary underline underline-offset-2">
          {document.filename || `Document ${document.id}`}
        </Link>
        {document.issues.length ? (
          <ul className="mt-0.5 space-y-0.5 text-muted-foreground">
            {document.issues.map((issue, index) => <li key={index}>{issue}</li>)}
          </ul>
        ) : <p className="mt-0.5 text-muted-foreground">Check whether this source was read.</p>}
      </li>
    ))}
  </ul>;
}

export function ReadinessChecks({ analysis, dealId, exceptionsOnly = false }: {
  analysis: DealAnalysis;
  dealId: number;
  exceptionsOnly?: boolean;
}) {
  const flaggedSources = sourceExceptions(analysis.review_coverage);
  const waitingForReading = onlyReadingInProgress(analysis.review_coverage, flaggedSources);
  const checks = (analysis.readiness?.checks ?? []).filter(check =>
    !exceptionsOnly || ((check.status === "incomplete" || check.status === "attention") &&
      !(check.key === "sources" && waitingForReading)));
  if (!checks.length) return null;
  return (
    <section aria-label={exceptionsOnly ? "Readiness exceptions" : "Readiness checks"} className="space-y-2">
      <h3 className="text-sm font-semibold">{exceptionsOnly ? "Readiness exceptions" : "Readiness checks"}</h3>
      <ul className="grid gap-2 sm:grid-cols-2">
        {checks.map(check => {
          const pending = check.key === "sources" && waitingForReading;
          const flaggedCheck = !pending && (check.status === "attention" || check.status === "incomplete");
          return <li key={check.key} className="min-w-0 rounded-lg border border-border/70 p-3 text-xs">
            <div className="flex flex-wrap items-baseline justify-between gap-1">
              <span className="font-medium">{check.label}</span>
              <span className={flaggedCheck ? "font-medium text-warning" : "text-muted-foreground"}>
                {pending ? "Reading sources…" : readinessCheckLabels[check.status]}
              </span>
            </div>
            {!pending && <p className="mt-1 text-muted-foreground">{check.detail}</p>}
            {flaggedCheck && check.paths.length > 0 && (
              <p className="mt-1 text-muted-foreground">{check.paths.map(path => analysis.facts[path]?.label ?? path.split(".").pop()?.replaceAll("_", " ")).join(", ")}</p>
            )}
            {exceptionsOnly && (check.key === "sources" && flaggedSources.length > 0 ? (
              <div className="mt-2"><SourceExceptions documents={flaggedSources} dealId={dealId} /></div>
            ) : <Link href={`/deals/${dealId}?tab=documents`} className="mt-1 inline-block text-primary underline">Check source documents</Link>)}
          </li>;
        })}
      </ul>
    </section>
  );
}

export function ReviewCoveragePanel({ coverage, dealId }: { coverage: ReviewCoverage; dealId: number }) {
  const flaggedSources = sourceExceptions(coverage);
  const sourceStatus = coverage.sources.status;
  const waitingForReading = onlyReadingInProgress(coverage, flaggedSources);
  const documentAction = sourceStatus === "read" && coverage.attention_count > 0
    ? { label: "Open document review", anchor: "#codex-review" }
    : sourceStatus === "no_documents" ? { label: "Add documents", anchor: "#deal-documents-upload" } : null;
  return (
    <section aria-label="Review coverage" className="mt-4 border-t border-border/70 pt-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h3 className="text-sm font-semibold">Review coverage</h3>
          <p className="mt-1 text-xs text-muted-foreground">{waitingForReading ? "Reading sources…" : sourceStates[sourceStatus]}</p>
        </div>
        {documentAction && (
          <Link href={`/deals/${dealId}?tab=documents${documentAction.anchor}`} className="text-xs font-medium text-primary underline underline-offset-2">
            {documentAction.label}
          </Link>
        )}
      </div>
      {flaggedSources.length > 0 && (
        <section aria-label="Source reading exceptions" className="mt-2 space-y-2 rounded-lg border border-border/70 p-3">
          <h4 className="text-xs font-medium">Source reading exceptions</h4>
          <SourceExceptions documents={flaggedSources} dealId={dealId} />
        </section>
      )}
      {coverage.groups.some(group => group.status === "available") && (
        <p className="mt-3 text-xs text-muted-foreground">Available means the group meets its minimum accepted source coverage.</p>
      )}
      <ul className="mt-3 grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
        {coverage.groups.map(group => (
          <li key={group.key} className="min-w-0 rounded-lg border border-border/70 bg-background/60 p-3 text-xs">
            <p className="font-medium">{group.label}</p>
            <p className={group.status === "partial" || group.status === "needs_review" ? "mt-1 font-medium text-warning" : "mt-1 text-muted-foreground"}>
              {groupStates[group.status]}
            </p>
            {(group.status === "not_stated" || group.status === "not_applicable") && group.action && (
              <p className="mt-1 text-muted-foreground">{group.action}</p>
            )}
            {group.missing.length > 0 && (group.status === "partial" || group.status === "needs_review") && (
              <p className="mt-1 text-muted-foreground">{group.missing.join(", ")}</p>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}
