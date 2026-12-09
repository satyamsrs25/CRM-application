// Stage emails from the Outreach Agent for leads and opportunities: the pieces that need no React (tested in
// recordDrafts.test.js). The panel itself is OutreachRecordDrafts.jsx.

// at most this many records in one batch (each draft takes the model 30 to 90 seconds)
export const MAX_BATCH = 25;
// seconds between two sends, so a batch doesn't trip the mailbox's sending limits
export const SEND_GAP_MS = 3000;

// The Email button's target, or a ticked lead, as the record the agent drafts for
export const recordOf = (target) => ({
  field: target.field === "opportunity_id" ? "opportunity_id" : "lead_id",
  id: Number(target.id),
  name: target.name || "",
});

// Records the agent can draft for: leads and opportunities, each once, the first MAX_BATCH
export const batchOf = (records) => {
  const seen = new Set();
  const list = [];
  for (const record of records || []) {
    if (!["lead_id", "opportunity_id"].includes(record?.field) || !(record.id > 0)) continue;
    const key = `${record.field}:${record.id}`;
    if (seen.has(key)) continue;
    seen.add(key);
    list.push(record);
  }
  return { records: list.slice(0, MAX_BATCH), dropped: Math.max(0, list.length - MAX_BATCH) };
};

// A card ready to go: drafted, ticked, with an address, a subject and a message
export const canSend = (card) =>
  card.status === "ready" && !!card.approved && !!card.to?.trim() && !!card.subject?.trim() && !!card.body?.trim();

export const sendable = (cards) => cards.filter(canSend);

// The form POST /api/emails takes: sent by SMTP and saved on the lead or opportunity
export const emailFields = (card) => ({
  to: card.to.trim(),
  subject: card.subject.trim(),
  body: card.body,
  [card.field]: String(card.id),
});

// What the panel says about a batch: "3 drafting · 5 ready · 1 sent"
export const batchSummary = (cards) => {
  const count = (status) => cards.filter((c) => c.status === status).length;
  const parts = [
    [count("waiting") + count("drafting"), "drafting"],
    [count("ready"), "ready"],
    [count("sending"), "sending"],
    [count("sent"), "sent"],
    [count("failed"), "failed"],
  ];
  return parts.filter(([n]) => n).map(([n, label]) => `${n} ${label}`).join(" · ");
};
