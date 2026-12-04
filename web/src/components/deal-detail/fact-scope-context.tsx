import type { AnalysisFact, SourceFinding } from "@/lib/types";
import { EvidenceViewer } from "./evidence-viewer";

const dimensions = [
  ["scenario", "Strategy / scenario"],
  ["investor_class", "Investor class"],
  ["basis", "Basis"],
  ["period", "Period"],
  ["debt_phase", "Financing phase"],
  ["currency", "Currency"],
] as const;

function recorded(value?: string) {
  return Boolean(value?.trim() && !["unspecified", "unknown"].includes(value.trim().toLowerCase()));
}

export function FactScopeContext({ fact }: { fact?: AnalysisFact }) {
  if (!fact) return null;
  const relevant = fact.path.startsWith("target_returns.") && !["target_returns.primary_strategy", "target_returns.investor_class"].includes(fact.path)
    ? ["scenario", "investor_class", "basis", "period"]
    : fact.path === "deal_structure.minimum_investment" ? ["investor_class", "basis"]
    : /(?:^|\.)(?:debt_amount|construction_loan_amount|permanent_loan_amount|dscr|debt_service|annual_debt_service)$/.test(fact.path) ? ["debt_phase", "basis"] : [];
  const included = dimensions.filter(([key]) => recorded(fact.identity[key]));
  const missing = dimensions.filter(([key]) => relevant.includes(key) && !recorded(fact.identity[key])).map(([, label]) => label.toLowerCase());
  if (!included.length && !missing.length) return null;
  return <div className="mt-2 space-y-1 text-xs text-muted-foreground">
    {included.length > 0 && <dl className="flex flex-wrap gap-x-4 gap-y-1">
      {included.map(([key, label]) => <div key={key}><dt className="inline font-medium">{label}: </dt><dd className="inline">{fact.identity[key].replaceAll("_", " ")}</dd></div>)}
    </dl>}
    {missing.length > 0 && <p>Context not recorded: {missing.join(", ")}. Check the cited source before treating this as the same measure.</p>}
  </div>;
}

function recordedValue(fact: AnalysisFact) {
  if (fact.value == null) return "No value recorded";
  if (typeof fact.value === "string") return fact.value;
  if (Array.isArray(fact.value)) return fact.value.map(tier => `${tier.threshold}% hurdle: ${tier.lp_split}% LP / ${tier.gp_split}% GP`).join("; ");
  const value = fact.value.toLocaleString("en-US", { maximumFractionDigits: 6 });
  const { unit, currency } = fact.identity;
  if (unit === "percent") return value + "%";
  if (unit === "multiple") return value + "×";
  if (unit === "currency") return `${recorded(currency) ? currency + " " : ""}${value}`;
  return unit === "years" || unit === "months" ? `${value} ${unit}` : value;
}

export function FindingScopeContext({ finding, facts, pending = false }: {
  finding: SourceFinding;
  facts?: Record<string, AnalysisFact>;
  pending?: boolean;
}) {
  const paths = [...new Set(finding.related_paths ?? [])];
  return <div className="space-y-2 rounded-md border border-border/70 p-3 text-sm">
    <p className="font-medium">What this note applies to</p>
    {pending ? <p className="text-xs text-muted-foreground">Updated field values and context will appear when the saved analysis refreshes.</p>
      : paths.length === 0 ? <p className="text-xs text-muted-foreground">No field association is recorded. Check the cited text to identify which deal figures this note applies to.</p>
      : paths.map(path => {
        const fact = facts?.[path];
        return <div key={path} className="border-t border-border/70 pt-2 first:border-0">
          <p><span className="font-medium">{fact?.label ?? path}</span>{fact && <> · {recordedValue(fact)} <span className="text-xs text-muted-foreground">({fact.state === "manual" ? "analyst resolved" : fact.state})</span></>}</p>
          <p className="break-all text-xs text-muted-foreground">{path}</p>
          {fact ? <><FactScopeContext fact={fact} />
            <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-xs">
              {fact.evidence.map((source, index) => <EvidenceViewer key={`${source.document_id}-${index}`} source={source} />)}
              {fact.evidence.length === 0 && <p className="text-muted-foreground">No field citation recorded.</p>}
            </div>
          </> : <p className="mt-1 text-xs text-muted-foreground">No recorded value or field context is available.</p>}
        </div>;
      })}
  </div>;
}
