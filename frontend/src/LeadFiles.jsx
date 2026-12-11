// Leads and Opportunities lists: Upload (many records at once from Excel / CSV),
// Download (to Excel / CSV, a reason is required) and History (who uploaded / downloaded what, when and why).
// Uploads and downloads are recorded in the Activity Log.
import React, { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { LEAD_STAGES, OPPORTUNITY_STAGES } from "./domain";
import { can } from "./permissions";
import { amount } from "./format";
import { Icon, Pagination, usePaged } from "./ui";
import AdditionalPermissions from "./AdditionalPermissions";

const SAMPLE_LEADS = [
  "First Name,Last Name,Title,Company,Email,Phone,Person Linkedin Url,Website,Company Linkedin Url,Annual Revenue,# Employees,City,State,Country,Region (Country),Lead Source,Lead Owner,Lead Owner Email",
  "Priya,Menon,Head of Operations,Brightline Logistics,priya.menon@brightline.example,+1 512 555 0100,https://www.linkedin.com/in/priya-menon,https://brightline.example,https://www.linkedin.com/company/brightline,12500000,250,Austin,Texas,United States,United States,Website,Ravi Kumar,",
  // a first name is enough (Last Name is optional), and Phone is optional
  "Arjun,,Procurement Lead,Kestrel Foods,arjun@kestrel.example,,,https://kestrel.example,,,,Pune,Maharashtra,India,India,Referral,,",
].join("\n");
// Leads: a row's Lead Owner (name) or Lead Owner Email gives it to that user; the rest go to the Unassigned Pool
// (backend lead_files.lead_owners: the Admin, anyone; a Manager, themselves and their team; a Salesperson, themselves).
const SAMPLE_OPPS = [
  "Opportunity Name,Company,Amount,Close Date,Stage,Contact Name,Contact Email,Lost Reason",
  "Brightline CRM rollout,Brightline Logistics,45000,2026-12-15,Proposal,Priya Menon,priya.menon@brightline.example,",
  "Kestrel renewal,Kestrel Foods,12000,2026-11-30,Won,Rahul Varma,rahul@kestrel.example,",
].join("\n");
const OBJECTS = {
  leads: {
    label: "Leads",
    one: "lead",
    sample: SAMPLE_LEADS,
    // one short line: what's needed, and where the leads go (Check file lists anything skipped, with the reason)
    intro: "Required: First Name and Company. Leads with a Lead Owner (name or email) go to that person; the rest go to the Unassigned Pool.",
    columns: [
      ["Name", (l) => [l.first_name, l.last_name].filter(Boolean).join(" ")],
      ["Title", (l) => l.title],
      ["Company", (l) => l.company],
      ["Email", (l) => l.email],
      ["Location", (l) => l.location],
      ["LinkedIn", (l) => (l.linkedin_url ? "Yes" : "")],
      ["Owner", (l) => l.owner_name || ""],
    ],
    stages: [["all", "All Leads"], ["open", "Open leads"], ...LEAD_STAGES.map((s) => [s.toLowerCase(), s])],
  },
  opportunities: {
    label: "Opportunities",
    one: "opportunity",
    sample: SAMPLE_OPPS,
    intro: "Required: Opportunity Name or Company. Won needs an Amount.",
    columns: [
      ["Opportunity", (o) => o.name],
      ["Company", (o) => o.company],
      ["Stage", (o) => o.stage],
      ["Amount", (o) => amount(o.amount, o.currency || "USD"), "num"], // right-aligned, as in the Opportunities list
      ["Close Date", (o) => o.close_date],
      ["Contact", (o) => o.contact],
    ],
    stages: [["all", "All opportunities I can see"], ["open", "Open opportunities"], ...OPPORTUNITY_STAGES.map((s) => [s.toLowerCase(), s])],
  },
};

function saveText(name, text) {
  const url = URL.createObjectURL(new Blob(["﻿" + text], { type: "text/csv;charset=utf-8" }));
  const link = Object.assign(document.createElement("a"), { href: url, download: name });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function Dialog({ title, onClose, busy, children, footer, wide }) {
  useEffect(() => {
    const key = (e) => e.key === "Escape" && !busy && onClose();
    document.addEventListener("keydown", key);
    return () => document.removeEventListener("keydown", key);
  }, [busy, onClose]);
  return (
    <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && !busy && onClose()}>
      <section className={`modal ${wide ? "" : "small-modal"}`} role="dialog" aria-modal="true" aria-labelledby="files-title">
        <button className="modal-close" aria-label="Close dialog" onClick={onClose} disabled={busy}>
          <Icon name="close" size={18} />
        </button>
        <header className="modal-header">
          <h2 id="files-title">{title}</h2>
        </header>
        <div className="modal-body">{children}</div>
        <div className="modal-footer">{footer}</div>
      </section>
    </div>
  );
}

const n = (x) => Number(x || 0).toLocaleString();

// The rows that weren't imported (duplicates, invalid) and the ones imported with a note (a wrong value left blank,
// an unknown owner): a count for each, and a click shows those rows with the name / company / email from the file.
const ISSUE_GROUPS = [
  ["Duplicate", "Duplicates skipped", "warn"],
  ["Invalid", "Invalid rows skipped", "bad"],
  ["Changed", "Imported with a note", "note"],
];
// the Email column already says which email, and the group says it's a duplicate
const shortReason = (reason) =>
  reason.replace(/ \(duplicate\)$/, "").replace(/^Email \S+ is already in the CRM/, "Email is already in the CRM");

function IssueList({ result, file, company = true }) {
  const issues = [...(result.errors || []), ...(result.warnings || [])].sort((a, b) => a.row - b.row);
  const [shown, setShown] = useState("");
  if (!issues.length) return null;
  const groups = ISSUE_GROUPS.map(([type, label, tone]) => ({ type, label, tone, rows: issues.filter((i) => i.type === type) })).filter(
    (g) => g.rows.length,
  );
  const open = groups.find((g) => g.type === shown);
  const skipped = (result.duplicates || 0) + (result.invalid || 0);
  const quote = (v) => `"${String(v ?? "").replace(/"/g, '""')}"`;
  const download = () =>
    saveText(
      `${(file || "upload").replace(/\.[^.]+$/, "")}-rows-to-review.csv`,
      [
        ["Row", "Result", "Name", ...(company ? ["Company"] : []), "Email", "Reason"].join(","),
        ...issues.map((i) =>
          [i.row, ISSUE_GROUPS.find(([t]) => t === i.type)?.[1] || i.type, i.name, ...(company ? [i.company] : []), i.email, shortReason(i.reason)]
            .map(quote)
            .join(","),
        ),
      ].join("\n"),
    );
  return (
    <section className="issue-list" aria-label="Rows to review">
      <div className="issue-cards">
        {groups.map((g) => (
          <button
            key={g.type}
            type="button"
            className={`issue-card ${g.tone} ${shown === g.type ? "on" : ""}`}
            aria-expanded={shown === g.type}
            onClick={() => setShown(shown === g.type ? "" : g.type)}
          >
            <b>{n(g.type === "Duplicate" ? result.duplicates : g.type === "Invalid" ? result.invalid : g.rows.length)}</b>
            <span>{g.label}</span>
            <small>{shown === g.type ? "Hide" : "View"}</small>
          </button>
        ))}
        <button type="button" className="link issue-download" onClick={download}>
          Download list
        </button>
      </div>
      {open && (
        <div className="issue-preview">
          <h4>
            {open.label} <span className="muted">({n(open.rows.length)})</span>
          </h4>
          <div className="table-scroll issue-scroll">
            <table className="sf-table issue-table">
              <thead>
                <tr>
                  <th>Row</th>
                  <th>Name</th>
                  {company && <th>Company</th>}
                  <th>Email</th>
                  <th>Reason</th>
                </tr>
              </thead>
              <tbody>
                {open.rows.map((i, index) => (
                  <tr key={`${i.row}-${index}`}>
                    <td className="nowrap">{i.row}</td>
                    <td title={i.name}>{i.name || <span className="muted">—</span>}</td>
                    {company && <td title={i.company}>{i.company || <span className="muted">—</span>}</td>}
                    <td title={i.email}>{i.email || <span className="muted">—</span>}</td>
                    <td className="issue-reason">{shortReason(i.reason)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
      {skipped > (result.errors || []).length && (
        <p className="field-hint">The first {n((result.errors || []).length)} skipped rows are listed.</p>
      )}
    </section>
  );
}

function UploadDone({ result, word }) {
  const skipped = (result.duplicates || 0) + (result.invalid || 0);
  return (
    <div className="upload-done" role="status">
      <Icon name="check" size={18} />
      <div>
        <b>
          {n(result.created)} {word} {result.created === 1 ? "was" : "were"} added.
        </b>
        <span>
          {skipped ? ` ${n(skipped)} row${skipped === 1 ? " was" : "s were"} skipped (${n(result.duplicates)} duplicate, ${n(result.invalid)} invalid).` : " No rows were skipped."}
          {result.with_blanks ? ` ${n(result.with_blanks)} added with a note.` : ""}
        </span>
      </div>
    </div>
  );
}

export function UploadLeads({ object = "leads", user, data, onClose, onDone, notify }) {
  const info = OBJECTS[object];
  const admin = user.role === "Admin";
  const leads = object === "leads";
  // opportunities: who owns them (Reassign owner). Leads have no owner choice: they go to the Unassigned Pool
  const canAssign = !leads && (admin || can(user, "reassign_owner"));
  const owners = (data.users || []).filter((u) => u.is_active !== false && u.role !== "Admin");
  const [file, setFile] = useState(null);
  const [owner, setOwner] = useState(admin ? "" : String(user.id));
  const [check, setCheck] = useState(null);
  const [done, setDone] = useState(null); // the result after uploading, kept on screen when rows were skipped
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const input = useRef(null);

  const pick = (f) => {
    setFile(f || null);
    setCheck(null);
    setError("");
  };
  const send = async (dryRun) => {
    if (!file) return setError("Choose an Excel (.xlsx) or CSV file.");
    if (!leads && admin && !owner) return setError(`Choose who will own the uploaded ${info.label.toLowerCase()}.`);
    setBusy(dryRun ? "check" : "upload");
    setError("");
    try {
      // leads: no owner is sent (the Unassigned Pool)
      const result = await api.importData(object, file, { ownerId: leads ? "" : owner, dryRun });
      if (dryRun) setCheck(result);
      else {
        const word = result.created === 1 ? info.one : info.label.toLowerCase();
        notify(leads
          ? `${n(result.created)} ${word} uploaded: ${(result.owners || []).map((o) => `${o.name} ${n(o.count)}`).join(", ")}.`
          : `${n(result.created)} ${word} uploaded and assigned to ${result.owner}.`);
        // stays open only to list skipped rows (notes were already shown by Check file)
        if (result.errors?.length) setDone(result);
        else onDone();
      }
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy("");
    }
  };
  if (done)
    return (
      <Dialog
        title={`Upload ${info.label}`}
        wide
        onClose={onDone}
        footer={
          <button className="sf-button brand" onClick={onDone}>
            Done
          </button>
        }
      >
        <UploadDone result={done} word={done.created === 1 ? info.one : info.label.toLowerCase()} />
        <IssueList result={done} file={done.file} />
      </Dialog>
    );

  return (
    <Dialog
      title={`Upload ${info.label}`}
      wide={!!check}
      busy={!!busy}
      onClose={onClose}
      footer={
        <>
          <button className="sf-button" onClick={onClose} disabled={!!busy}>
            Cancel
          </button>
          {check?.ready > 0 ? (
            <button className="sf-button brand" onClick={() => send(false)} disabled={!!busy} aria-busy={busy === "upload"}>
              {busy === "upload" ? "Uploading…" : `Upload ${n(check.ready)} ${check.ready === 1 ? info.one : info.label.toLowerCase()}`}
            </button>
          ) : (
            <button className="sf-button brand" onClick={() => send(true)} disabled={!!busy || !file} aria-busy={busy === "check"}>
              {busy === "check" ? "Checking…" : "Check file"}
            </button>
          )}
        </>
      }
    >
      <p className="upload-intro">{info.intro}</p>
      <div
        className={`dropzone upload-zone ${file ? "has-file" : ""}`}
        onDragOver={(e) => e.preventDefault()}
        onDrop={(e) => {
          e.preventDefault();
          pick(e.dataTransfer.files[0]);
        }}
      >
        <button type="button" className="sf-button small" onClick={() => input.current.click()} disabled={!!busy}>
          {file ? "Change file" : "Choose file"}
        </button>
        <span className={file ? "" : "muted"}>{file ? `${file.name} (${(file.size / 1024 / 1024).toFixed(1)} MB)` : "or drag an .xlsx or .csv file here"}</span>
        <input ref={input} type="file" hidden accept=".xlsx,.csv" onChange={(e) => (pick(e.target.files[0]), (e.target.value = ""))} />
      </div>
      <button type="button" className="link sample-link" onClick={() => saveText(`SalesTrack-${object}-upload-sample.csv`, info.sample)}>
        Download sample file
      </button>
      {canAssign && (
        <label className="field">
          <span>
            Owner <i>*</i>
          </span>
          <select value={owner} onChange={(e) => (setOwner(e.target.value), setCheck(null))} disabled={!!busy}>
            {admin && <option value="">Choose a Manager or Salesperson</option>}
            {owners.map((u) => (
              <option key={u.id} value={u.id}>
                {u.full_name} ({u.role})
              </option>
            ))}
          </select>
        </label>
      )}
      {check && (
        <div className="upload-check">
          <div className="upload-counts">
            <span>
              <b>{n(check.rows)}</b> rows
            </span>
            <span className="ok">
              <b>{n(check.ready)}</b> ready to upload
            </span>
            {check.duplicates + check.invalid > 0 && (
              <span className="bad">
                <b>{n(check.duplicates + check.invalid)}</b> skipped
              </span>
            )}
          </div>
          <IssueList result={check} file={check.file} />
          {check.owners?.length > 0 && (
            <div className="owner-split" aria-label="Owners">
              <span>Goes to</span>
              {check.owners.map((o) => (
                <span key={o.id} className="owner-pill">
                  {o.name} <b>{n(o.count)}</b>
                </span>
              ))}
            </div>
          )}
          {!leads && (
            <p className="field-hint">
              Owner: <b>{check.owner}</b>
            </p>
          )}
          {check.columns_ignored.length > 0 && <p className="field-hint">Columns not used: {check.columns_ignored.join(", ")}</p>}
          {check.preview.length > 0 && (
            <div className="table-scroll">
              <table className="sf-table upload-preview">
                <thead>
                  <tr>
                    {info.columns.map(([label, , cls]) => (
                      <th key={label} className={cls}>{label}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {check.preview.map((row, i) => (
                    <tr key={i}>
                      {info.columns.map(([label, get, cls]) => (
                        <td key={label} className={cls}>{get(row)}</td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {check.ready === 0 && <p className="form-error">No new records to import.</p>}
        </div>
      )}
      {error && (
        <p className="form-error" role="alert">
          {error}
        </p>
      )}
    </Dialog>
  );
}

export function DownloadLeads({ object = "leads", onClose, notify }) {
  const info = OBJECTS[object];
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const submit = async (e) => {
    e.preventDefault();
    const form = Object.fromEntries(new FormData(e.currentTarget));
    if ((form.reason || "").trim().length < 5) return setError("Enter a reason (at least 5 characters).");
    setBusy(true);
    setError("");
    try {
      const name = await api.exportData(object, {
        reason: form.reason.trim(),
        format: form.format,
        stage: form.stage,
        mine: form.mine === "on" ? "true" : "false",
      });
      notify(`${name} was downloaded.`);
      onClose();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog
      title={`Download ${info.label}`}
      busy={busy}
      onClose={onClose}
      footer={
        <>
          <button className="sf-button" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <button className="sf-button brand" type="submit" form="download-form" disabled={busy} aria-busy={busy}>
            {busy ? "Preparing…" : "Download"}
          </button>
        </>
      }
    >
      <form id="download-form" onSubmit={submit}>
        <div className="form-grid">
          <label className="field">
            <span>{info.label}</span>
            <select name="stage" defaultValue="all">
              {info.stages.map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            <span>Format</span>
            <select name="format" defaultValue="xlsx">
              <option value="xlsx">Excel (.xlsx)</option>
              <option value="csv">CSV (.csv)</option>
            </select>
          </label>
        </div>
        <label className="check-field">
          <input type="checkbox" name="mine" /> Only my {info.label.toLowerCase()}
        </label>
        <label className="field">
          <span>
            Reason <i>*</i>
          </span>
          <textarea name="reason" rows={3} maxLength={300} required placeholder="e.g. Monthly pipeline review" />
        </label>
        <p className="field-hint">Every download is logged with your name, time, filter and reason.</p>
        {error && (
          <p className="form-error" role="alert">
            {error}
          </p>
        )}
      </form>
    </Dialog>
  );
}

// Who uploaded or downloaded leads / opportunities, when, what and why
export function TransferHistory({ object = "leads", onClose }) {
  const info = OBJECTS[object];
  const [rows, setRows] = useState(null);
  const [error, setError] = useState("");
  useEffect(() => {
    api.transferHistory(object).then(setRows).catch((err) => setError(err.message));
  }, [object]);
  return (
    <Dialog
      title={`Upload & Download History: ${info.label}`}
      wide
      onClose={onClose}
      footer={
        <button className="sf-button" onClick={onClose}>
          Close
        </button>
      }
    >
      {error && (
        <p className="form-error" role="alert">
          {error}
        </p>
      )}
      <div className="table-scroll">
        <table className="sf-table history-table">
          <thead>
            <tr>
              <th>Date</th>
              <th>Done By</th>
              <th>Action</th>
              <th>What</th>
              <th>Reason / Details</th>
            </tr>
          </thead>
          <tbody>
            {(rows || []).map((r) => (
              <tr key={r.id}>
                <td className="nowrap">{new Date(r.at).toLocaleString()}</td>
                <td>{r.by}</td>
                <td>
                  <span className={`pill ${r.action === "Download" ? "pill-upcoming" : "pill-ok"}`}>{r.action}</span>
                </td>
                <td>{r.what}</td>
                <td className="muted">{r.details}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {rows && !rows.length && <p className="table-empty">No uploads or downloads yet.</p>}
        {rows === null && !error && <p className="table-empty">Loading…</p>}
      </div>
    </Dialog>
  );
}

// Manage Access > People (Admin): add many users at once. Same rules as Add User; each gets the welcome email.
const SAMPLE_USERS = "Full Name,Email,Role\nPriya Menon,priya.menon@srsconsultinginc.com,Salesperson\nArjun Rao,arjun.rao@srsconsultinginc.com,Manager\n";
function UserPermissionReview({ users, grants, setGrants, busy, canGrant }) {
  const { pageRows, pager } = usePaged(users, "bulk-user-permissions", 15);
  return <>
    <div className="bulk-permission-users">
      {pageRows.map((person) => <section className="bulk-permission-user" key={person.email} aria-label={`Permissions for ${person.full_name}`}>
        <h3>{person.full_name}</h3><p>{person.email} · {person.role}</p>
        {canGrant ? <AdditionalPermissions role={person.role} value={grants[person.email] || {}}
          onChange={(value) => setGrants((previous) => ({ ...previous, [person.email]: value }))} disabled={busy} />
          : <p className="field-hint">Their role's standard permissions apply. Only an Admin can grant more access.</p>}
      </section>)}
    </div>
    <Pagination {...pager} noun="user" label="Permission review pages" />
  </>;
}

export function UploadUsers({ user, onClose, onDone, notify }) {
  const [file, setFile] = useState(null);
  const [check, setCheck] = useState(null);
  const [done, setDone] = useState(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [review, setReview] = useState(false);
  const [grants, setGrants] = useState({});
  const input = useRef(null);
  const pick = (f) => (setFile(f || null), setCheck(null), setError(""), setReview(false), setGrants({}));
  const send = async (dryRun) => {
    if (!file) return setError("Choose an Excel (.xlsx) or CSV file.");
    setBusy(dryRun ? "check" : "upload");
    setError("");
    try {
      const result = await api.importUsers(file, dryRun, dryRun ? {} : grants);
      if (dryRun) setCheck(result);
      else {
        setReview(false);
        notify(`${n(result.created)} user${result.created === 1 ? "" : "s"} added. Each one was emailed a link to set their password.`);
        if (result.errors?.length) setDone(result);
        else onDone();
      }
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy("");
    }
  };
  if (review && check) return (
    <Dialog title="Review each user's permissions" wide busy={!!busy} onClose={() => !busy && setReview(false)} footer={<>
      <button className="sf-button" onClick={() => setReview(false)} disabled={!!busy}>Back</button>
      <button className="sf-button brand" onClick={() => send(false)} disabled={!!busy}>{busy ? "Adding…" : `Add ${n(check.ready)} users`}</button>
    </>}>
      <p>Review each user separately. Grants start off and their selected role stays unchanged.</p>
      <UserPermissionReview users={check.users || check.preview} grants={grants} setGrants={setGrants} busy={!!busy} canGrant={user?.role === "Admin"} />
      {error && <p className="form-error" role="alert">{error}</p>}
    </Dialog>
  );
  if (done)
    return (
      <Dialog
        title="Upload Users"
        wide
        onClose={onDone}
        footer={
          <button className="sf-button brand" onClick={onDone}>
            Done
          </button>
        }
      >
        <UploadDone result={done} word={done.created === 1 ? "user" : "users"} />
        <IssueList result={done} file={done.file} company={false} />
      </Dialog>
    );

  return (
    <Dialog
      title="Upload Users"
      wide={!!check}
      busy={!!busy}
      onClose={onClose}
      footer={
        <>
          <button className="sf-button" onClick={onClose} disabled={!!busy}>
            Cancel
          </button>
          {check?.ready > 0 ? (
            <button className="sf-button brand" onClick={() => setReview(true)} disabled={!!busy}>
              Review permissions
            </button>
          ) : (
            <button className="sf-button brand" onClick={() => send(true)} disabled={!!busy || !file} aria-busy={busy === "check"}>
              {busy === "check" ? "Checking…" : "Check file"}
            </button>
          )}
        </>
      }
    >
      <p className="upload-intro">Add many users from an Excel (.xlsx) or CSV file.</p>
      <ul className="upload-rules">
        {["Required: Full Name, Email", "Role: Salesperson (default), Manager or Admin", "Company emails only", "Each user gets an email with a link to set their password"].map((rule) => (
          <li key={rule}>{rule}</li>
        ))}
      </ul>
      <div
        className={`dropzone upload-zone ${file ? "has-file" : ""}`}
        onDragOver={(e) => e.preventDefault()}
        onDrop={(e) => (e.preventDefault(), pick(e.dataTransfer.files[0]))}
      >
        <button type="button" className="sf-button small" onClick={() => input.current.click()} disabled={!!busy}>
          {file ? "Change file" : "Choose file"}
        </button>
        <span className={file ? "" : "muted"}>{file ? file.name : "or drag it here · .xlsx or .csv, up to 500 users"}</span>
        <input ref={input} type="file" hidden accept=".xlsx,.csv" onChange={(e) => (pick(e.target.files[0]), (e.target.value = ""))} />
      </div>
      <button type="button" className="link sample-link" onClick={() => saveText("SalesTrack-users-upload-sample.csv", SAMPLE_USERS)}>
        Download sample file
      </button>
      {check && (
        <div className="upload-check">
          <div className="upload-counts">
            <span>
              <b>{n(check.rows)}</b> rows
            </span>
            <span className="ok">
              <b>{n(check.ready)}</b> ready to add
            </span>
            {check.duplicates + check.invalid > 0 && (
              <span className="bad">
                <b>{n(check.duplicates + check.invalid)}</b> skipped
              </span>
            )}
          </div>
          <IssueList result={check} file={check.file} company={false} />
          {check.ready > 0 && (
            <p className="field-hint">
              {Object.entries(check.roles).filter(([, count]) => count).map(([role, count]) => `${count} ${role}${count === 1 ? "" : "s"}`).join(" • ")}
              {" "}• Each person receives a link to set their own password.
            </p>
          )}
          {check.preview.length > 0 && (
            <div className="table-scroll">
              <table className="sf-table upload-preview">
                <thead>
                  <tr>
                    <th>Name</th>
                    <th>Email</th>
                    <th>Role</th>
                  </tr>
                </thead>
                <tbody>
                  {check.preview.map((u) => (
                    <tr key={u.email}>
                      <td>{u.full_name}</td>
                      <td>{u.email}</td>
                      <td>{u.role}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {check.ready === 0 && <p className="form-error">No new users to add.</p>}
        </div>
      )}
      {error && (
        <p className="form-error" role="alert">
          {error}
        </p>
      )}
    </Dialog>
  );
}
