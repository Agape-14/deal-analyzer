const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const vm = require("node:vm");
const React = require("react");
const { renderToStaticMarkup } = require("react-dom/server");
const ts = require("typescript");

const source = readFileSync(join(__dirname, "../src/components/deal-detail/review-coverage.tsx"), "utf8");
const { outputText } = ts.transpileModule(source, { compilerOptions: {
  module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022,
  jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true,
} });
const context = vm.createContext({ exports: {}, require: name => name === "next/link"
  ? ({ children, ...props }) => React.createElement("a", props, children)
  : require(name) });
vm.runInContext(outputText, context);
const { ReadinessChecks, ReviewCoveragePanel } = context.exports;

test("coverage links each actual source exception to the right document", () => {
  const coverage = { sources: { status: "partial", documents: [
    { id: 1, filename: "Offering.pdf", status: "partial", issues: ["Page 4 had no readable text."] },
    { id: 2, filename: "Forecast.xlsx", status: "partial", issues: ["Recalculate and save the workbook."] },
    { id: 3, filename: "Readable.pdf", status: "read", issues: [] },
  ] }, groups: [{ key: "project_details", label: "Project details", status: "available", missing: [], action: "" }], attention_count: 0 };
  const html = renderToStaticMarkup(React.createElement(ReviewCoveragePanel, { coverage, dealId: 7 }));
  assert.match(html, /\?tab=documents#document-1[^]*Page 4 had no readable text/);
  assert.match(html, /\?tab=documents#document-2[^]*Recalculate and save the workbook/);
  assert.match(html, /Available means the group meets its minimum accepted source coverage/);
  assert.doesNotMatch(html, /Readable\.pdf|document-3/);
  const analysis = { review_coverage: coverage, facts: {}, readiness: { checks: [
    { key: "sources", label: "Document reading", status: "incomplete", detail: "Check documents.", paths: [] },
  ] } };
  const exceptions = renderToStaticMarkup(React.createElement(ReadinessChecks, { analysis, dealId: 7, exceptionsOnly: true }));
  assert.match(exceptions, /\?tab=documents#document-1[^]*Offering\.pdf/);
  assert.match(exceptions, /\?tab=documents#document-2[^]*Forecast\.xlsx/);
});

test("pending reading does not ask the analyst to inspect a source", () => {
  const coverage = { sources: { status: "unread", documents: [
    { id: 1, filename: "Queued.pdf", status: "unread", issues: [], reading_in_progress: true },
  ] }, groups: [], attention_count: 0 };
  const analysis = { review_coverage: coverage, facts: {}, readiness: { checks: [
    { key: "sources", label: "Document reading", status: "incomplete", detail: "Check documents.", paths: [] },
  ] } };
  const html = renderToStaticMarkup(React.createElement(ReviewCoveragePanel, { coverage, dealId: 7 }));
  assert.match(html, /Reading sources…/);
  assert.doesNotMatch(html, /Queued\.pdf|Source reading exceptions/);
  assert.equal(renderToStaticMarkup(React.createElement(ReadinessChecks, { analysis, dealId: 7, exceptionsOnly: true })), "");
});
