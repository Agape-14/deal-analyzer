const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const vm = require("node:vm");
const React = require("react");
const { renderToStaticMarkup } = require("react-dom/server");
const ts = require("typescript");

const sourceLink = ({ source }) => React.createElement("a", {
  href: `/api/deals/documents/${source.document_id}/file#page=${source.page}`,
}, `${source.document_name} · page ${source.page}`);
const dependencies = {
  "react": React,
  "./evidence-viewer": { EvidenceViewer: sourceLink },
  "next/link": ({ children, ...props }) => React.createElement("a", props, children),
  "next/navigation": { useRouter: () => ({ refresh() {} }) },
  "@/lib/auth-client": { useCurrentUser: () => ({ isAnalyst: false }) },
  "@/components/ui/card": { Card: ({ children, ...props }) => React.createElement("div", props, children) },
};

function load(file) {
  const context = vm.createContext({ exports: {}, require: name => dependencies[name] ?? (
    ["react/jsx-runtime", "react/jsx-dev-runtime"].includes(name) ? require(name) : {}
  ) });
  vm.runInContext(ts.transpileModule(readFileSync(join(__dirname, "../src/components/deal-detail", file), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  }).outputText, context);
  return context.exports;
}
const scope = load("fact-scope-context.tsx");
dependencies["./fact-scope-context"] = scope;
const { SourceFindings } = load("source-findings.tsx");
const { RowSourceDetails } = load("review-draft-panel.tsx");

function fact(path, overrides = {}) {
  return { path, label: "Hypothetical sale IRR", value: 15, state: "checked", evidence: [],
    identity: { unit: "percent", scenario: "optional_sale", investor_class: "New Class B", basis: "Original invested capital", period: "2032", debt_phase: "unspecified", currency: "USD" },
    ...overrides };
}

test("Questions show exact competing periods and the associated field scope before editing", () => {
  const path = "target_returns.sale_scenario.target_irr";
  const finding = { id: "quarter-conflict", kind: "conflict", title: "Sale quarter differs", detail: "Confirm the modeled exit quarter.", status: "current", related_paths: [path], evidence: [
    { document_id: 91, document_name: "Offering 2025-03-21.pdf", page: 4, excerpt: "Hypothetical sale Q1 2032: 15% IRR." },
    { document_id: 91, document_name: "Offering 2025-03-21.pdf", page: 6, excerpt: "Hypothetical sale Q4 2032: 15% IRR." },
  ] };
  const html = renderToStaticMarkup(React.createElement(SourceFindings, { deal: { id: 8, revision: 3, analysis: { facts: { [path]: fact(path) }, findings: [finding] } } }));
  assert.match(html, /What this note applies to/);
  assert.match(html, /Hypothetical sale IRR[^]*15%[^]*checked/);
  assert.match(html, /Strategy \/ scenario:[^]*optional sale/);
  assert.match(html, /Investor class:[^]*New Class B/);
  assert.match(html, /Basis:[^]*Original invested capital/);
  assert.match(html, /Period:[^]*2032/);
  assert.match(html, /<blockquote[^>]*>Hypothetical sale Q1 2032/);
  assert.match(html, /<blockquote[^>]*>Hypothetical sale Q4 2032/);
  assert.match(html, /an amendment can update only some deal figures/);
  assert.doesNotMatch(html, /Preferred source saved|Checked value applied/);
});

test("scope gaps stay visible without applying a different class or filling missing context", () => {
  const value = fact("target_returns.hold_scenario.cash_on_cash", {
    value: null, state: "missing",
    identity: { unit: "percent", scenario: "hold", investor_class: "unspecified", basis: "unknown", period: "", debt_phase: "unspecified", currency: "USD" },
  });
  const html = renderToStaticMarkup(React.createElement(scope.FactScopeContext, { fact: value }));
  assert.match(html, /Context not recorded: investor class, basis, period/);
  assert.doesNotMatch(html, /New Class B|2032|19\.25%/);
  const minimum = renderToStaticMarkup(React.createElement(scope.FindingScopeContext, {
    finding: { related_paths: ["deal_structure.minimum_investment"] }, facts: { "deal_structure.minimum_investment": fact("deal_structure.minimum_investment", {
      label: "One-share commitment", value: 200125, state: "manual", identity: { unit: "currency", currency: "USD" },
    }) },
  }));
  assert.match(minimum, /USD 200,125[^]*analyst resolved/);
  assert.match(minimum, /Context not recorded: investor class, basis/);
  assert.doesNotMatch(minimum, /19\.25%|3,200,000/);
});

test("unassociated notes and pending refreshed analysis expose scope gaps instead of stale values", () => {
  const unassociated = renderToStaticMarkup(React.createElement(scope.FindingScopeContext, { finding: {} }));
  assert.match(unassociated, /No field association is recorded/);
  const path = "deal_structure.permanent_loan_amount";
  const pending = renderToStaticMarkup(React.createElement(scope.FindingScopeContext, { finding: { related_paths: [path] }, pending: true, facts: { [path]: fact(path, { value: 1234567 }) } }));
  assert.match(pending, /when the saved analysis refreshes/);
  assert.doesNotMatch(pending, /1,234,567/);
});

test("draft rows show original PDF checks and recovered origin without suggesting approval", () => {
  const html = renderToStaticMarkup(React.createElement(RowSourceDetails, { issue: "Check the printed number.", row: {
    recovered: true, context: {}, evidence: { source_doc_id: 92, source_document_hash: "a".repeat(64), source_page: 7,
      source_pdf_status: "needs_review", source_pdf_note: "The original page has a different number." },
  } }));
  assert.match(html, /Found by the missing-field scan/);
  assert.match(html, /Original PDF · needs review/);
  assert.match(html, /The original page has a different number/);
  assert.match(html, /href="\/api\/deals\/documents\/92\/file#page=7"/);
  assert.doesNotMatch(html, /approved|verified/);
});

test("flagged workbook cells link the original and saved formula results retain their limitation", () => {
  const row = { context: {}, evidence: { source_doc_id: 93, source_document_hash: "b".repeat(64), source_sheet: "Forecast", source_cell: "G18",
    source_cell_status: "unsupported_formula", source_cell_note: "This formula uses an external workbook." } };
  const html = renderToStaticMarkup(React.createElement(RowSourceDetails, { row, issue: "" }));
  assert.match(html, /Workbook cell · formula needs review/);
  assert.match(html, /Forecast G18/);
  assert.match(html, /href="\/api\/deals\/documents\/93\/file"/);
  assert.match(html, /Download original/);
  const cached = renderToStaticMarkup(React.createElement(RowSourceDetails, { issue: "", row: { ...row, evidence: { ...row.evidence,
    source_cell_status: "cached_formula", source_cell_note: "The saved formula result agrees; the workbook was not recalculated." } } }));
  assert.match(cached, /saved formula result checked/);
  assert.match(cached, /was not recalculated/);
  assert.doesNotMatch(cached, /formula verified|formula recalculated/);
});
