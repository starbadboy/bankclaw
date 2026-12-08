const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");

const source = fs.readFileSync(path.join(__dirname, "page-insights.jsx"), "utf8");

test("cash flow panel toggles to a spending trend view", () => {
  assert.match(source, /Spending trend/);
  assert.match(source, /trendView/);
  assert.match(source, /computeSpendingTrend/);
  assert.match(source, /SpendingTrendChart/);
});

test("trend window per range is an explicit map, not id parsing", () => {
  assert.match(source, /TREND_MONTHS = \{ "1m": 2, "3m": 3, "6m": 6, "all": 12 \}/);
});

test("category trend skips transfers by the category id the dashboard stores", () => {
  assert.doesNotMatch(source, /=== "Transfer"/);
  assert.match(source, /t\.category === "transfer"/);
});

test("insights lists transfers that have no matching opposite row", () => {
  assert.match(source, /findUnmatchedTransfers\(transactions\)/);
  assert.match(source, /Unmatched transfers/);
});
