/* Compare the JavaScript search with every case in the independent Python grid. */
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const cases = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const box = { cases, assert };
const source = fs.readFileSync(path.join(__dirname, "solver.js"), "utf8");
vm.runInNewContext(
  source +
    `
for (const c of cases.checks) {
  const base=cases.orders.find(o=>o.id===c.order);
  for (const style of Object.keys(ranking)) {
    const current={...base,style,stock:c.snapshot,minKg:c.minKg};
    const {plans}=trial(current,cases.lots,cases.stepKg);
    assert.equal(plans.length,c.count);
    if (plans.length) {
      assert.equal(plans[0].weights.join(","),c.top[style].weights.join(","));
      assert.ok(Math.abs(plans[0].cost-c.top[style].cost)<1e-8);
      assert.ok(Math.abs(plans[0].error-c.top[style].error)<1e-8);
    }
  }
}`,
  box,
);
console.log("54 browser order, inventory and objective comparisons passed.");
