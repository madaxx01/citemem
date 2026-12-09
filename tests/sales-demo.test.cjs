const { test } = require("node:test");
const assert = require("node:assert/strict");

global.window = {};
require("../site/engine.js");

test("account updates replace the right detail and retain its source history", () => {
  require("../site/sales-fixtures.js");
  const { MemorySim, salesCases, applySalesMessage } = window.CiteMemSite;
  const sim = new MemorySim();
  const expected = [
    ["proposal", "recipient", "Jordan Lee", "Priya Shah", "Friday"],
    ["quote", "quantity", "12 seats", "30 seats", "annual"],
    ["renewal", "owner", "Maya Chen", "Alex Reed", "March 31"],
  ];
  for (const [id, key, before, after, retained] of expected) {
    const account = salesCases.find(item => item.id === id);
    applySalesMessage(sim, account, 0);
    applySalesMessage(sim, account, 1);
    const history = sim.history(id, account.name, key);
    assert.deepEqual(history.map(r => r.text), [before, after]);
    assert.deepEqual(history.map(r => r.superseded), [true, false]);
    assert.ok(account.messages[1].body.includes(history[1].evidence[0].quote));
    const records = sim.currentRecords(id);
    assert.ok(records.some(r => r.text.includes(retained)));
    assert.ok(records.every(r => r.subject === account.name));
    assert.equal(sim.retrieve(id, before).find(r => r.key === key).text, after);
  }
});
