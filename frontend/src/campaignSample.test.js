// The Campaigns page's starting example must match the backend's copy (backend/app/ai_email.py CAMPAIGN_SAMPLE_BODY):
// "Help me write" treats it as no draft yet, so a request writes a new email with its own subject.
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

test("the campaign starting example is the same on the page and in the backend", () => {
  const page = readFileSync(new URL("./CampaignsPage.jsx", import.meta.url), "utf8");
  const backend = readFileSync(new URL("../../backend/app/ai_email.py", import.meta.url), "utf8");
  const pageSample = /const SAMPLE_BODY =\s*((?:"[^"]*"\s*\+?\s*)+);/.exec(page)[1];
  const backendSample = /CAMPAIGN_SAMPLE_BODY = \(((?:\s*"[^"]*")+)\)/.exec(backend)[1];
  const join = (code) => [...code.matchAll(/"([^"]*)"/g)].map((m) => m[1]).join("");
  assert.equal(join(pageSample), join(backendSample));
});
