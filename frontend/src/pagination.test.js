// Page controls everywhere show the symbols « < > », never the words Previous / Next; each keeps its name and tooltip
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const source = (file) => readFileSync(new URL(file, import.meta.url), "utf8").replace(/\r\n/g, "\n");
const STEP = { "<": "Previous", ">": "Next" };

test("the shared page bar: « < > » with their names, tooltips and disabled states", () => {
  const ui = source("./ui.jsx");
  const bar = ui.slice(ui.indexOf("export function Pagination("), ui.indexOf("\n}\n", ui.indexOf("export function Pagination(")));
  assert.match(bar, /disabled=\{page === 1\} aria-label="First page" title="First page">\s+«\s+<\/button>/);
  assert.match(bar, /disabled=\{page === 1\} aria-label="Previous page" title="Previous page">\s+\{"<"\}\s+<\/button>/);
  assert.match(bar, /disabled=\{page === pages\} aria-label="Next page" title="Next page">\s+\{">"\}\s+<\/button>/);
  assert.match(bar, /disabled=\{page === pages\} aria-label="Last page" title="Last page">\s+»\s+<\/button>/);
  assert.match(bar, /Rows per page/);
  assert.match(bar, /Page \{labelled \? page\.toLocaleString\("en-US"\) : page\} of/);
  assert.doesNotMatch(bar, />\s*(Previous|Next)\s*</, "no visible words");
  assert.doesNotMatch(bar, /page-step|name="left"|name="right"/);
});

test("Email Campaigns pagers and the Kanban column pager: < and >, named for screen readers and tooltips", () => {
  const campaigns = source("./CampaignsPage.jsx");
  for (const [symbol, word] of Object.entries(STEP)) {
    const button = new RegExp(`aria-label="${word} page" title="${word} page">\\s+\\{"${symbol}"\\}\\s+</button>`, "g");
    assert.equal(campaigns.match(button)?.length, 2, `${word}: the campaigns list and the recipients list`);
  }
  assert.doesNotMatch(campaigns, />\s*(Previous|Next)\s*</);
  const board = source("./LeadsKanban.jsx");
  assert.match(board, /aria-label=\{`Previous page of \$\{stage\}`\}\s+title="Previous page"\s+>\s+\{"<"\}\s+<\/button>/);
  assert.match(board, /aria-label=\{`Next page of \$\{stage\}`\}\s+title="Next page"\s+>\s+\{">"\}\s+<\/button>/);
  assert.doesNotMatch(board, /> Previous|Next </);
});
