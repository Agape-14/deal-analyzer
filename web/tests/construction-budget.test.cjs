const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const { test } = require("node:test");
const vm = require("node:vm");
const ts = require("typescript");

const context = vm.createContext({ exports: {}, require: () => ({}) });
vm.runInContext(ts.transpileModule(readFileSync(path.join(__dirname, "../src/components/deal-detail/review-queue.tsx"), "utf8"), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
}).outputText, context);
const { buildReviewItems } = context.exports;

function mathDeal(check, difference) {
  return { metrics: { construction_costs: { interim_noi_adjustment: -10_000 } },
    scores: { data_quality: { math_summary: { blocking: [{ check, difference }] } } } };
}

test("construction budget questions expose signed adjustments and financing inputs", () => {
  const [item] = buildReviewItems(mathDeal("Cost Components ≈ Total Project Cost", "The budget adjustments and costs use different source scopes."));
  assert.equal(item.area, "Construction");
  const noi = item.inputs.find(input => input.path === "construction_costs.interim_noi_adjustment");
  assert.equal(noi.label, "Interim NOI adjustment (signed)");
  assert.equal(noi.format, "money");
  assert.equal(noi.value, -10_000);
  for (const name of ["financing_costs", "land_and_design_carry_costs", "total_project_cost"]) {
    assert.ok(item.inputs.some(input => input.path === `construction_costs.${name}`));
  }
  assert.ok(!item.inputs.some(input => input.path === "construction_costs.development_cost_before_financing"));
});

test("funding questions expose the reviewed development subtotal alongside the draw", () => {
  const [item] = buildReviewItems(mathDeal("Total Project Cost = Equity + Debt", "A source-supported funding bridge is required."));
  assert.equal(item.area, "Capital Stack");
  assert.ok(item.inputs.some(input => input.path === "deal_structure.construction_loan_amount"));
  const subtotal = item.inputs.find(input => input.path === "construction_costs.development_cost_before_financing");
  assert.equal(subtotal.label, "Development cost before financing");
});
