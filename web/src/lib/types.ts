import type { FinancingAnalysis } from './financing-measures';

export type DealStatus = "reviewing" | "interested" | "passed" | "committed" | "closed";

export interface DealSummary {
  id: number;
  revision?: number;
  analysis?: DealAnalysis;
  developer_id: number | null;
  developer_name: string;
  project_name: string;
  location: string;
  city: string;
  state: string;
  property_type: string;
  status: DealStatus;
  overall_score: number | null;
  target_irr: number | null;
  target_equity_multiple: number | null;
  target_cash_on_cash?: number | null;
  minimum_investment: number | null;
  notes: string;
  created_at: string;
  quality?: DealQualitySummary | DataQualityGate;
  scores?: Partial<DealScores>;
}

export interface AnalysisFact {
  path: string;
  label: string;
  value: number | string | Array<{ threshold: number; lp_split: number; gp_split: number }> | null;
  state: "reported" | "checked" | "calculated" | "disputed" | "missing" | "manual" | "unclassified";
  reason: string;
  identity: { metric: string; unit: string; scenario: string; investor_class: string; basis: string; debt_phase: string; period: string; currency: string };
  evidence: Array<{ document_id: number; document_name: string; content_hash: string; page?: number; sheet?: string; cell?: string; excerpt?: string;
    table_index?: number; table_row?: number; table_column?: number; column_label?: string | null }>;
  dependencies: string[];
  formula?: string;
  alternatives: unknown[];
  locked: boolean;
}

export interface AnalysisQuestion {
  id: string;
  area: string;
  title: string;
  impact: string;
  issues: Array<{ path: string; reason: string; state: string }>;
}

export interface ReturnSchedule {
  investor_class: string;
  equity_basis: string;
  period_basis: string;
  assumptions: string;
  rows: Array<{ year: number; cash_on_cash_pct: number | null; note: string; source_excerpt: string; source_cell?: string | null }>;
  evidence: AnalysisFact["evidence"];
}

export type ReviewCoverageGroup = "project_details" | "construction_budget" | "primary_return" | "scoring_inputs";
export type ReviewSourceStatus = "read" | "partial" | "unread" | "unknown" | "no_documents";

export interface ReviewCoverage {
  sources: {
    status: ReviewSourceStatus;
    documents: Array<{ id: number; filename: string; status: ReviewSourceStatus; issues: string[]; reading_in_progress?: boolean }>;
  };
  groups: Array<{
    key: ReviewCoverageGroup;
    label: string;
    status: "available" | "partial" | "needs_review" | "not_stated" | "not_applicable";
    accepted_paths: string[];
    reported_paths: string[];
    missing: string[];
    action: string;
  }>;
  attention_count: number;
}

export interface ReviewReadiness {
  checks: Array<{
    key: "sources" | "funding" | "budget" | "returns";
    label: string;
    status: "checked" | "incomplete" | "attention" | "not_stated" | "not_applicable";
    detail: string;
    paths: string[];
  }>;
  attention_count: number;
}

export interface SourceFinding {
  id: string;
  kind: "conflict" | "source_note";
  title: string;
  detail: string;
  evidence: AnalysisFact["evidence"];
  related_paths?: string[];
  status: "current" | "needs_review" | "resolved";
  decision?: {
    text: string;
    at: string;
    by: string;
    action?: "prefer_source" | "apply_value" | "keep_open" | "record_note" | "acknowledge";
    source_index?: number;
    applied?: FindingValue;
  };
}

export interface FindingValue {
  path: string;
  label: string;
  value: number | string;
  unit: string;
  context: Partial<Pick<AnalysisFact["identity"], "scenario" | "investor_class" | "basis" | "debt_phase" | "period" | "currency">>;
}

export interface ReturnCrosscheck {
  status: "current" | "needs_review";
  scenario: "hold" | "sale";
  investor_class: string;
  basis?: string | null;
  currency: string;
  calculation_basis: string;
  annual_irr_pct: number | null;
  cash_flow_multiple: number | null;
  rows: Array<{
    year: number;
    label?: string;
    amount: number;
    flow_scope: "unspecified" | "operating" | "capital_event" | "refinance" | "sale";
    date_label?: string | null;
    flow_scope_label?: string;
    evidence?: AnalysisFact["evidence"];
    event_evidence?: AnalysisFact["evidence"];
  }>;
  warnings: string[];
  evidence: AnalysisFact["evidence"];
}

export interface DealAnalysis {
  schema_version: number;
  version: number;
  input_hash: string;
  created_at?: string;
  status: "questions" | "ready";
  primary_strategy: string;
  investor_class: string;
  facts: Record<string, AnalysisFact>;
  financing?: FinancingAnalysis;
  questions: AnalysisQuestion[];
  returns: CanonicalReturnSummary;
  return_schedule?: ReturnSchedule | null;
  review_coverage?: ReviewCoverage;
  readiness?: ReviewReadiness;
  findings?: SourceFinding[];
  return_crosscheck?: ReturnCrosscheck | null;
  coverage: { accepted: number; checked: number; manual: number; calculated: number; total: number };
  unclassified_paths: string[];
}

export interface Developer {
  id: number;
  name: string;
  contact_name: string;
  contact_email: string;
  phone: string;
  track_record: string;
  notes: string;
  deal_count: number;
  created_at: string | null;
}

export interface Investment {
  id: number;
  developer_id?: number | null;
  residual_value?: number | null;
  valuation_date?: string | null;
  source_analysis_version?: number | null;
  source_analysis_input_hash?: string | null;
  terms_context?: Record<string, Record<string, unknown>> | null;
  forecast_snapshot?: InvestmentForecast | null;
  terms_overrides?: Record<string, InvestmentTermOverride> | null;
  deal_id: number | null;
  deal_name: string | null;
  project_name: string;
  sponsor_name: string;
  investment_date: string | null;
  amount_invested: number;
  shares: number;
  investment_class: string;
  preferred_return: number | null;
  projected_irr: number | null;
  projected_equity_multiple: number | null;
  projected_cash_on_cash?: number | null;
  hold_period_years: number | null;
  status: "active" | "exited" | "defaulted" | "pending";
  exit_date: string | null;
  exit_amount: number | null;
  notes: string;
  created_at: string | null;
  total_distributions: number;
  total_returned: number;
  actual_multiple: number;
  actual_coc: number;
  net_profit: number;
  distributions: Distribution[];
  distribution_ledger?: Distribution[];
}

export interface InvestmentForecast {
  schema_version: number;
  captured_at: string;
  deal_id: number;
  deal_revision: number;
  analysis_version: number;
  analysis_input_hash: string;
  analysis_created_at?: string | null;
  app_commit: string;
  primary_strategy?: string | null;
  terms: Record<string, number | string | null>;
  returns: CanonicalReturnSummary;
  facts: Record<string, AnalysisFact>;
  return_schedule: ReturnSchedule | null;
}

export interface InvestmentTermOverride {
  previous_value: string | number | null;
  value: string | number | null;
  baseline_value: string | number | null;
  recorded_at: string;
  reason: string;
  source: "manual";
  investor_class?: string | null;
  history: Array<{ previous_value: string | number | null; value: string | number | null; recorded_at: string; reason: string; source: "manual"; investor_class?: string | null }>;
}

export interface Distribution {
  id: number;
  date: string | null;
  amount: number;
  dist_type: string;
  period: string;
  notes: string;
  revision?: number;
  deleted_at?: string | null;
  history?: Array<{ action: string; revision: number; recorded_at: string; previous: Record<string, unknown> }>;
}

export interface PortfolioSummary {
  total_invested: number;
  total_distributions: number;
  total_exit_proceeds: number;
  total_returned: number;
  net_profit: number;
  overall_multiple: number;
  active_investments: number;
  exited_investments: number;
  total_investments: number;
}

export interface InvestmentPerformance {
  investment_id: number;
  invested: number;
  total_distributions: number;
  exit_amount: number;
  additional_exit_proceeds?: number;
  total_returned: number;
  net_profit: number;
  multiple: number;
  dpi: number;
  tvpi: number | null;
  residual_value?: number | null;
  valuation_date?: string | null;
  valuation_available?: boolean;
  irr: number | null;
  years_held: number | null;
  projected_irr: number | null;
  projected_multiple: number | null;
  irr_vs_projected: number | null;
  cashflow_count: number;
  cumulative_timeseries: Array<{
    date: string;
    cumulative_distributions: number;
    cumulative_multiple: number;
    is_exit?: boolean;
  }>;
}

export interface PortfolioAnalytics {
  summary: PortfolioSummary & { overall_irr_pct: number | null; investment_count: number; dpi?: number; tvpi?: number | null; residual_value?: number | null; valuation_date?: string | null; valuation_complete?: boolean; active_position_count?: number; valued_position_count?: number };
  per_investment: InvestmentPerformance[];
  by_status: Array<{ name: string; count: number; invested: number; returned: number; share_pct: number; multiple: number }>;
  by_sponsor: Array<{ name: string; count: number; invested: number; returned: number; share_pct: number; multiple: number }>;
  timeseries: Array<{ date: string; cumulative_invested: number; cumulative_returned: number; net_position: number; multiple: number }>;
  top_performers: InvestmentPerformance[];
  bottom_performers: InvestmentPerformance[];
}

/* ------------------------------------------------------------------ */
/*  Deal detail                                                       */
/* ------------------------------------------------------------------ */

export interface DealDocument {
  source_role?: "active" | "alternative" | "superseded";
  superseded_by_id?: number | null;
  duplicate_of_id?: number | null;
  same_name_different_content?: boolean;
  included_in_review?: boolean;
  version_note?: string;
  id: number;
  filename: string;
  doc_type: "offering_memo" | "proforma" | "market_study" | "other" | string;
  page_count: number;
  upload_date: string;
  has_text: boolean;
  extraction_quality?: {
    numeric_diagnostics?: Array<{
      code: string;
      page: number;
      row_label?: string | null;
      column_label?: string | null;
      native_token: string;
      corroborating_token?: string | null;
    }>;
    warnings?: string[];
    quality_score: number | null;
    ocr_pages: number;
    empty_pages: number[];
  } | null;
}

/* --- Data integrity primitives (mirror app/services/data_integrity.py) --- */

export interface FieldProvenance {
  source?: "extraction" | "verification" | "manual" | "calculated" | string;
  source_doc_id?: number | null;
  source_doc_name?: string;
  source_page?: number | null;
  source_sheet?: string | null;
  source_cell?: string | null;
  source_range?: string | null;
  formula?: string | null;
  document_kind?: "pdf" | "spreadsheet" | "csv" | string;
  extracted_at?: string;
  confidence?: number | null;
  verified_at?: string | null;
  status?: "extracted" | "confirmed" | "wrong" | "unverifiable" | "calculated" | "missing" | "manual" | "stale" | string;
  conflict?: Array<{ doc_id: number; doc_name: string; value: unknown }> | null;
  locked?: boolean;
  verification_source?: string;
  verification_note?: string;
  // Populated by apply_corrections when /verify?auto_correct=true
  // replaces a wrong value. The UI shows "corrected from X" and
  // offers a revert.
  previous_value?: unknown;
  corrected_value?: unknown;
  correction_source?: string;
  correction_note?: string;
}

export interface DealQualitySummary {
  total_fields: number;
  verified: number;
  extracted: number;
  calculated: number;
  manual: number;
  conflicting: number;
  locked: number;
  wrong: number;
  unverifiable: number;
  last_extracted_at: string | null;
  last_verified_at?: string | null;
  confidence?: number | null;
  data_quality?: DataQualityGate;
}

export interface DataQualityGate {
  stage: string;
  can_score: boolean;
  confidence_score: number;
  verified_at?: string | null;
  critical_fields?: Array<{
    path: string;
    actual_path?: string;
    label: string;
    present: boolean;
    status: string;
    verified: boolean;
    severity: "ok" | "review" | "blocker" | string;
    reason?: string | null;
  }>;
  critical_summary?: {
    total: number;
    missing: number;
    unverified: number;
    conflicted: number;
    bad: number;
    review_only?: number;
    verified: number;
  };
  math_summary?: {
    pass: number;
    fail: number;
    warn: number;
    info: number;
    total: number;
    blocking?: Array<{ check?: string; difference?: string; formula?: string }>;
  };
  confidence_breakdown?: {
    critical_field_score?: number;
    broad_verification_score?: number;
    math_failures?: number;
    math_warnings?: number;
  };
  confidence_explanations?: Array<{
    severity?: "blocker" | "warning" | "info" | "success" | string;
    label: string;
    detail?: string;
    action?: string;
    count?: number;
  }>;
  next_actions?: string[];
}

export interface PipelineStatus {
  run_id?: number | null;
  status?: "idle" | "running" | "extract_complete" | "verify_complete" | "complete" | "failed" | string;
  step?: "idle" | "extract" | "verify" | "score" | string;
  message?: string;
  error?: string | null;
  error_kind?: "ai_quota" | "ai_rate_limit" | "ai_temporarily_unavailable" | "ai_provider" | "unknown" | string | null;
  started_at?: string | null;
  updated_at?: string | null;
  finished_at?: string | null;
  progress_pct?: number | null;
  estimated_total_seconds?: number | null;
}

export interface PipelineRun {
  id: number;
  deal_id: number;
  status: string;
  current_step: string;
  trigger: string;
  message?: string;
  error?: string | null;
  steps?: Array<Record<string, unknown>>;
  summary?: Record<string, unknown>;
  started_at?: string | null;
  updated_at?: string | null;
  finished_at?: string | null;
}

export interface CanonicalReturnSummary {
  primary_strategy?: string | null;
  target_irr?: number | string | null;
  target_irr_path?: string | null;
  target_equity_multiple?: number | string | null;
  target_equity_multiple_path?: string | null;
  cash_on_cash?: number | string | null;
  cash_on_cash_path?: string | null;
}

export interface ValidationFlag {
  severity: "red" | "yellow" | "green" | string;
  category: string;
  message: string;
}

export interface ScoreCategory {
  score: number | null;
  weight: number;
  notes: string;
  supported_inputs?: string[];
  missing_inputs?: string[];
  status?: "supported" | "unavailable";
  schedule_calculation?: ReturnScheduleCalculation;
}

export interface ReturnScheduleCalculation {
  value: number;
  label: string;
  identity: AnalysisFact["identity"];
  formula: string;
  included_years: number[];
  unavailable_years: number[];
  excluded_one_off_years: number[];
  evidence: AnalysisFact["evidence"];
  method: string;
}

export interface DealScores {
  overall: number | null;
  provisional_overall?: number | null;
  coverage?: { supported_categories: number; total_categories: number };
  data_quality?: DataQualityGate;
  comparison_basis?: Record<string, {signature: string | null; inputs: string[]}>;
  returns: ScoreCategory;
  market: ScoreCategory;
  structure: ScoreCategory;
  risk: ScoreCategory;
  financials: ScoreCategory;
  underwriting: ScoreCategory;
  sponsor: ScoreCategory;
}

/** The full metrics blob. All fields optional - the backend fills them
 * progressively via AI extraction. Kept as nullable to match reality. */
export interface DealMetrics {
  deal_structure?: Record<string, unknown>;
  target_returns?: Record<string, unknown>;
  project_details?: Record<string, unknown>;
  construction_costs?: Record<string, unknown>;
  financial_projections?: Record<string, unknown>;
  market_location?: Record<string, unknown>;
  risk_assessment?: Record<string, unknown>;
  underwriting_checks?: Record<string, unknown>;
  sponsor_evaluation?: Record<string, unknown>;
  market_research?: Record<string, unknown>;
  validation_flags?: ValidationFlag[];
  _canonical_returns?: CanonicalReturnSummary;
}

export interface DealDetail extends DealSummary {
  documents: DealDocument[];
  metrics: DealMetrics & {
    _provenance?: Record<string, FieldProvenance>;
    _locks?: Record<string, boolean>;
    _verification?: {
      verified_at?: string;
      confidence?: number | null;
      totals?: Record<string, number>;
    };
    _extraction_history?: Array<{ at: string; changes: string[]; doc_count: number; conflicts: string[] }>;
    _data_quality?: DataQualityGate;
    _pipeline?: PipelineStatus;
    _review_resolutions?: Record<string, unknown>;
    _field_history?: Array<{
      path: string;
      old_value?: unknown;
      new_value?: unknown;
      action?: string;
      locked?: boolean;
      at?: string;
      user?: string;
    }>;
    _math_checks?: {
      checked_at?: string;
      summary?: DataQualityGate["math_summary"];
      results?: Array<Record<string, unknown>>;
    };
  };
  scores: Partial<DealScores>;
  quality?: DealQualitySummary | DataQualityGate;
  lat?: number | null;
  lng?: number | null;
}

/* Cashflow + Waterfall */

export interface CashflowYear {
  year: number;
  duration_years?: number;
  gross_revenue: number;
  expenses: number;
  noi: number;
  debt_service: number;
  cash_flow: number;
}

export interface LpCashflowRow {
  year: number;
  type: "investment" | "distribution" | "sale_proceeds" | string;
  amount: number;
  cumulative: number;
}

export interface CashflowResponse {
  status?: "unavailable" | "illustrative";
  message?: string;
  missing_inputs?: string[];
  project_level: CashflowYear[];
  lp_level: LpCashflowRow[];
  summary: {
    invested_equity?: number;
    total_operating_cashflow?: number;
    exit_value?: number;
    exit_equity?: number;
    total_return_to_equity?: number;
    equity_multiple?: number;
    years_modeled?: number;
  };
  assumptions?: Record<string, unknown>;
}

/** Per the real backend, a waterfall tier uses `lp_amount` / `gp_amount` and
 * a `total`. `your_amount` is non-null when the user passes `?investment=`. */
export interface WaterfallTier {
  name: string;
  total: number;
  lp_amount: number;
  gp_amount: number;
  lp_pct: number;
  gp_pct: number;
  your_amount: number | null;
}

export interface WaterfallResponse {
  status?: "unavailable" | "illustrative";
  message?: string;
  tiers: WaterfallTier[];
  totals: {
    total_distributed: number;
    lp_total: number;
    gp_total: number;
    lp_pct: number;
    gp_pct: number;
    your_total?: number | null;
  };
}

export interface MathCheck {
  name: string;
  status: "pass" | "fail" | "warn" | "info" | string;
  actual?: number | string | null;
  expected?: number | string | null;
  message: string;
}

export interface MathCheckResponse {
  checks: MathCheck[];
  summary: { pass: number; fail: number; warn: number; info: number; total: number };
}

export interface ChatMessage {
  id: number;
  role: "user" | "assistant";
  content: string;
  created_at: string;
  analysis_version?: number | null;
  answer_kind?: string | null;
  stale?: boolean;
  references?: Array<{ path: string; state: string; evidence: AnalysisFact["evidence"] }>;
}

/* ------------------------------------------------------------------ */
/*  Location intelligence                                             */
/* ------------------------------------------------------------------ */

export type PoiCategory =
  | "apartments"
  | "restaurants"
  | "grocery"
  | "transit"
  | "schools"
  | "healthcare"
  | "parks"
  | "employers";

export interface Poi {
  id: string;
  lat: number;
  lng: number;
  name: string;
  category: PoiCategory | string;
  tags: Record<string, string>;
  distance_m: number;
}

export interface HudFmr {
  zip: string;
  year?: number | string;
  metro?: string | null;
  county?: string | null;
  rents: {
    studio?: number | null;
    br1?: number | null;
    br2?: number | null;
    br3?: number | null;
    br4?: number | null;
  };
}

export interface LocationBundle {
  lat: number | null;
  lng: number | null;
  radius_m: number;
  categories: Partial<Record<PoiCategory | string, Poi[]>>;
  category_errors?: Record<string, string>;
  fmr: HudFmr | null;
  display_name: string | null;
  fetched_at: number;
  error?: string;
}
