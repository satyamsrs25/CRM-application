// Email campaigns: one email to many people (leads, or typed-in addresses), sent a few at a time under the Outlook limits (backend/app/campaigns.py).
// - Campaigns page: the totals (Sent, Queued, Bounced, Failed, Unsubscribed, Not sent) and every campaign with its
//   progress; open one to see who got it, who wasn't sent it and why.
// - New Campaign: from this page (typed-in email addresses, also people not in the CRM) or from
//   Leads > tick leads > Email Campaign (in the selection bar).
// Unsubscribed and bounced addresses are never emailed again, and every email ends with an unsubscribe link.
import React, { useEffect, useMemo, useRef, useState } from "react";
import { api } from "./api";
import { CAMPAIGN_SUCCESS_CLOSE_MS, campaignProgress, emailBodyText, LEAD_OPEN_STAGES, LEAD_STAGES, parseRecipients } from "./domain";
import { can } from "./permissions";
import { Th } from "./Filters";
import { CampaignDraftAssistant } from "./EmailDraftAssistant";
import { Icon, ObjectIcon } from "./ui";
import { useDismiss } from "./Header";
import { campaignRefreshMs, createCampaignRefresher, reachNote, rateText, signalText, TRACKING_FACTS } from "./campaignTracking";

const n = (x) => Number(x || 0).toLocaleString();
const when = (value) =>
  value ? new Date(value).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "";
const STATUS_TONE = { Scheduled: "info", Sending: "live", Paused: "warn", Completed: "ok", Cancelled: "off" };
// one email's status, in the words email tools use (Invalid = the address doesn't work: a bounce)
const EMAIL_STATUS = { Queued: "Queued", Sent: "Sent", Invalid: "Bounced", Failed: "Failed", Skipped: "Not sent", Cancelled: "Cancelled" };
const FIELDS = [
  ["full_name", "Full name"],
  ["first_name", "First name"],
  ["company", "Company"],
  ["sender_name", "Your name"],
];
const SAMPLE_BODY =
  "Hi {full_name},\n\nI wanted to share a quick update that may be useful for {company}.\n\n" +
  "Would you be open to a short call next week?\n\nBest regards,\n{sender_name}";

function duration(minutes, days) {
  if (days) return `about ${days} day${days === 1 ? "" : "s"}${minutes % 1440 ? " and more" : ""}`;
  if (minutes < 2) return "about a minute";
  if (minutes < 90) return `about ${minutes} minutes`;
  return `about ${Math.round(minutes / 60)} hours`;
}

function Dialog({ title, onClose, busy, children, footer }) {
  useEffect(() => {
    const key = (e) => e.key === "Escape" && !busy && onClose();
    document.addEventListener("keydown", key);
    return () => document.removeEventListener("keydown", key);
  }, [busy, onClose]);
  return (
    <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && !busy && onClose()}>
      <section className="modal campaign-modal" role="dialog" aria-modal="true" aria-labelledby="campaign-title">
        <button className="modal-close" aria-label="Close dialog" onClick={onClose} disabled={busy}>
          <Icon name="close" size={18} />
        </button>
        <header className="modal-header">
          <h2 id="campaign-title">{title}</h2>
        </header>
        <div className="modal-body">{children}</div>
        <div className="modal-footer">{footer}</div>
      </section>
    </div>
  );
}

// ---------- New Campaign ----------

const EMAIL_OK = /^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$/;

// The "To" field: type an address and press Enter (or comma / space), or paste a list; each becomes a chip.
// A pasted "Asha Rao <asha@acme.com>" keeps the name. Backspace in the empty box removes the last chip.
// "Write with Outreach Agent": the agent's cold email as the campaign's template, with {first_name} and {company} filled
// for each recipient. Asks before replacing a subject or message already written.
function AgentTemplate({ subject, body, disabled, onApply }) {
  const [busy, setBusy] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [error, setError] = useState("");
  const write = async () => {
    setConfirm(false);
    setBusy(true);
    setError("");
    try {
      let zone = "UTC";
      try {
        zone = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
      } catch {
        /* UTC */
      }
      const d = await api.outreachCampaignDraft({ timezone: zone });
      onApply({ subject: d.subject, body: d.body });
    } catch (err) {
      setError(err.message || "The Outreach Agent couldn't write the template.");
    } finally {
      setBusy(false);
    }
  };
  const start = () => (subject.trim() || body.trim() ? setConfirm(true) : write());
  return (
    <span className="agent-template">
      {confirm ? (
        <span className="agent-template-confirm" role="group" aria-label="Replace the subject and message?">
          Replace the subject and message?
          <button type="button" className="sf-button small brand" onClick={write}>Replace</button>
          <button type="button" className="sf-button small" onClick={() => setConfirm(false)}>Keep mine</button>
        </span>
      ) : (
        <button type="button" className="sf-button small" disabled={disabled || busy} onClick={start}>
          {busy ? <span className="outreach-spinner" aria-hidden="true" /> : <Icon name="mail" size={14} />}
          {busy ? " Writing…" : " Write with Outreach Agent"}
        </button>
      )}
      {error && <span role="alert" className="error-text">{error}</span>}
    </span>
  );
}

function RecipientInput({ value, onChange, id, placeholder }) {
  const [draft, setDraft] = useState("");
  const inputRef = useRef(null);
  const add = (text) => {
    const seen = new Set(value.map((r) => r.email.toLowerCase()));
    const next = [...value];
    for (const r of parseRecipients(text)) {
      if (seen.has(r.email.toLowerCase())) continue; // already in the list
      seen.add(r.email.toLowerCase());
      next.push({ ...r, valid: EMAIL_OK.test(r.email) });
    }
    if (next.length !== value.length) onChange(next);
    setDraft("");
  };
  const remove = (i) => onChange(value.filter((_, j) => j !== i));
  return (
    <div className="recipient-box" onClick={() => inputRef.current?.focus()}>
      {value.map((r, i) => (
        <span key={`${r.email}-${i}`} className={`recipient-chip ${r.valid ? "" : "bad"}`} title={r.valid ? r.name || r.email : "Not an email address"}>
          {r.name ? `${r.name} <${r.email}>` : r.email}
          <button type="button" aria-label={`Remove ${r.email}`} onClick={(e) => (e.stopPropagation(), remove(i))}>
            <Icon name="close" size={12} />
          </button>
        </span>
      ))}
      <input
        ref={inputRef}
        id={id}
        type="text"
        inputMode="email"
        autoComplete="off"
        value={draft}
        placeholder={value.length ? "" : placeholder}
        onChange={(e) => {
          const text = e.target.value;
          // a comma, semicolon or space after an address makes it a chip (not inside "Name <address")
          if (/[,;\s]$/.test(text) && text.includes("@") && !/<[^>]*$/.test(text)) add(text);
          else setDraft(text);
        }}
        onKeyDown={(e) => {
          if ((e.key === "Enter" || e.key === "Tab") && draft.trim()) {
            e.preventDefault();
            add(draft);
          } else if (e.key === "Enter") {
            e.preventDefault();
          } else if (e.key === "Backspace" && !draft && value.length) {
            remove(value.length - 1);
          }
        }}
        onPaste={(e) => {
          e.preventDefault();
          add(draft + " " + e.clipboardData.getData("text"));
        }}
        onBlur={() => draft.trim() && add(draft)}
      />
    </div>
  );
}

// Choosing recipients by lead stage (and owner) is switched OFF for now: New Campaign takes typed-in email addresses
// instead, so people who aren't in the CRM can be emailed too (requirement, Nov 2026). The stage picker below is kept
// and still works in the API (Audience.stages): set STAGE_PICKER to true to bring the checkboxes back.
const STAGE_PICKER = false;
const CC_MAX = 10; // the API's MAX_CC
const plural = (count, word) => `${n(count)} ${word}${count === 1 ? "" : "s"}`;

export function NewCampaign({ user, users = [], leadIds = null, onClose, onCreated }) {
  const team = user.role === "Admin" || can(user, "view_team_records");
  const [stages, setStages] = useState(LEAD_OPEN_STAGES);
  const [recipients, setRecipients] = useState([]); // the "To" chips: { email, name?, company?, valid }
  const valid = useMemo(() => recipients.filter((r) => r.valid), [recipients]);
  const wrong = recipients.length - valid.length;
  // Cc: copied on every email of the campaign (shown in Outlook's Cc line); at most CC_MAX addresses
  const [ccChips, setCcChips] = useState([]);
  const ccWrong = ccChips.filter((r) => !r.valid).length;
  const [owner, setOwner] = useState(team ? "" : String(user.id));
  const [name, setName] = useState("");
  const [subject, setSubject] = useState("Quick question for {company}");
  const [body, setBody] = useState(SAMPLE_BODY);
  const [preview, setPreview] = useState(null);
  const [settings, setSettings] = useState(null);
  // open / click tracking: off unless ticked, and only offered while the Admin allows it (backend/app/tracking.py)
  const [tracking, setTracking] = useState(null);
  const [trackOpens, setTrackOpens] = useState(false);
  const [trackClicks, setTrackClicks] = useState(false);
  const [showLeftOut, setShowLeftOut] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  // "Help me write" (the same bar as New Email): the server's drafting settings, and a draft being written
  const [aiSettings, setAiSettings] = useState(null);
  const [aiBusy, setAiBusy] = useState(false);
  useEffect(() => {
    let live = true;
    api
      .emailSettings()
      .then((value) => live && setAiSettings(value))
      .catch((err) => live && setAiSettings({ ai_drafting_enabled: false, settings_error: err.message }));
    return () => {
      live = false;
    };
  }, []);
  const bodyRef = useRef(null);
  const subjectRef = useRef(null);
  // where the Insert buttons put a field: the box (subject or message) and cursor the user was last in
  const caret = useRef({ field: "body", at: null });
  const remember = (field) => (e) => (caret.current = { field, at: e.target.selectionStart });
  const audience = useMemo(() => {
    const emails = valid.map(({ email, name, company }) => ({ email, name: name || null, company: company || null }));
    if (leadIds) return { lead_ids: leadIds }; // from Leads: only the ticked leads
    if (STAGE_PICKER) return { stages, owner_id: owner ? Number(owner) : null, emails };
    return { emails };
  }, [leadIds, stages, owner, valid]);
  const nobody = !leadIds && (STAGE_PICKER ? !stages.length && !valid.length : !valid.length);

  useEffect(() => {
    api.campaignSettings().then(setSettings).catch(() => {});
    api.trackingSettings().then(setTracking).catch(() => setTracking({ enabled: false }));
  }, []);
  useEffect(() => {
    if (nobody) return setPreview(null);
    let stale = false;
    setPreview((p) => (p ? { ...p, loading: true } : p));
    const timer = setTimeout(() => {
      api
        .campaignPreview(audience)
        .then((p) => !stale && (setPreview(p), setError("")))
        .catch((err) => !stale && setError(err.message));
    }, 250);
    return () => {
      stale = true;
      clearTimeout(timer);
    };
  }, [audience, nobody]);

  const insert = (field) => {
    const token = `{${field}}`;
    const inSubject = caret.current.field === "subject";
    const text = inSubject ? subject : body;
    const at = Math.min(caret.current.at ?? text.length, text.length); // never clicked in: at the end
    const next = text.slice(0, at) + token + text.slice(at);
    (inSubject ? setSubject : setBody)(next);
    caret.current = { field: caret.current.field, at: at + token.length };
    const box = inSubject ? subjectRef.current : bodyRef.current;
    requestAnimationFrame(() => {
      box?.focus();
      box?.setSelectionRange(at + token.length, at + token.length);
    });
  };

  const submit = async (e) => {
    e.preventDefault();
    if (aiBusy) return; // a draft is being written: wait for it, or cancel it
    if (name.trim().length < 2) return setError("Give the campaign a name.");
    if (subject.trim().length < 2) return setError("Write a subject.");
    if (body.trim().length < 10) return setError("Write the email.");
    if (nobody) return setError(wrong ? "Fix or remove the addresses marked in red." : "Add at least one recipient.");
    if (!preview?.eligible) return setError("None of these recipients can be emailed (see Excluded).");
    if (ccWrong) return setError("Fix or remove the Cc addresses marked in red.");
    if (ccChips.length > CC_MAX) return setError(`Add at most ${CC_MAX} Cc addresses.`);
    setBusy(true);
    setError("");
    try {
      const created = await api.createCampaign({
        ...audience,
        name: name.trim(),
        subject: subject.trim(),
        body: body.trim(),
        send_at: null, // sent straight away, paced automatically within the Outlook limits
        cc: ccChips.map((r) => r.email),
        // only when the Admin allows tracking (the server checks it again)
        track_opens: !!tracking?.enabled && trackOpens,
        track_clicks: !!tracking?.enabled && trackClicks,
      });
      onCreated(created);
    } catch (err) {
      setError(err.message);
      setBusy(false);
    }
  };

  const limits = settings?.limits;
  const reasons = preview?.reasons || {};
  const leftOutParts = [
    [reasons.unsubscribed, "unsubscribed"],
    [reasons.invalid, "bounced before"],
    [reasons.no_email, "no email"],
    // pooled leads or other people's leads (also when typed in): only their owner, a Manager or the Admin emails them
    [reasons.not_allowed, "not yours to email"],
    [reasons.other, "duplicate"],
  ].filter(([count]) => count);
  return (
    <Dialog
      title={leadIds ? `Email Campaign: ${n(leadIds.length)} Selected Lead${leadIds.length === 1 ? "" : "s"}` : "New Campaign"}
      onClose={onClose}
      busy={busy}
      footer={
        <>
          {/* the count beside the button, not in it; screen readers hear it with the button */}
          <span id="campaign-send-count" className="send-count" aria-live="polite">
            {plural(preview?.eligible || 0, "recipient")}
          </span>
          <button type="button" className="sf-button" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <button
            type="submit"
            form="campaign-form"
            className="sf-button brand"
            disabled={busy || aiBusy || !preview?.eligible}
            aria-busy={busy}
            aria-describedby="campaign-send-count"
          >
            {busy ? "Saving…" : "Send"}
          </button>
        </>
      }
    >
      <form id="campaign-form" className="campaign-form" onSubmit={submit}>
        <label className="field">
          <span>
            Campaign name <i>*</i>
          </span>
          <input value={name} onChange={(e) => setName(e.target.value)} maxLength={150} placeholder="e.g. November follow-up" />
        </label>

        <fieldset className="campaign-section">
          <legend>Recipients</legend>
          {leadIds && <p className="field-hint">The {plural(leadIds.length, "lead")} you selected in the Leads list.</p>}
          {STAGE_PICKER && !leadIds && (
            <>
              <div className="stage-chips" role="group" aria-label="Lead Status">
                {LEAD_STAGES.map((stage) => (
                  <label key={stage} className={`person-chip ${stages.includes(stage) ? "on" : ""}`}>
                    <input
                      type="checkbox"
                      checked={stages.includes(stage)}
                      onChange={(e) => setStages((s) => (e.target.checked ? [...s, stage] : s.filter((x) => x !== stage)))}
                    />
                    {stage}
                  </label>
                ))}
              </div>
              {team && (
                <label className="field compact">
                  <span>Lead Owner</span>
                  <select value={owner} onChange={(e) => setOwner(e.target.value)}>
                    <option value="">Anyone</option>
                    {users
                      .filter((u) => u.is_active !== false && u.role !== "Admin")
                      .map((u) => (
                        <option key={u.id} value={u.id}>
                          {u.full_name}
                        </option>
                      ))}
                  </select>
                </label>
              )}
              {!team && <p className="field-hint">Your own leads.</p>}
            </>
          )}
          {!leadIds && (
            // the "To" field is only on Email Campaigns > New Campaign; from Leads the recipients are the ticked leads
            <div className="field">
              <label htmlFor="campaign-to">
                <span>
                  To <i>*</i>
                </span>
              </label>
              <RecipientInput
                id="campaign-to"
                value={recipients}
                onChange={setRecipients}
                placeholder="Type an email and press Enter, or paste a list"
              />
              <small className="field-hint">
                Recipients don't need to be in the CRM. First name and company are filled in from the address
                (asha.rao@acme-retail.com → Asha, Acme Retail).
              </small>
              {wrong > 0 && (
                <small className="field-error-text" role="status">
                  {`${n(wrong)} ${wrong === 1 ? "address" : "addresses"}`} in red {wrong === 1 ? "isn't" : "aren't"} valid and won't be
                  sent to.
                </small>
              )}
            </div>
          )}
          <div className="field">
            <label htmlFor="campaign-cc">
              <span>Cc</span>
            </label>
            <RecipientInput id="campaign-cc" value={ccChips} onChange={setCcChips} placeholder="Optional: who gets a copy of each email" />
            <small className="field-hint">
              {preview?.eligible > 1
                ? `Each of the ${n(preview.eligible)} emails is copied to these addresses (up to ${CC_MAX}).`
                : `The email is copied to these addresses (up to ${CC_MAX}).`}
            </small>
            {ccWrong > 0 && (
              <small className="field-error-text" role="status">
                {ccWrong === 1 ? "The Cc address in red isn't valid." : "The Cc addresses in red aren't valid."}
              </small>
            )}
          </div>
          {preview?.too_many > 0 && (
            <p className="form-error" role="status">
              {n(preview.too_many)} recipients. A campaign can go to up to {n(preview.max)}: choose fewer.
            </p>
          )}
          {preview && !preview.too_many && (
            <div className={`audience-summary ${preview.loading ? "loading" : ""}`} aria-live="polite">
              <span className="audience-count ok">
                <b>{n(preview.eligible)}</b> {preview.eligible === 1 ? "recipient" : "recipients"}
              </span>
              {preview.left_out > 0 && (
                <button type="button" className="audience-count off" onClick={() => setShowLeftOut((v) => !v)} aria-expanded={showLeftOut}>
                  <b>{n(preview.left_out)}</b> excluded
                  <small>{leftOutParts.map(([count, label]) => `${n(count)} ${label}`).join(" • ")}</small>
                  <span className="link">{showLeftOut ? "Hide" : "View"}</span>
                </button>
              )}
            </div>
          )}
          {showLeftOut && preview?.left_out_sample?.length > 0 && (
            <div className="table-scroll issue-scroll">
              <table className="sf-table issue-table">
                <thead>
                  <tr>
                    <th>Name</th>
                    <th>Email</th>
                    <th>Reason</th>
                  </tr>
                </thead>
                <tbody>
                  {preview.left_out_sample.map((l, i) => (
                    <tr key={l.id ?? `typed-${i}`}>
                      <td>
                        {l.id ? (
                          <a href={`#/leads/${l.id}`} target="_blank" rel="noreferrer">
                            {l.name}
                          </a>
                        ) : (
                          l.name
                        )}
                      </td>
                      <td>{l.email || <span className="muted">—</span>}</td>
                      <td className="issue-reason">{l.reason}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {preview.left_out > preview.left_out_sample.length && (
                <p className="field-hint pad-x">The first {preview.left_out_sample.length} are shown.</p>
              )}
            </div>
          )}
        </fieldset>

        <fieldset className="campaign-section">
          <legend>Email</legend>
          <label className="field">
            <span>
              Subject <i>*</i>
            </span>
            <input
              ref={subjectRef}
              value={subject}
              onChange={(e) => setSubject(e.target.value)}
              onSelect={remember("subject")}
              maxLength={200}
            />
          </label>
          <div className="merge-row">
            <span>Insert field:</span>
            {FIELDS.map(([key, label]) => (
              <button key={key} type="button" className="merge-chip" onClick={() => insert(key)}>
                {label}
              </button>
            ))}
          </div>
          {/* the message with "Help me write" under it, as in New Email; the draft keeps the fields ({first_name},
              {company}, {sender_name}) that are filled in for each recipient */}
          <div className="field">
            <div className="campaign-message-head">
              <label htmlFor="campaign-message">
                Message <i>*</i>
              </label>
              <AgentTemplate subject={subject} body={body} disabled={busy || aiBusy} onApply={(d) => (setSubject(d.subject), setBody(d.body))} />
            </div>
            <div className="email-editor">
              <textarea
                id="campaign-message"
                ref={bodyRef}
                rows={9}
                value={body}
                onChange={(e) => setBody(emailBodyText(e.target.value))}
                onSelect={remember("body")}
                maxLength={20000}
              />
              <CampaignDraftAssistant
                settings={aiSettings}
                subject={subject}
                message={body}
                sending={busy}
                onBusyChange={setAiBusy}
                onApply={(d) => (setSubject(d.subject), setBody(d.body))}
              />
            </div>
          </div>
          {/* no rendered preview: the subject and message stay templates; the backend fills the fields for each recipient */}
          <p className="field-hint">
            Fields such as {"{full_name}"} and {"{company}"} are filled in for each recipient when the email is sent. An Unsubscribe link is added automatically.
          </p>
        </fieldset>

        <fieldset className="campaign-section tracking-section">
          <legend>Tracking</legend>
          <label className={`tracking-option ${tracking?.enabled ? "" : "off"}`}>
            <input type="checkbox" checked={!!tracking?.enabled && trackOpens} disabled={!tracking?.enabled} onChange={(e) => setTrackOpens(e.target.checked)} />
            <span>
              <b>Track opens</b>
              <small>A tiny transparent image records when the email&apos;s images are loaded.</small>
            </span>
          </label>
          <label className={`tracking-option ${tracking?.enabled ? "" : "off"}`}>
            <input type="checkbox" checked={!!tracking?.enabled && trackClicks} disabled={!tracking?.enabled} onChange={(e) => setTrackClicks(e.target.checked)} />
            <span>
              <b>Track clicks</b>
              <small>Links in the message go through SalesTrack first, which records the click and opens the page. The Unsubscribe link is never tracked.</small>
            </span>
          </label>
          <p className="field-hint">
            {tracking?.enabled
              ? "Off unless you tick them. Signals can come from mail apps and security scanners: they don't prove the email was read."
              : "Tracking is turned off for all campaigns (the Admin's setting in Email Campaigns > Tracking settings)."}
          </p>
        </fieldset>

        <fieldset className="campaign-section">
          <legend>Sending</legend>
          {preview?.eligible === 1 ? (
            // one recipient: no pacing and no timeline, it goes out as soon as Send is clicked
            <p className="field-hint sending-note">
              <Icon name="mail" size={14} /> Click Send and the email goes out right away.
            </p>
          ) : (
            <p className="field-hint sending-note">
              <Icon name="mail" size={14} /> Click Send and SalesTrack does the rest: the emails are queued and sent automatically
              {limits ? ` within Outlook's limits (${limits.per_minute} per minute, ${n(limits.per_day)} per day across all campaigns)` : ""}
              , whether it's 10 or 1,000 emails.
              {preview?.eligible > 1 && preview.eta && (
                <>
                  {" "}
                  This campaign takes {duration(preview.eta.minutes, preview.eta.days)}.
                </>
              )}
            </p>
          )}
          {settings && settings.links_reachable === false && (
            <p className="field-hint field-error-text" role="status">
              The Unsubscribe links point to {settings.unsubscribe_base.replace(/\/api\/public\/unsubscribe$/, "")}, which recipients
              can't open. Ask your administrator to set PUBLIC_URL to the app's public address.
            </p>
          )}
        </fieldset>
        {error && (
          <p className="form-error" role="alert">
            {error}
          </p>
        )}
      </form>
    </Dialog>
  );
}

// ---------- Tracking settings (the Admin): allow open and click tracking for campaigns that ask for it ----------

export function TrackingSettings({ onClose, notify }) {
  const [settings, setSettings] = useState(null);
  const [on, setOn] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    api
      .trackingSettings()
      .then((s) => (setSettings(s), setOn(s.enabled)))
      .catch((err) => setError(err.message));
  }, []);
  const save = async () => {
    setBusy(true);
    setError("");
    try {
      const saved = await api.setTracking(on);
      notify(saved.enabled ? "Open and click tracking is allowed for campaigns that ask for it." : "Open and click tracking is turned off.");
      onClose(saved);
    } catch (err) {
      setError(err.message);
      setBusy(false);
    }
  };
  const note = reachNote(settings);
  return (
    <Dialog
      title="Email tracking"
      onClose={() => onClose(null)}
      busy={busy}
      footer={
        <>
          <button type="button" className="sf-button" onClick={() => onClose(null)} disabled={busy}>
            Cancel
          </button>
          <button type="button" className="sf-button brand" onClick={save} disabled={busy || !settings || on === settings.enabled}>
            {busy ? "Saving…" : "Save"}
          </button>
        </>
      }
    >
      <div className="tracking-settings">
        <label className="tracking-switch">
          <input type="checkbox" checked={on} onChange={(e) => setOn(e.target.checked)} disabled={!settings || busy} />
          <span>
            <b>Allow open and click tracking</b>
            <small>For campaign emails SalesTrack sends itself. Not for Open in Outlook emails, notifications or reports.</small>
          </span>
        </label>
        {settings && (
          <p className="tracking-state">
            Now: <b>{settings.enabled ? "On" : "Off"}</b>
            {settings.updated_by && settings.updated_at ? ` · changed by ${settings.updated_by}, ${when(settings.updated_at)}` : " · never changed (off by default)"}
          </p>
        )}
        <ul className="tracking-facts">
          {TRACKING_FACTS.map((fact) => (
            <li key={fact}>{fact}</li>
          ))}
          {settings && (
            <li>
              Kept: the time of each signal (UTC) for {settings.retention_days} days, then deleted; no IP address, location or device
              details. Turning tracking off stops collecting at once; links in emails already sent keep working.
            </li>
          )}
        </ul>
        {note && (
          <p className={`field-hint ${settings?.public_https ? "" : "field-error-text"}`} role="status">
            {note}
          </p>
        )}
        <p className="tracking-before">
          <Icon name="warn" size={14} /> Before using it with real recipients: agree how long signals are kept, and add a privacy
          notice or ask for consent where the law requires it (for example for recipients in the EU or UK). SalesTrack doesn&apos;t
          check this for you.
        </p>
        {error && (
          <p className="form-error" role="alert">
            {error}
          </p>
        )}
      </div>
    </Dialog>
  );
}

// The engagement cards: recipients (not signals) in each group, from the server (tracking.groups). A card filters the
// recipient table to those people; the groups can overlap (a click without a detected open is possible)
export const ENGAGEMENT_CARDS = [
  ["opened", "Unique Opens", "track_opens"],
  ["clicked", "Unique Clicks", "track_clicks"],
  ["no_open", "No Open Detected", "track_opens"],
];
export const ENGAGEMENT_GROUP_TEXT = {
  opened: "with an open detected",
  clicked: "with a click detected",
  no_open: "with no open detected",
  opens_not_tracked: "sent without open tracking",
};

// One campaign's engagement: who opened, who clicked, who has no open detected; signal totals and links below them
function Engagement({ tracking: e, group, onGroup, refreshed, live, refreshProblem }) {
  const groups = e.groups || {};
  const sub = {
    opened: `of ${n(e.sent_with_open_tracking)} sent with open tracking · ${rateText(e.open_signal_rate_pct)}`,
    clicked: `of ${n(e.sent_with_click_tracking)} sent with click tracking · ${rateText(e.click_signal_rate_pct)}`,
    no_open: `of ${n(e.sent_with_open_tracking)} sent with open tracking`,
  };
  return (
    <section className="card engagement-card" aria-labelledby="engagement-title">
      <header className="card-header">
        <h2 id="engagement-title">Engagement</h2>
        <span className="muted">recipients with detected activity</span>
        {!e.allowed_now && (
          <span className="muted engagement-off" title="No new signals are recorded. This page picks tracking up again if it's turned back on.">
            Tracking is off now
          </span>
        )}
        {live && refreshed && (
          <small className="muted engagement-updated" title="New signals appear while this page is open">
            {refreshProblem ? `Couldn't refresh (${refreshProblem}). Trying again.` : `Updated ${refreshed.toLocaleTimeString()}`}
          </small>
        )}
        <EngagementHelp e={e} />
      </header>
      <div className="engagement-tiles" role="group" aria-label="Show recipients by engagement">
        {ENGAGEMENT_CARDS.map(([key, label, tracked]) => (
          <button
            key={key}
            type="button"
            className="engagement-tile"
            aria-pressed={group === key}
            disabled={!e[tracked]}
            onClick={() => onGroup(group === key ? "" : key)}
            title={e[tracked] ? `Show the recipients ${ENGAGEMENT_GROUP_TEXT[key]}` : undefined}
          >
            <span>{label}</span>
            {e[tracked] ? (
              <>
                <b>{n(groups[key])}</b>
                <small>{sub[key]}</small>
              </>
            ) : (
              <b className="muted">Not tracked</b>
            )}
          </button>
        ))}
      </div>
      <div className="engagement-filters">
        <button type="button" className="sf-button small" aria-pressed={!group} disabled={!group} onClick={() => onGroup("")}>
          All Recipients
        </button>
        {groups.opens_not_tracked > 0 && (
          <button type="button" className="link" aria-pressed={group === "opens_not_tracked"} onClick={() => onGroup("opens_not_tracked")}>
            Opens not tracked ({n(groups.opens_not_tracked)})
          </button>
        )}
        <small className="muted">
          Signals in total: {n(e.open_signals)} open · {n(e.click_signals)} click · possibly automated:{" "}
          {n(e.possibly_automated.open)} open, {n(e.possibly_automated.click)} click (a cautious guess)
        </small>
      </div>
      {e.links.length > 0 && (
        <div className="table-scroll">
          <table className="sf-table engagement-links">
            <thead>
              <tr>
                <th>Clicked link</th>
                <th>Click signals</th>
                <th>Recipients</th>
              </tr>
            </thead>
            <tbody>
              {e.links.map((l) => (
                <tr key={l.url}>
                  <td title={l.url}>{l.url}</td>
                  <td>{n(l.clicks)}</td>
                  <td>{n(l.recipients)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

// What the engagement cards mean, only when asked for (the Help button beside the card's title)
function EngagementHelp({ e }) {
  const [open, setOpen] = useState(false);
  const ref = useDismiss(open, setOpen);
  return (
    <span className="engagement-help" ref={ref}>
      <button
        type="button"
        className="icon-btn"
        aria-label="About engagement"
        aria-expanded={open}
        aria-controls="engagement-help"
        onClick={() => setOpen((v) => !v)}
      >
        <Icon name="help" size={16} />
      </button>
      {open && (
        <div id="engagement-help" className="engagement-help-pop" role="dialog" aria-label="About engagement">
          <ul>
            <li>
              Each card counts people, once however many signals they have, among the emails sent with that tracking ({n(e.sent)} sent
              in all). The groups can overlap: a click can come without a detected open.
            </li>
            <li>Detected activity doesn&apos;t prove anyone read the email. {TRACKING_FACTS[1]}</li>
            <li>{TRACKING_FACTS[2]} Sending status is separate: a signal never means delivered.</li>
            <li>
              Times are shown in your time zone. Each signal is kept {e.retention_days} days.
              {!e.allowed_now && " Tracking is turned off now (the Admin's setting): no new signals are recorded."}
            </li>
          </ul>
        </div>
      )}
    </span>
  );
}

// One recipient's opens or clicks in the table: first and latest signal, how many, and the clicked links
function SignalCell({ tracked, count, first, last, kind, links = [] }) {
  const s = signalText(tracked, count, kind);
  return (
    <div className={`signal-cell ${s.tone}`}>
      <span>{s.text}</span>
      {tracked && count > 0 && <small>First {when(first)}</small>}
      {tracked && count > 1 && <small>Latest {when(last)}</small>}
      {links.map((l) => (
        <small key={l.url} className="signal-link" title={l.url}>
          {l.url} ({n(l.clicks)})
        </small>
      ))}
    </div>
  );
}

// ---------- Campaigns list and one campaign ----------

function StatusPill({ status }) {
  return <span className={`campaign-status ${STATUS_TONE[status] || ""}`}>{status}</span>;
}

function Progress({ counts }) {
  const total = counts.total - counts.Skipped || 0;
  const done = counts.Sent + counts.Invalid + counts.Failed;
  const pct = total ? Math.round((done / total) * 100) : 0;
  return (
    <div className="campaign-progress" title={`${n(done)} of ${n(total)} done`}>
      <div className="bar">
        <span style={{ width: `${pct}%` }} />
      </div>
      <small>
        {n(counts.Sent)} sent of {n(total)}
      </small>
    </div>
  );
}

const RECIPIENT_GROUPS = [
  ["Queued", "Queued", "info"],
  ["Sent", "Sent", "note"],
  ["Invalid", "Bounced", "bad"],
  ["Failed", "Failed", "bad"],
  ["Skipped", "Not sent", "warn"],
  ["Cancelled", "Cancelled", "warn"],
];

function CampaignDetail({ id, user, notify }) {
  const [campaign, setCampaign] = useState(null);
  const [status, setStatus] = useState("");
  const [group, setGroup] = useState(""); // an engagement card's recipients (filtered on the server, with Status)
  const [page, setPage] = useState(0);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  const [tick, setTick] = useState(0);
  const [refreshed, setRefreshed] = useState(null); // when it last loaded
  const [refreshProblem, setRefreshProblem] = useState("");
  // Loads the campaign, then refreshes it while something on it can change (campaignTracking.js campaignRefreshPlan):
  // its progress while sending; new open / click signals once tracked emails are out (also after it's Completed, also
  // with none yet); with tracking turned off, only a check of the setting, so it picks tracking up again by itself.
  // One request at a time, only while this tab is visible (it catches up on coming back), always with the Status
  // filter, engagement group and page chosen. Leaving the page, or choosing another filter or page, stops it and
  // cancels the request in flight. Never counted as the person's activity.
  useEffect(() => {
    const refresher = createCampaignRefresher({
      loadCampaign: (signal) => api.campaign(id, { status, engagement: group, offset: page * 100, limit: 100 }, { signal }),
      loadSetting: (signal) => api.trackingSettings({ signal }),
      onCampaign: (c) => {
        setCampaign(c);
        setError("");
        setRefreshProblem("");
        setRefreshed(new Date());
      },
      onError: (err, latest) => (latest ? setRefreshProblem(err.message) : setError(err.message)),
      isHidden: () => document.hidden,
    });
    const onVisibility = () => refresher.visibility();
    refresher.start();
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      refresher.stop();
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [id, status, group, page, tick]);
  // a refresh can leave fewer people in the chosen group (e.g. an open moves someone out of No open detected): stay on
  // the same page while it exists, else the last one
  const total = campaign?.recipients?.total;
  useEffect(() => {
    if (total == null || page === 0) return;
    const last = Math.max(0, Math.ceil(total / 100) - 1);
    if (page > last) setPage(last);
  }, [total, page]);
  if (error && !campaign)
    return (
      <div className="page">
        <section className="card pad">
          <p className="form-error">{error}</p>
          <a href="#/campaigns">Back to Campaigns</a>
        </section>
      </div>
    );
  if (!campaign) return <div className="page"><section className="card pad">Loading…</section></div>;
  const c = campaign;
  const manage = c.created_by_id === user.id || ["Manager", "Admin"].includes(user.role);
  const act = async (action) => {
    setBusy(action);
    try {
      const res = await api.campaignAction(c.id, action);
      notify(`Campaign ${action === "pause" ? "paused" : action === "resume" ? "resumed" : "cancelled"}.`);
      setCampaign((old) => ({ ...old, ...res }));
      setTick((t) => t + 1);
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy("");
    }
  };
  const rows = c.recipients.items;
  const pages = Math.ceil(c.recipients.total / 100);
  // the Status column's filter: only the statuses this campaign has, with how many
  const statusFilter = {
    key: "status",
    label: "Status",
    options: RECIPIENT_GROUPS.filter(([key]) => c.counts[key] || key === status).map(([key, label]) => [key, `${label} (${n(c.counts[key] || 0)})`]),
  };
  return (
    <div className="page campaign-page">
      <section className="card highlights">
        <div className="highlights-top">
          <ObjectIcon type="campaign" size={36} />
          <div className="highlights-name">
            <small>
              <a href="#/campaigns">Campaigns</a>
            </small>
            <h1>
              {c.name} <StatusPill status={c.status} />
            </h1>
          </div>
          <div className="button-group">
            {manage && ["Scheduled", "Sending"].includes(c.status) && (
              <button className="sf-button" onClick={() => act("pause")} disabled={!!busy}>
                Pause
              </button>
            )}
            {manage && c.status === "Paused" && (
              <button className="sf-button brand" onClick={() => act("resume")} disabled={!!busy}>
                Resume
              </button>
            )}
            {manage && ["Scheduled", "Sending", "Paused"].includes(c.status) && (
              <button className="sf-button danger" onClick={() => act("cancel")} disabled={!!busy}>
                Cancel campaign
              </button>
            )}
          </div>
        </div>
        <dl className="highlights-fields">
          <div>
            <dt>Created by</dt>
            <dd>{c.created_by}</dd>
          </div>
          <div>
            <dt>{c.status === "Scheduled" ? "Sends at" : "Started"}</dt>
            <dd>{when(c.status === "Scheduled" ? c.send_at : c.started_at || c.send_at)}</dd>
          </div>
          <div>
            <dt>{c.finished_at ? "Finished" : "Expected to finish"}</dt>
            <dd>
              {c.finished_at
                ? when(c.finished_at)
                : !c.counts.Queued
                  ? "—"
                  : c.counts.total === 1 && c.status === "Sending"
                    ? "In a few seconds"
                    : when(c.eta.finish_by)}
            </dd>
          </div>
          {c.cc?.length > 0 && (
            <div>
              <dt>Cc</dt>
              <dd>{c.cc.join(", ")}</dd>
            </div>
          )}
          <div>
            <dt>Progress</dt>
            <dd>
              <Progress counts={c.counts} />
            </dd>
          </div>
        </dl>
        {c.status_note && (
          <p className={`campaign-note ${c.status === "Paused" ? "warn" : ""}`}>
            <Icon name="warn" size={14} /> {c.status_note}
          </p>
        )}
      </section>

      {c.tracking && (
        <Engagement
          tracking={c.tracking}
          group={group}
          onGroup={(g) => (setGroup(g), setPage(0))}
          refreshed={refreshed}
          live={campaignRefreshMs(c) != null}
          refreshProblem={refreshProblem}
        />
      )}

      <section className="card campaign-recipients-card">
        <header className="card-header">
          <h2>Recipients</h2>
          <span className="muted">
            {status ? `${n(c.recipients.total)} ${EMAIL_STATUS[status] || status}` : `${n(c.recipients.total)} ${c.recipients.total === 1 ? "person" : "people"}`}
            {group && ` ${ENGAGEMENT_GROUP_TEXT[group]}`}
          </span>
          {status && (
            <button type="button" className="link" onClick={() => (setStatus(""), setPage(0))}>
              Show all
            </button>
          )}
          {group && (
            <button type="button" className="link" onClick={() => (setGroup(""), setPage(0))}>
              All Recipients
            </button>
          )}
          {c.tracking && (
            <small className="muted recipients-signal-note">
              Opens and clicks are signals from the email sent to each person listed (their name and address as sent). They
              don&apos;t prove anyone read it, and a forwarded email&apos;s signals count for the original recipient.
            </small>
          )}
        </header>
        <div className="table-scroll">
          <table className={`sf-table campaign-recipients ${c.tracking ? "tracked" : ""}`}>
            <thead>
              <tr>
                <th>Recipient</th>
                <th>Email</th>
                <Th label="Status" filter={statusFilter} values={{ status }} onChange={(v) => (setStatus(v.status || ""), setPage(0))} />
                <th>Sent</th>
                {c.tracking && <th>Opens</th>}
                {c.tracking && <th>Clicks</th>}
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.id}>
                  <td title={r.name}>{r.lead_id ? <a href={`#/leads/${r.lead_id}`}>{r.name}</a> : r.name}</td>
                  <td title={r.email}>{r.email || <span className="muted">—</span>}</td>
                  <td>
                    <span className={`recipient-status s-${r.status.toLowerCase()}`} title={r.error || undefined}>
                      {EMAIL_STATUS[r.status] || r.status}
                    </span>
                  </td>
                  <td className="nowrap">{r.sent_at ? when(r.sent_at) : <span className="muted">—</span>}</td>
                  {c.tracking && (
                    <td>
                      {r.status === "Sent" && r.engagement ? (
                        <SignalCell tracked={r.engagement.opens_tracked} count={r.engagement.open_signals} first={r.engagement.first_open_at} last={r.engagement.last_open_at} kind="open" />
                      ) : (
                        <span className="muted">—</span>
                      )}
                    </td>
                  )}
                  {c.tracking && (
                    <td>
                      {r.status === "Sent" && r.engagement ? (
                        <SignalCell tracked={r.engagement.clicks_tracked} count={r.engagement.click_signals} first={r.engagement.first_click_at} last={r.engagement.last_click_at} kind="click" links={r.engagement.links} />
                      ) : (
                        <span className="muted">—</span>
                      )}
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
          {!rows.length && <p className="table-empty">Nobody here.</p>}
        </div>
        {pages > 1 && (
          <div className="pager">
            <button className="sf-button small" disabled={page === 0} onClick={() => setPage(page - 1)}>
              Previous
            </button>
            <span>
              Page {page + 1} of {pages}
            </span>
            <button className="sf-button small" disabled={page + 1 >= pages} onClick={() => setPage(page + 1)}>
              Next
            </button>
          </div>
        )}
      </section>
    </div>
  );
}

// One dashboard number opened as a tab on the page: every email with that status, across the campaigns this user can
// see, with search and pages (works for any number of emails)
function RecipientsList({ status, label }) {
  const [page, setPage] = useState(0);
  const [query, setQuery] = useState("");
  const [search, setSearch] = useState("");
  const [result, setResult] = useState(null);
  const [error, setError] = useState("");
  useEffect(() => {
    const t = setTimeout(() => setSearch(query.trim()), 300);
    return () => clearTimeout(t);
  }, [query]);
  useEffect(() => setPage(0), [search, status]);
  useEffect(() => {
    let stale = false;
    api
      .campaignRecipients(status, page * 50, 50, search)
      .then((r) => !stale && (setResult(r), setError("")))
      .catch((err) => !stale && setError(err.message));
    return () => {
      stale = true;
    };
  }, [status, page, search]);
  const pages = result ? Math.max(1, Math.ceil(result.total / 50)) : 0;
  const dated = status === "Sent" || status === "Unsubscribed"; // show when the (last) email went
  return (
    <div className="campaign-tab-panel" role="tabpanel" aria-label={label}>
      <div className="campaign-tab-toolbar">
        <b>
          {label}
          {result ? ` (${n(result.total)})` : ""}
        </b>
        <label className="list-search">
          <Icon name="search" size={14} />
          <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search by name, email or campaign" aria-label={`Search ${label}`} />
        </label>
      </div>
      {error && <p className="form-error pad">{error}</p>}
      {!result && !error && <p className="table-empty">Loading…</p>}
      {result && (
        <>
          <div className="table-scroll">
            <table className="sf-table campaign-recipients">
              <thead>
                <tr>
                  <th>Recipient</th>
                  <th>Email</th>
                  <th>Campaign</th>
                  <th>{dated ? "Sent" : "Reason"}</th>
                </tr>
              </thead>
              <tbody>
                {result.items.map((r) => (
                  <tr key={r.id}>
                    <td title={r.name}>{r.lead_id ? <a href={`#/leads/${r.lead_id}`}>{r.name}</a> : r.name}</td>
                    <td title={r.email}>{r.email || <span className="muted">—</span>}</td>
                    <td title={r.campaign}>
                      <a href={`#/campaigns/${r.campaign_id}`}>{r.campaign}</a>
                    </td>
                    <td className={dated ? "nowrap" : "issue-reason"}>
                      {dated
                        ? when(r.sent_at)
                        : r.error || (r.next_attempt_at ? `Next try ${when(r.next_attempt_at)}` : "Waiting to send")}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {!result.items.length && <p className="table-empty">{search ? "No emails match." : "Nothing here."}</p>}
          </div>
          {pages > 1 && (
            <div className="pager">
              <button className="sf-button small" disabled={page === 0} onClick={() => setPage(page - 1)}>
                Previous
              </button>
              <span>
                Page {page + 1} of {n(pages)}
              </span>
              <button className="sf-button small" disabled={page + 1 >= pages} onClick={() => setPage(page + 1)}>
                Next
              </button>
            </div>
          )}
        </>
      )}
    </div>
  );
}

// Email dashboard: the standard campaign numbers, across the campaigns this user can see. Each is a tab on the page
// (Campaigns is the first tab) that lists those emails with search and pages.
//   Sent          delivered to the mail server
//   Queued        waiting to be sent
//   Bounced       the address doesn't work (no mail server, or the server rejected it): never emailed again
//   Failed        not delivered after 3 tries (temporary problems)
//   Unsubscribed  people who got a campaign and then unsubscribed
//   Not sent      excluded when it was their turn: unsubscribed, bounced before, or no email
const pct = (part, whole) => (whole ? `${((part / whole) * 100).toFixed(part && part / whole < 0.1 ? 1 : 0)}%` : "0%");

function dashboardTiles(totals) {
  const e = totals.emails;
  const attempted = e.sent + e.invalid; // emails that reached a mail server, or bounced
  return [
    ["Sent", e.sent, "Sent", "ok", `to ${plural(e.people || 0, "recipient")}`],
    ["Queued", e.queued, "Queued", "info", e.queued ? "waiting to send" : "nothing waiting"],
    ["Bounced", e.invalid, "Invalid", "bad", `${pct(e.invalid, attempted)} bounce rate`],
    ["Failed", e.failed, "Failed", "bad", "after 3 tries"],
    ["Unsubscribed", e.unsubscribed || 0, "Unsubscribed", "warn", `${pct(e.unsubscribed || 0, e.people)} of recipients`],
    ["Not sent", e.left_out, "Skipped", "muted", "excluded at send time"],
  ];
}

function EmailDashboard({ totals, tab, setTab }) {
  return (
    <section className="campaign-metrics" role="tablist" aria-label={`Email campaign totals, ${plural(totals.campaigns, "campaign")}`}>
      {dashboardTiles(totals).map(([label, value, status, tone, note]) => (
        <button
          key={label}
          type="button"
          role="tab"
          aria-selected={tab === status}
          className={`metric ${tone} ${tab === status ? "on" : ""}`}
          onClick={() => setTab(tab === status ? "campaigns" : status)}
          title={tab === status ? "Back to the campaigns" : `Show ${label.toLowerCase()} emails`}
        >
          <span className="metric-label">{label}</span>
          <b>{n(value)}</b>
          <small>{note}</small>
        </button>
      ))}
    </section>
  );
}

// After New Campaign: how many emails were queued and when sending finishes (the backend paces them)
// ---------- Bulk-email progress pop-up ----------
// A campaign that was just sent (from Email Campaigns, or from leads selected on the Leads page) opens a small pop-up in
// the corner: Sent, Queued and Failed (Bounced / Not sent only when there are any), refreshed every few seconds while
// you keep working anywhere in the app. It says when sending is done, and can be minimised or closed (sending carries on).
const WATCH_KEY = "crm-campaign-watch"; // the campaigns being watched, kept for this browser tab
const WATCH_EVENT = "crm-campaign-sending";
const POLL_MS = 5000;

export function watchCampaign(campaign) {
  window.dispatchEvent(new CustomEvent(WATCH_EVENT, { detail: campaign }));
}

function readWatched() {
  try {
    return JSON.parse(sessionStorage.getItem(WATCH_KEY) || "[]");
  } catch {
    return [];
  }
}

function saveWatched(ids) {
  try {
    sessionStorage.setItem(WATCH_KEY, JSON.stringify(ids));
  } catch {
    /* private window: not kept after a refresh */
  }
}

function CampaignProgressCard({ id, first, onClose }) {
  const [c, setC] = useState(first || null);
  const [min, setMin] = useState(false);
  const [error, setError] = useState("");
  const counts = c?.counts || {};
  // finished only when the server says so (Completed / Cancelled): never while emails are queued or waiting to retry
  const { done, success, state } = campaignProgress(c);
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  useEffect(() => {
    let live = true;
    const load = () =>
      api
        .campaign(id, { limit: 1 })
        .then((value) => live && (setC(value), setError("")))
        .catch((err) => live && setError(err.message));
    load();
    const timer = done ? null : setInterval(load, POLL_MS);
    return () => {
      live = false;
      if (timer) clearInterval(timer);
    };
  }, [id, done]);
  // every email sent: the pop-up closes by itself a moment later (even with the pointer on it). Failed, bounced, partly
  // sent or cancelled results stay until closed. The timer is cleared when the pop-up is closed or unmounted.
  useEffect(() => {
    if (!success) return undefined;
    const timer = setTimeout(() => closeRef.current(), CAMPAIGN_SUCCESS_CLOSE_MS);
    return () => clearTimeout(timer);
  }, [success]);
  const total = (counts.total || 0) - (counts.Skipped || 0) - (counts.Cancelled || 0);
  const finished = (counts.Sent || 0) + (counts.Invalid || 0) + (counts.Failed || 0);
  const pct = total ? Math.round((finished / total) * 100) : 0;
  const tiles = [
    ["Sent", counts.Sent, "ok"],
    ["Queued", counts.Queued, "info"],
    ["Failed", counts.Failed, "bad"],
    ...(counts.Invalid ? [["Bounced", counts.Invalid, "bad"]] : []),
    ...(counts.Skipped ? [["Not sent", counts.Skipped, "warn"]] : []),
  ];
  return (
    <section
      className={`campaign-pop${min ? " min" : ""}${done ? " done" : ""}${done && !success ? " attention" : ""}`}
      role="status"
      aria-live="polite"
      aria-label={`Bulk email ${c?.name || ""}`}
    >
      <header>
        <Icon name="mail" size={16} />
        <div>
          <b>{c?.name || "Bulk email"}</b>
          <small>
            {state}
            {!done && c && ` • ${pct}%`}
          </small>
        </div>
        <button className="icon-btn" aria-label={min ? "Show progress" : "Minimise"} title={min ? "Show" : "Minimise"} onClick={() => setMin(!min)}>
          <Icon name={min ? "up" : "down"} size={14} />
        </button>
        <button className="icon-btn" aria-label="Close" title={done ? "Close" : "Close (sending carries on)"} onClick={onClose}>
          <Icon name="close" size={14} />
        </button>
      </header>
      {!min && (
        <div className="campaign-pop-body">
          <div className="campaign-progress">
            <div className="bar">
              <span style={{ width: `${pct}%` }} />
            </div>
          </div>
          <ul className="campaign-pop-counts">
            {tiles.map(([label, value, tone]) => (
              <li key={label} className={tone}>
                <b>{n(value)}</b>
                <span>{label}</span>
              </li>
            ))}
          </ul>
          {error && <p className="form-error">{error}</p>}
          {!done && c?.eta?.finish_by && counts.Queued > 1 && (
            <small className="muted">Should finish by {new Date(c.eta.finish_by).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}. You can keep working.</small>
          )}
          {success && <small className="campaign-pop-success">Sending finished.</small>}
          {done && !success && c?.status !== "Cancelled" && (
            <small className="muted">Some emails weren&apos;t sent: open the campaign to see why.</small>
          )}
          <a className="sf-button small" href={`#/campaigns/${id}`}>
            View Campaign
          </a>
        </div>
      )}
    </section>
  );
}

// Rendered once by App: every campaign being watched, newest at the bottom
export function CampaignProgressPopups() {
  const [watched, setWatched] = useState(() => readWatched().map((id) => ({ id })));
  useEffect(() => {
    const add = (e) => {
      const c = e.detail;
      if (!c?.id) return;
      setWatched((list) => {
        const next = [...list.filter((w) => w.id !== c.id), { id: c.id, first: c }].slice(-3);
        saveWatched(next.map((w) => w.id));
        return next;
      });
    };
    window.addEventListener(WATCH_EVENT, add);
    return () => window.removeEventListener(WATCH_EVENT, add);
  }, []);
  const close = (id) =>
    setWatched((list) => {
      const next = list.filter((w) => w.id !== id);
      saveWatched(next.map((w) => w.id));
      return next;
    });
  if (!watched.length) return null;
  return (
    <div className="campaign-pops">
      {watched.map((w) => (
        <CampaignProgressCard key={w.id} id={w.id} first={w.first} onClose={() => close(w.id)} />
      ))}
    </div>
  );
}

export function queuedMessage(c) {
  const count = c.counts?.Queued ?? 0;
  // one email that is due now: it is being sent (no queue, no finishing time)
  if (count === 1 && (c.status === "Sending" || new Date(c.send_at) <= new Date())) return `Campaign "${c.name}": sending the email now.`;
  const finish = c.eta?.finish_by ? new Date(c.eta.finish_by) : null;
  const sameDay = finish && finish.toDateString() === new Date().toDateString();
  const by = finish
    ? ` - sending will finish by ${finish.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })}${
        sameDay ? "" : ` on ${finish.toLocaleDateString([], { day: "numeric", month: "short" })}`
      }`
    : "";
  return `Campaign "${c.name}": ${plural(count, "email")} queued${by}.`;
}

export default function CampaignsPage({ id, user, data, notify }) {
  const [list, setList] = useState(null);
  const [totals, setTotals] = useState(null); // the email dashboard
  const [error, setError] = useState("");
  const [creating, setCreating] = useState(false);
  const [trackingOpen, setTrackingOpen] = useState(false); // the Admin's Tracking settings
  const [tick, setTick] = useState(0);
  const [tab, setTab] = useState("campaigns"); // "campaigns" or an email status (Sent, Queued, Invalid...)
  useEffect(() => {
    if (id) return;
    api
      .campaigns()
      .then(setList)
      .catch((err) => setError(err.message));
    api
      .campaignSummary()
      .then(setTotals)
      .catch(() => {});
  }, [id, tick]);
  useEffect(() => {
    if (id || !list?.items.some((c) => ["Sending", "Scheduled"].includes(c.status))) return;
    const timer = setInterval(() => setTick((t) => t + 1), 15000);
    return () => clearInterval(timer);
  }, [id, list]);
  if (id) return <CampaignDetail key={id} id={id} user={user} notify={notify} />;
  const canSend = can(user, "send_campaigns");
  return (
    <div className="page">
      <section className="card list-card">
        <header className="list-header campaign-list-header">
          <div className="list-title">
            <ObjectIcon type="campaign" size={32} />
            <div>
              <h1>Email Campaigns</h1>
              {list && (
                <small className="muted">
                  Sending limit: {n(list.sent_last_24h)} of {n(list.limits.per_day)} emails used in the last 24 hours ·{" "}
                  {list.limits.per_minute} per minute
                </small>
              )}
            </div>
          </div>
          <div className="button-group">
            {user.role === "Admin" && (
              <button className="sf-button" onClick={() => setTrackingOpen(true)}>
                Tracking settings
              </button>
            )}
            {canSend && (
              <button className="sf-button brand" onClick={() => setCreating(true)}>
                New Campaign
              </button>
            )}
          </div>
        </header>
        {totals && <EmailDashboard totals={totals} tab={tab} setTab={setTab} />}
        <nav className="campaign-tabs" role="tablist" aria-label="Email Campaigns">
          <button role="tab" aria-selected={tab === "campaigns"} className={tab === "campaigns" ? "on" : ""} onClick={() => setTab("campaigns")}>
            Campaigns{list ? ` (${n(list.items.length)})` : ""}
          </button>
          {totals &&
            dashboardTiles(totals).map(([label, value, status]) => (
              <button key={status} role="tab" aria-selected={tab === status} className={tab === status ? "on" : ""} onClick={() => setTab(status)}>
                {label} ({n(value)})
              </button>
            ))}
        </nav>
        {tab !== "campaigns" && totals && (
          <RecipientsList
            key={tab}
            status={tab}
            label={(dashboardTiles(totals).find((t) => t[2] === tab) || [tab])[0] + (tab === "Unsubscribed" ? "" : " emails")}
          />
        )}
        {error && <p className="form-error pad">{error}</p>}
        <div className="table-scroll" hidden={tab !== "campaigns"}>
          {list?.items.length > 0 && (
          <table className="sf-table campaign-table">
            <thead>
              <tr>
                <th>Campaign</th>
                <th>Status</th>
                <th>Progress</th>
                <th>Bounced</th>
                <th>Failed</th>
                <th>Not sent</th>
                <th>Send time</th>
                <th>Created by</th>
              </tr>
            </thead>
            <tbody>
              {list?.items.map((c) => (
                <tr key={c.id}>
                  <td title={c.name}>
                    <a href={`#/campaigns/${c.id}`}>{c.name}</a>
                  </td>
                  <td>
                    <StatusPill status={c.status} />
                  </td>
                  <td>
                    <Progress counts={c.counts} />
                  </td>
                  <td>{n(c.counts.Invalid)}</td>
                  <td>{n(c.counts.Failed)}</td>
                  <td>{n(c.counts.Skipped)}</td>
                  <td className="nowrap">{when(c.send_at)}</td>
                  <td>{c.created_by}</td>
                </tr>
              ))}
            </tbody>
          </table>
          )}
          {list && !list.items.length && (
            <div className="campaign-empty">
              <span className="campaign-empty-icon">
                <Icon name="mail" size={22} />
              </span>
              <b>No campaigns yet</b>
              <p>
                Email many people at once: start a new campaign and paste their email addresses, or tick leads in{" "}
                <a href="#/leads">Leads</a> and choose Email Campaign.
              </p>
              {canSend && (
                <button className="sf-button brand" onClick={() => setCreating(true)}>
                  New Campaign
                </button>
              )}
            </div>
          )}
          {!list && !error && <p className="table-empty">Loading…</p>}
        </div>
        <p className="campaign-rules">
          <Icon name="mail" size={14} /> Unsubscribed and bounced addresses are never emailed again. Every email has an Unsubscribe link,
          and a Subscribe link until the recipient subscribes.
        </p>
      </section>
      {trackingOpen && <TrackingSettings notify={notify} onClose={() => setTrackingOpen(false)} />}
      {creating && (
        <NewCampaign
          user={user}
          users={data.users || []}
          onClose={() => setCreating(false)}
          onCreated={(c) => {
            setCreating(false);
            notify(queuedMessage(c));
            watchCampaign(c); // the progress pop-up
            window.location.hash = `#/campaigns/${c.id}`;
          }}
        />
      )}
    </div>
  );
}
