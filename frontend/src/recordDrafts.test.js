import test from "node:test";
import assert from "node:assert/strict";
import { MAX_BATCH, batchOf, batchSummary, canSend, emailFields, recordOf, sendable } from "./recordDrafts.js";

test("the Email button's target becomes the record the agent drafts for", () => {
  assert.deepEqual(recordOf({ type: "lead", field: "lead_id", id: "7", name: "Sara Lopez" }), { field: "lead_id", id: 7, name: "Sara Lopez" });
  assert.deepEqual(recordOf({ field: "opportunity_id", id: 3 }), { field: "opportunity_id", id: 3, name: "" });
});

test("a batch keeps leads and opportunities once each, up to the limit", () => {
  const records = [
    { field: "lead_id", id: 1 },
    { field: "lead_id", id: 1 },
    { field: "opportunity_id", id: 1 },
    { field: "contact_id", id: 2 },
    { field: "lead_id", id: 0 },
  ];
  assert.deepEqual(batchOf(records).records, [{ field: "lead_id", id: 1 }, { field: "opportunity_id", id: 1 }]);
  const many = Array.from({ length: MAX_BATCH + 4 }, (_, i) => ({ field: "lead_id", id: i + 1 }));
  const batch = batchOf(many);
  assert.equal(batch.records.length, MAX_BATCH);
  assert.equal(batch.dropped, 4);
});

test("only drafted, ticked cards with an address, subject and message are sent", () => {
  const ready = { status: "ready", approved: true, to: "a@b.com", subject: "Hi", body: "Hello" };
  assert.equal(canSend(ready), true);
  assert.equal(canSend({ ...ready, approved: false }), false);
  assert.equal(canSend({ ...ready, status: "drafting" }), false);
  assert.equal(canSend({ ...ready, to: " " }), false);
  assert.equal(canSend({ ...ready, body: "" }), false);
  assert.equal(sendable([ready, { ...ready, status: "sent" }]).length, 1);
});

test("the send form carries the record so the email is saved on it", () => {
  const card = { field: "opportunity_id", id: 9, to: " x@y.com ", subject: " Demo ", body: "Body" };
  assert.deepEqual(emailFields(card), { to: "x@y.com", subject: "Demo", body: "Body", opportunity_id: "9" });
});

test("the batch summary counts each state", () => {
  const cards = [{ status: "waiting" }, { status: "drafting" }, { status: "ready" }, { status: "sent" }, { status: "failed" }];
  assert.equal(batchSummary(cards), "2 drafting · 1 ready · 1 sent · 1 failed");
});
