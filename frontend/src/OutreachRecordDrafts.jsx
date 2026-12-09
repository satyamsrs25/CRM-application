import React, { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { SEND_GAP_MS, batchSummary, canSend, emailFields, sendable } from "./recordDrafts";
import { Icon } from "./ui";

const zone = () => {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
};
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const STATUS = { waiting: "Waiting", drafting: "Drafting…", ready: "Ready", sending: "Sending…", sent: "Sent", failed: "Failed" };

// One email per lead or opportunity, written by the Outreach Agent for its stage. The user reads and edits each one,
// keeps it ticked, and sends: by SMTP from SalesTrack (no Outlook), saved on the record.
export default function OutreachRecordDrafts({ records, onSent }) {
  const [cards, setCards] = useState(() => records.map((r) => ({ ...r, key: `${r.field}:${r.id}`, status: "waiting", approved: true })));
  const [sender, setSender] = useState(null);
  const [sendingAll, setSendingAll] = useState(false);
  const alive = useRef(true);
  const cardsRef = useRef(cards);
  cardsRef.current = cards;

  const patch = (key, values) => setCards((list) => list.map((c) => (c.key === key ? { ...c, ...values } : c)));

  const draft = async (card, optionId = null) => {
    patch(card.key, { status: "drafting", error: "", option_id: optionId || card.option_id });
    try {
      const d = await api.recordDraft({ record_field: card.field, record_id: card.id, option_id: optionId, timezone: zone() });
      if (!alive.current) return;
      patch(card.key, {
        status: "ready", name: d.name || card.name, company: d.company, stage: d.stage, to: d.to || "", option_id: d.option_id,
        options: d.options || [], subject: d.subject, body: d.body, notes: d.notes || [], error: "",
      });
    } catch (err) {
      if (alive.current) patch(card.key, { status: "failed", error: err.message || "The draft could not be written." });
    }
  };

  // drafts are written one after another (the model handles one at a time)
  useEffect(() => {
    alive.current = true;
    api.emailSettings().then((s) => alive.current && setSender(s)).catch(() => {});
    (async () => {
      for (const card of cardsRef.current) {
        if (!alive.current) return;
        if (card.status === "waiting") await draft(card);
      }
    })();
    return () => {
      alive.current = false;
    };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const send = async (card) => {
    patch(card.key, { status: "sending", error: "" });
    const form = new FormData();
    Object.entries(emailFields(card)).forEach(([k, v]) => form.append(k, v));
    try {
      const email = await api.sendEmail(form);
      if (email.status === "Sent") {
        patch(card.key, { status: "sent", sentTo: email.to_address });
        onSent?.(email);
        return true;
      }
      patch(card.key, { status: "failed", sendFailed: true, error: email.error || `Saved but not sent (${email.status}).` });
    } catch (err) {
      patch(card.key, { status: "failed", sendFailed: true, error: err.message || "The email could not be sent." });
    }
    return false;
  };

  const sendTicked = async () => {
    setSendingAll(true);
    const queue = sendable(cardsRef.current);
    for (let i = 0; i < queue.length; i += 1) {
      if (!alive.current) return;
      await send(queue[i]);
      if (i < queue.length - 1) await wait(SEND_GAP_MS);
    }
    if (alive.current) setSendingAll(false);
  };

  const retry = (card) => (card.sendFailed && card.subject ? patch(card.key, { status: "ready", error: "", sendFailed: false }) : draft(card, card.option_id));
  const ready = sendable(cards);
  const drafting = cards.some((c) => c.status === "waiting" || c.status === "drafting");
  const mailOff = sender?.mode === "off";
  const allTicked = cards.filter((c) => c.status === "ready").every((c) => c.approved);
  const tickAll = () => setCards((list) => list.map((c) => (c.status === "ready" ? { ...c, approved: !allTicked } : c)));

  return (
    <div className="record-drafts">
      <div className="record-drafts-bar">
        <p>
          <b>{cards.length === 1 ? "1 email" : `${cards.length} emails`}</b>
          <span className="muted"> {batchSummary(cards)}</span>
          {sender?.from_display && <span className="muted record-drafts-from">From {sender.from_display} · replies go to {sender.reply_to}</span>}
        </p>
        <div className="record-drafts-actions">
          {cards.filter((c) => c.status === "ready").length > 1 && <button type="button" className="sf-button small" onClick={tickAll} disabled={sendingAll}>{allTicked ? "Untick all" : "Tick all"}</button>}
          <button type="button" className="sf-button brand" disabled={!ready.length || sendingAll || mailOff} onClick={sendTicked}>
            <Icon name="mail" size={14} /> {sendingAll ? "Sending…" : `Send ticked (${ready.length})`}
          </button>
        </div>
      </div>
      {mailOff && <p role="alert" className="error-text record-drafts-warning">Email sending is not set up on the server ({sender.detail}). Ask an admin to set the SMTP settings.</p>}
      {drafting && <p role="status" className="muted record-drafts-note">Each draft takes up to a minute or two. You can read and edit the finished ones while the rest are written.</p>}
      <ol className="record-draft-list">
        {cards.map((card) => (
          <li key={card.key} className={`record-draft-card ${card.status}`}>
            <header className="record-draft-head">
              <label className="record-draft-tick">
                <input type="checkbox" checked={!!card.approved} disabled={card.status !== "ready" || sendingAll}
                  onChange={(e) => patch(card.key, { approved: e.target.checked })} aria-label={`Send the email to ${card.name}`} />
                <span>
                  <b>{card.name || "Record"}</b>
                  {(card.company || card.stage) && <small className="muted">{[card.company, card.stage].filter(Boolean).join(" · ")}</small>}
                </span>
              </label>
              <span className={`record-draft-status ${card.status}`}>{STATUS[card.status]}</span>
            </header>
            {!!card.options?.length && card.status !== "sent" && (
              <div className="record-draft-options" role="group" aria-label="Which email">
                {card.options.map((o) => (
                  <button key={o.option_id} type="button" className={`outreach-chip${o.option_id === card.option_id ? " on" : ""}`}
                    aria-pressed={o.option_id === card.option_id} disabled={card.status === "drafting" || card.status === "sending" || sendingAll}
                    onClick={() => o.option_id !== card.option_id && draft(card, o.option_id)}>
                    {o.label}
                  </button>
                ))}
              </div>
            )}
            {card.status === "drafting" || card.status === "waiting" ? (
              <p className="muted record-draft-wait"><span className="outreach-spinner" aria-hidden="true" /> {card.status === "waiting" ? "Waiting for the drafts before it" : "Writing the email for this stage…"}</p>
            ) : card.subject !== undefined && card.status !== "sent" ? (
              <div className="record-draft-fields">
                <label>To<input value={card.to || ""} onChange={(e) => patch(card.key, { to: e.target.value })} disabled={card.status === "sending"} /></label>
                <label>Subject<input value={card.subject || ""} maxLength={255} onChange={(e) => patch(card.key, { subject: e.target.value })} disabled={card.status === "sending"} /></label>
                <label>Message<textarea rows={9} value={card.body || ""} onChange={(e) => patch(card.key, { body: e.target.value })} disabled={card.status === "sending"} /></label>
              </div>
            ) : null}
            {card.status === "sent" && <p className="record-draft-sent"><Icon name="check" size={14} /> Sent to {card.sentTo || card.to}: “{card.subject}”. It is saved on the record.</p>}
            {card.notes?.map((note) => <p key={note} className="outreach-draft-note" role="note">{note}</p>)}
            {card.error && <p role="alert" className="error-text">{card.error}</p>}
            <footer className="record-draft-foot">
              {card.status === "failed" && <button type="button" className="sf-button small" onClick={() => retry(card)}>Try again</button>}
              {card.status === "ready" && (
                <button type="button" className="sf-button brand small" disabled={!canSend({ ...card, approved: true }) || sendingAll || mailOff} onClick={() => send(card)}>
                  Send
                </button>
              )}
            </footer>
          </li>
        ))}
      </ol>
    </div>
  );
}
