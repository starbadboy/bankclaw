// Executed render probe for the Insights page: the source-regex tests cannot fail on runtime errors.
const assert = require("node:assert/strict");
const test = require("node:test");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const React = require("react");
const { renderToStaticMarkup } = require("react-dom/server");
const esbuild = require("esbuild");

global.window = global;
global.React = React;
require("./data.js");
const stub = (name) => (props) => React.createElement("i", { "data-stub": name }, props.bankId || null);
Object.assign(global, {
  Icon: stub("icon"), BankBadge: stub("bank"), CategoryChip: stub("chip"), StatBlock: stub("stat"),
  Sparkline: stub("spark"), Ring: stub("ring"), Bars: stub("bars"),
  getCatInfo: (id) => ({ id, name: id, glyph: "•" }),
});
const src = fs.readFileSync(path.join(__dirname, "page-insights.jsx"), "utf8");
vm.runInThisContext(esbuild.transformSync(src, { loader: "jsx" }).code, { filename: "page-insights.jsx" });

const today = new Date().toISOString().slice(0, 10);
const tx = (id, amount, category, description) => ({ id, date: `${today}T00:00:00.000Z`, amount, category, description, bank: "uob" });

test("insights renders the unmatched transfer and not the paired ones", () => {
  const html = renderToStaticMarkup(React.createElement(InsightsPage, { privacy: false, transactions: [
    tx(1, -40, "food", "KOUFU"),
    tx(2, -500, "transfer", "TO SAVINGS"), tx(3, 500, "transfer", "FROM CURRENT"),
    tx(4, -75, "transfer", "REVOLUT TOP-UP"),
  ] }));
  const [before, panel] = html.split("Unmatched transfers");
  assert.match(panel, /1 with no opposite row/);
  assert.match(panel, /REVOLUT TOP-UP/);
  assert.doesNotMatch(panel, /TO SAVINGS|FROM CURRENT/);
  assert.match(before, /KOUFU/);
  assert.doesNotMatch(before, /TO SAVINGS|REVOLUT TOP-UP/); // transfers are not merchants
});

test("insights renders with no transactions", () => {
  assert.ok(renderToStaticMarkup(React.createElement(InsightsPage, { privacy: false, transactions: [] })));
});
