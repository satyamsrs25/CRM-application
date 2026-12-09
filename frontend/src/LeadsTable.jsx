// The Leads list: every list view (All Open Leads, My Open Leads, Uploaded Leads...) is loaded from the server
// page by page with search and sorting, so it stays fast with 100,000s of leads. Uploaded leads have Lead Source "Upload".
// The Kanban view uses the same query: one request per status column, each with its own total and its own page of
// cards (Previous / Next per column, cards per page as on the List page). The filters, search and sort are shared.
// Tick the checkboxes to transfer or delete several leads at once (the server checks each lead and skips the ones you can't change):
// a selection bar takes the toolbar's place while leads are ticked.
import React, { useEffect, useLayoutEffect, useRef, useState } from "react";
import { api, apiRequest } from "./api";
import { CellPreview, markCutCells, PreviewCell } from "./CellPreview";
import { leadBoardColumns, leadConvertChoice, POOL_LABEL, POOL_OWNER } from "./domain";
import LeadsKanban from "./LeadsKanban";
import { NewCampaign, queuedMessage, watchCampaign } from "./CampaignsPage";
import { can, canAssignPool, canCreateSales, canRequestPool, seesPoolContacts } from "./permissions";
import { regionName } from "./phone";
import { BulkAssignDialog, BulkRequestDialog } from "./TransferRequests";
import { DateCell, Icon, PAGE_SIZES, Pagination, PhoneReveal, StageBadge } from "./ui";
import { dateTime } from "./format";
import { FilterButton, rangeBounds, Th } from "./Filters";
import {
  boardPages,
  boardQueryKey,
  clampPage,
  defaultSortDirection,
  filterChips,
  inStageBadge,
  latestRequests,
  leadSelectionActions,
  leadsEmptyMessage,
  pageSummary,
  selectionSummary,
  sortText,
  withColumnPage,
} from "./listHelpers";

const PAGE = 15; // leads per page to start with (Rows per page offers more; the server allows up to 500)
// [heading, sort key, column width]. The checkbox, row number and Name stay in view when the table scrolls sideways.
const COLUMNS = [
  ["Name", "name", 180],
  ["Company", "company", 168],
  ["Title", "title", 136],
  ["Email", "email", 196],
  ["Phone", "phone", 172], // wide enough for a shown international number beside the eye button
  // Region: the country chosen beside the phone, by name (empty when none was chosen; never guessed). Not sortable;
  // its header arrow filters by it, like Status (All Regions, Not specified, every country, searchable)
  ["Region", "region", 132, false],
  ["Status", "stage", 124],
  // In stage: how long the lead has been at its Status (from its history, on the server); its header arrow filters by
  // On track / Needs attention / Stalled, and it sorts longest or shortest first, untimed leads last
  ["In stage", "in_stage", 172],
  // Tasks: the last task done (green) and the next one due (amber, red when overdue), with the emails sent; not sortable
  ["Tasks", "tasks", 220, false],
  ["Source", "source", 104],
  ["Owner", "owner", 144], // "Unassigned" for a lead in the Unassigned Pool
  // who the lead was last transferred to, and when (empty when it never changed owner)
  ["Transferred To", "transferred", 200],
  // who added the lead (by hand or by an upload): not always its owner, since uploads go to the Unassigned Pool
  ["Created By", "created_by", 144],
  ["Created", "created", 108],
  ["Last Modified", "modified", 124],
];

// a cell that keeps to one line; the cells with names, companies and emails are PreviewCells (full value on hover,
// focus or ⋯), the others show theirs in a tooltip
const Cell = ({ children, title, className = "" }) => (
  <td className={`cell ${className}`} title={title ?? (typeof children === "string" ? children : undefined)}>
    {children}
  </td>
);

// The In stage badge: green on track, amber needs attention, red stalled, grey when not timed (Not started, Not
// recorded); a dash for a closed lead. The full wording is the tooltip and what a screen reader says.
function InStage({ clock, stage, pooled }) {
  const badge = inStageBadge(clock, stage, pooled);
  if (!badge) return null;
  const label = clock.since ? `${badge.label} (since ${dateTime(clock.since)})` : badge.label;
  return (
    <span className={badge.tone === "closed" ? "in-stage-none" : `stage-badge in-stage ${badge.tone}`} title={label}>
      <span aria-hidden="true">{badge.text}</span>
      <span className="sr-only">{label}</span>
    </span>
  );
}

// The Tasks cell: "✓ Follow-up call · 2 Dec" (the last task done), "Next: Conduct demo · 9 Dec" (overdue in red) and
// how many emails the CRM sent; full text on hover
function TaskSummary({ summary, name = "" }) {
  // the automatic tasks are named "Make first contact - <lead>": the row already says who
  const short = (title) => (name && title?.endsWith(` - ${name}`) ? title.slice(0, -(name.length + 3)) : title);
  if (!summary || (!summary.last_done && !summary.next && !summary.emails_sent)) return <span className="muted">No tasks</span>;
  const day = (value) => (value ? new Date(value).toLocaleDateString(undefined, { day: "numeric", month: "short" }) : "");
  const lines = [
    summary.last_done && `Done: ${summary.last_done}${summary.last_done_at ? ` (${dateTime(summary.last_done_at)})` : ""}`,
    summary.next && `Next: ${summary.next}${summary.next_due ? ` (due ${dateTime(summary.next_due)})` : ""}${summary.next_overdue ? ", overdue" : ""}`,
    summary.emails_sent ? `Emails sent: ${summary.emails_sent}` : "",
  ].filter(Boolean);
  return (
    <span className="task-summary" title={lines.join("\n")}>
      {summary.last_done && (
        <span className="task-summary-done">
          <span aria-hidden="true">✓</span> {short(summary.last_done)} <small>{day(summary.last_done_at)}</small>
        </span>
      )}
      {summary.next && (
        <span className={`task-summary-next${summary.next_overdue ? " overdue" : ""}`}>
          {summary.next_overdue ? "Overdue" : "Next"}: {short(summary.next)} <small>{day(summary.next_due)}</small>
        </span>
      )}
      {!!summary.emails_sent && <small className="muted">Emails sent: {summary.emails_sent}</small>}
    </span>
  );
}

const plural = (n, word = "lead") => `${Number(n).toLocaleString()} ${word}${n === 1 ? "" : "s"}`;

// One line about the leads that were left out, e.g. "2 skipped: Ana Ruiz (converted), Lead 41 (not found)"
const skippedText = (skipped) =>
  skipped.length
    ? ` ${plural(skipped.length)} skipped: ${skipped
        .slice(0, 3)
        .map((s) => `${s.name} (${s.reason})`)
        .join("; ")}${skipped.length > 3 ? ` and ${skipped.length - 3} more` : ""}.`
    : "";

// A select-all checkbox that also shows the "some selected" dash
function Check({ checked, some = false, onChange, label, inputRef, disabled = false }) {
  const own = useRef(null);
  const ref = inputRef || own;
  useEffect(() => {
    if (ref.current) ref.current.indeterminate = some && !checked;
  }, [some, checked, ref]);
  return (
    <input ref={ref} type="checkbox" className="row-check" checked={checked} onChange={onChange} aria-label={label} title={label} disabled={disabled} />
  );
}

// Transfer / delete dialog for the selected leads
// A short explanation with OK (nothing is saved or sent)
function NoticeDialog({ title, message, onClose }) {
  const ok = useRef(null);
  useEffect(() => {
    ok.current?.focus();
    const key = (e) => e.key === "Escape" && onClose();
    document.addEventListener("keydown", key);
    return () => document.removeEventListener("keydown", key);
  }, [onClose]);
  return (
    <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <section className="modal small-modal" role="alertdialog" aria-modal="true" aria-labelledby="notice-title" aria-describedby="notice-text">
        <button className="modal-close" aria-label="Close dialog" onClick={onClose}>
          <Icon name="close" size={18} />
        </button>
        <header className="modal-header">
          <h2 id="notice-title">{title}</h2>
        </header>
        <div className="modal-body">
          <p id="notice-text">{message}</p>
        </div>
        <footer className="modal-footer">
          <button ref={ok} className="sf-button brand" onClick={onClose}>
            OK
          </button>
        </footer>
      </section>
    </div>
  );
}

function BulkDialog({ action, count, users, me, onClose, onDone }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const transfer = action.type === "transfer";
  useEffect(() => {
    const key = (e) => e.key === "Escape" && !busy && onClose();
    document.addEventListener("keydown", key);
    return () => document.removeEventListener("keydown", key);
  }, [busy, onClose]);
  const submit = async (e) => {
    e.preventDefault();
    const v = Object.fromEntries(new FormData(e.currentTarget));
    setBusy(true);
    setError("");
    try {
      const res = transfer
        ? await api.bulkTransferLeads(action.ids, Number(v.to_user_id), v.note)
        : await api.bulkDeleteLeads(action.ids);
      onDone(res);
    } catch (err) {
      setError(err.message);
      setBusy(false);
    }
  };
  return (
    <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && !busy && onClose()}>
      <section className="modal small-modal" role="dialog" aria-modal="true" aria-labelledby="bulk-title">
        <button className="modal-close" aria-label="Close dialog" onClick={onClose} disabled={busy}>
          <Icon name="close" size={18} />
        </button>
        <header className="modal-header">
          <h2 id="bulk-title">{transfer ? `Transfer ${plural(count)}` : `Delete ${plural(count)}`}</h2>
        </header>
        <form onSubmit={submit}>
          <div className="modal-body bulk-form">
            {transfer ? (
              <>
                <p className="field-hint">
                  Each lead continues at its stage with its history. Its open follow-ups, due dates and reminders go to the new owner, who
                  is told what's next. Converted or closed leads, and leads you can't transfer, are skipped.
                </p>
                <label className="field">
                  <span>
                    <abbr title="required">*</abbr> Transfer to
                  </span>
                  <select name="to_user_id" required defaultValue="">
                    <option value="" disabled>
                      Select a user…
                    </option>
                    {users
                      .filter((u) => u.is_active !== false)
                      .map((u) => (
                        <option key={u.id} value={u.id}>
                          {u.full_name} ({u.role}){u.id === me?.id ? " - me" : ""}
                        </option>
                      ))}
                  </select>
                </label>
                <label className="field">
                  <span>Note</span>
                  <textarea name="note" rows={3} maxLength={300} />
                </label>
              </>
            ) : (
              <p className="modal-subtitle confirm-text">
                You can restore {count === 1 ? "it" : "them"} from Deleted Leads within 90 days. Converted leads are skipped.
              </p>
            )}
            {error && (
              <p className="form-error" role="alert">
                {error}
              </p>
            )}
          </div>
          <div className="modal-footer">
            <button type="button" className="sf-button" onClick={onClose} disabled={busy}>
              Cancel
            </button>
            <button type="submit" className={`sf-button ${transfer ? "brand" : "danger"}`} disabled={busy} aria-busy={busy}>
              {busy ? "Working…" : transfer ? "Transfer" : "Delete"}
            </button>
          </div>
        </form>
      </section>
    </div>
  );
}


export default function LeadsTable({
  view,
  activity = null, // Home's pills: "upcoming" | "past" | "none"
  createdFrom = null, // Home's period: created_at in [createdFrom, createdTo)
  createdTo = null,
  viewName = "",
  stage,
  filters = {},
  defs = [],
  onFilter,
  onSummary,
  refresh = 0,
  mode = "table",
  onMode,
  user,
  setModal,
  users = [],
  notify = () => {},
  reload = () => Promise.resolve(),
  preset = null, // a saved view or Clear All sets the search (and the sort): { search, sort?, nonce }
  onState, // tells the page the search and sort in use (Save as View, Update View, unsaved changes)
  tasks = [], // the tasks this user can see (the board cards' next task; nothing is asked for per card)
  openTask,
  openEmail,
  // the search box is in the page header (ListView.jsx): its text and setter. Without them the table keeps its own.
  search: headerSearch,
  onSearch,
}) {
  const [ownSearch, setOwnSearch] = useState("");
  const search = onSearch ? headerSearch || "" : ownSearch;
  const setSearch = onSearch || setOwnSearch;
  const [term, setTerm] = useState("");
  const [sort, setSort] = useState({ col: "created", dir: "desc" });
  const [page, setPage] = useState(0);
  const [size, setSize] = useState(PAGE); // rows per page (the server's limit)
  const [result, setResult] = useState(null);
  const [board, setBoard] = useState(null); // Kanban: { stage: { total, items } } for the columns this list can have
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  // Kanban: cards per column (the List page's choices), each column's page for the current board query, and the
  // columns being loaded
  const [cardSize, setCardSize] = useState(PAGE);
  const [colPages, setColPages] = useState({ key: "", pages: {} });
  const [busyCols, setBusyCols] = useState({});
  const requests = useRef(latestRequests());
  const loadedBoard = useRef({ key: null, reload: null, pages: {} });
  const [selected, setSelected] = useState(() => new Set());
  const [bulk, setBulk] = useState(null); // { type: "transfer" | "delete", ids }
  const [campaignFor, setCampaignFor] = useState(null); // lead ids for "Email" (a campaign to the selected leads)
  const [poolRequest, setPoolRequest] = useState(null); // lead ids for Request Assignment (Unassigned Pool)
  const [assignFor, setAssignFor] = useState(null); // { pooled, owned }: Assign for the ticked pooled leads
  // a short explanation with OK: "one lead at a time" when Convert is chosen with several ticked, or why an action is off
  const [notice, setNotice] = useState(null); // { title, message }
  // long values end in "…"; their full value opens in this preview (CellPreview.jsx), which replaces "Wrap text"
  const preview = useRef(null);
  const tableRef = useRef(null);
  const [scrolled, setScrolled] = useState(false); // the table is scrolled sideways (shadow beside the Name column)
  const [again, setAgain] = useState(0); // reloads the list after a bulk action, or on Try again
  const selectAll = useRef(null);
  const kanban = mode === "kanban";
  const columns = leadBoardColumns(view, stage || filters.stage, filters.owner, { poolContacts: seesPoolContacts(user) });

  useEffect(() => {
    const t = setTimeout(() => (setTerm(search.trim()), setPage(0)), 350); // search after typing stops
    return () => clearTimeout(t);
  }, [search]);
  useEffect(() => {
    if (!preset) return;
    if (preset.search !== undefined) {
      setSearch(preset.search);
      setTerm(preset.search.trim());
    }
    if (preset.sort) setSort(preset.sort);
    setPage(0);
  }, [preset?.nonce]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => onState?.({ search: term, sort }), [term, sort.col, sort.dir]); // eslint-disable-line react-hooks/exhaustive-deps
  const filterKey = JSON.stringify(filters);
  useEffect(() => setPage(0), [view, stage, filterKey]);
  useEffect(() => setSelected(new Set()), [view, stage, filterKey, term, kanban]); // a new list starts with nothing ticked

  // GET /leads/page with the list view, filters, search and sort (the List page and every Kanban column)
  const load = (extra) => {
    const params = new URLSearchParams({ view, sort: sort.col, direction: sort.dir });
    if (activity) params.set("activity", activity);
    if (createdFrom) params.set("created_from", createdFrom);
    if (createdTo) params.set("created_to", createdTo);
    if (filters.source) params.set("source", filters.source);
    if (filters.owner) params.set("owner", filters.owner);
    if (filters.region) params.set("region", filters.region); // filtered on the server, before paging (List and Kanban)
    if (filters.in_stage) params.set("in_stage", filters.in_stage); // the same: On track, Needs attention or Stalled
    for (const key of ["created", "modified"]) {
      if (!filters[key]) continue;
      const [from, to] = rangeBounds(filters[key], filters[`${key}_from`], filters[`${key}_to`]);
      if (from) params.set(`${key}_from`, from.toISOString());
      if (to) params.set(`${key}_to`, to.toISOString());
    }
    if (term) params.set("search", term);
    for (const [key, value] of Object.entries(extra)) params.set(key, value); // a board column's own stage / owner
    return apiRequest(`/leads/page?${params}`);
  };

  useEffect(() => {
    if (kanban) return undefined;
    let current = true;
    setLoading(true);
    // a failed load shows the error with Try again, not the previous list's rows or an empty-list message
    load({ ...(stage || filters.stage ? { stage: stage || filters.stage } : {}), offset: page * size, limit: size, with_stalled: "true" })
      .then((r) => current && (setResult(r), setError(""), setLoading(false)))
      .catch((err) => current && (setError(err.message), setLoading(false), setResult(null)));
    return () => {
      current = false;
    };
  }, [kanban, view, stage, filterKey, term, sort, page, size, refresh, again]); // eslint-disable-line react-hooks/exhaustive-deps

  // Kanban: one request per shown column, for that column's page. A new board query (list view, filters, search, sort,
  // cards per page) loads every column from its first page; Previous / Next loads only that column; a saved stage
  // change (refresh) or Try again reloads every column at its page. Only the latest request of a column is shown.
  const boardKey = boardQueryKey({ view, stage: stage || filters.stage, filters, search: term, sort, size: cardSize });
  const pagesNow = boardPages(colPages, boardKey);
  const shownColumns = columns.filter((c) => !c.excluded);
  // the Unassigned column holds the pooled leads; when it is on the board, the stage columns leave them out, so each
  // lead is on the board once and the totals add up
  const poolShown = shownColumns.some((c) => c.pool);
  const columnQuery = (column) =>
    column.pool
      ? { owner: POOL_OWNER }
      : { stage: column.stage, ...(column.view ? { view: column.view } : {}), ...(poolShown ? { assigned: "true" } : {}) };
  useEffect(() => {
    if (!kanban) {
      loadedBoard.current = { key: null, reload: null, pages: {} };
      return;
    }
    const reload = `${refresh}|${again}`;
    const last = loadedBoard.current;
    const newQuery = last.key !== boardKey;
    const everything = newQuery || last.reload !== reload;
    const todo = shownColumns.filter((c) => everything || (last.pages[c.stage] || 0) !== (pagesNow[c.stage] || 0));
    loadedBoard.current = { key: boardKey, reload, pages: pagesNow };
    if (newQuery) {
      requests.current.forgetAll(); // answers to the previous query are dropped
      setBoard(null);
    }
    todo.forEach((col) => {
      const column = col.stage;
      const at = pagesNow[column] || 0;
      const id = requests.current.start(column);
      setBusyCols((b) => ({ ...b, [column]: true }));
      // the stage columns also count their stalled leads (the column header and the Stalled toggle); the Unassigned
      // column's waiting time is never rated
      load({ ...columnQuery(col), offset: at * cardSize, limit: cardSize, ...(col.pool ? {} : { with_stalled: "true" }) })
        .then((r) => {
          if (!requests.current.isLatest(column, id)) return;
          const fixed = clampPage(at, r.total, cardSize);
          if (fixed !== at) {
            // fewer cards than before (a stage change moved some out): show the column's last page instead
            setColPages((state) => withColumnPage(state, boardKey, column, fixed));
            return;
          }
          setBoard((b) => ({ ...(b || {}), [column]: { ...r, page: at } }));
          setError("");
        })
        .catch((err) => requests.current.isLatest(column, id) && setError(err.message))
        .finally(() => requests.current.isLatest(column, id) && setBusyCols((b) => ({ ...b, [column]: false })));
    });
  }, [kanban, boardKey, JSON.stringify(pagesNow), refresh, again]); // eslint-disable-line react-hooks/exhaustive-deps
  const goToColumnPage = (column, at) => setColPages((state) => withColumnPage(state, boardKey, column, at));
  const boardBusy = shownColumns.some((c) => busyCols[c.stage]);
  const boardLoaded = !!board && shownColumns.every((c) => board[c.stage]);

  const loaded = kanban ? boardLoaded : result;
  const total = kanban
    ? shownColumns.reduce((sum, c) => sum + (board?.[c.stage]?.total || 0), 0)
    : result?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / size));
  // Stalled (the filter row's toggle): every filter but In stage, before paging; on the board, its stage columns together
  const stalled = kanban
    ? boardLoaded
      ? shownColumns.reduce((sum, c) => sum + (board?.[c.stage]?.stalled || 0), 0)
      : null
    : result?.stalled ?? null;
  // fewer leads than before (a delete, a transfer, another page size): a page past the end moves back to the last one
  useEffect(() => {
    if (!kanban && result) setPage((p) => clampPage(p, result.total, size));
  }, [result, size, kanban]);
  const sortBy = (col) => {
    setSort((s) => ({ col, dir: s.col === col && s.dir === "asc" ? "desc" : "asc" }));
    setPage(0);
  };
  const sortLabel = COLUMNS.find(([, c]) => c === sort.col)?.[0];
  // the count and sort order are shown under the list title (ListView)
  useEffect(() => {
    onSummary?.({ loaded: !!loaded, failed: !loaded && !!error, total, stalled, sort: sortText(sortLabel, sort.col, sort.dir) });
  }, [!!loaded, !!error, total, stalled, sortLabel, sort.col, sort.dir]); // eslint-disable-line react-hooks/exhaustive-deps

  // Selection: ticks stay when you change pages, so you can pick leads from several pages
  const items = result?.items || [];
  // which values are cut off ("…"), after each page renders and whenever the table's width changes
  useLayoutEffect(() => markCutCells(tableRef.current), [items]);
  useEffect(() => preview.current?.close(), [items, kanban]); // a new page, sort or view: no preview left behind
  useEffect(() => {
    const table = tableRef.current;
    if (kanban || !table || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => markCutCells(table));
    observer.observe(table);
    document.fonts?.ready.then(() => markCutCells(table)).catch(() => {});
    return () => observer.disconnect();
  }, [kanban, !!result]); // eslint-disable-line react-hooks/exhaustive-deps
  // the rows seen so far, so a lead ticked on another page can still be opened in the Convert popup
  const seen = useRef(new Map());
  items.forEach((lead) => seen.current.set(lead.id, lead));
  // Convert to Opportunity: one open lead you may convert (owner or "Edit team records"; the Admin included)
  const convertChoice = leadConvertChoice([...selected].map((id) => seen.current.get(id)), (lead) => ({
    canEdit: lead.owner_id === user?.id || can(user, "edit_team_records"),
    canCreateSales: canCreateSales(user),
  }));
  const canTransferAny = !!user && (user.role === "Admin" || can(user, "reassign_owner") || can(user, "transfer_leads"));
  const pageIds = items.map((l) => l.id);
  const ticked = selectionSummary(selected, pageIds);
  const allOnPage = pageIds.length > 0 && ticked.onPage === pageIds.length;
  const toggle = (id) =>
    setSelected((s) => {
      const next = new Set(s);
      next.has(id) ? next.delete(id) : next.add(id);
      return next;
    });
  const togglePage = () =>
    setSelected((s) => {
      const next = new Set(s);
      pageIds.forEach((id) => (allOnPage ? next.delete(id) : next.add(id)));
      return next;
    });
  const clearSelection = () => {
    setSelected(new Set());
    requestAnimationFrame(() => selectAll.current?.focus()); // the bar goes away: keep the keyboard in the table
  };
  // a Salesperson asks for ticked leads from the Unassigned Pool (only the ticked ones: never the whole pool)
  // All Open Leads lists the pool as well as their own leads: with any pooled lead ticked, Request Assignment is the
  // only action offered (for the pooled ones); the server refuses anything else on them too
  const asksForPool = canRequestPool(user);
  const pooledIds = asksForPool ? [...selected].filter((id) => seen.current.get(id)?.in_pool) : [];
  const pooledTicked = pooledIds.length > 0;
  // Assign (the Admin, or a Manager with Reassign owner): the ticked leads still in the Unassigned Pool get one owner;
  // owned leads ticked beside them are listed as left out, never reassigned
  const canAssign = canAssignPool(user);
  const assignable = canAssign ? [...selected].filter((id) => seen.current.get(id)?.in_pool) : [];
  // the actions for the ticked leads (listHelpers.js): Request Assignment, Convert, Assign, Email Campaign, Transfer,
  // Delete
  const actions = leadSelectionActions({
    count: selected.size,
    convertChoice,
    canCampaign: can(user, "send_campaigns"),
    canTransfer: canTransferAny,
    canRequest: pooledTicked,
    poolOnly: asksForPool && (view === "unassigned" || pooledTicked),
    canAssign,
    canEmail: !!openEmail && can(user, "send_emails"),
    pooledTicked,
    pooled: assignable.length,
  });
  const run = {
    // opens the usual Convert popup for the one ticked lead (nothing is converted until it's saved);
    // with several ticked it only explains (no request is sent)
    convert: () =>
      convertChoice.explain ? setNotice({ title: "Convert to Opportunity", message: convertChoice.explain }) : setModal(convertChoice.action),
    // a campaign to the ticked leads (unsubscribed / invalid emails are left out)
    campaign: () => setCampaignFor([...selected]),
    // the Outreach Agent writes each ticked lead's stage email, to review and send by SMTP
    email: () =>
      openEmail({ records: [...selected].map((id) => ({ field: "lead_id", id, name: seen.current.get(id)?.name || `Lead ${id}` })) }),
    transfer: () => setBulk({ type: "transfer", ids: [...selected] }),
    delete: () => setBulk({ type: "delete", ids: [...selected] }),
    request: () => setPoolRequest({ ids: pooledIds, others: selected.size - pooledIds.length }),
    assign: () => {
      const row = (id) => seen.current.get(id) || { id, name: `Lead ${id}` };
      setAssignFor({
        pooled: assignable.map((id) => ({ id, name: row(id).name })),
        owned: [...selected].filter((id) => !assignable.includes(id)).map((id) => ({ id, name: row(id).name, note: row(id).owner_name ? `owner ${row(id).owner_name}` : "" })),
      });
    },
  };
  const finish = (res) => {
    const transfer = bulk.type === "transfer";
    const done = transfer ? res.transferred : res.deleted;
    notify(
      (done
        ? transfer
          ? `${plural(done)} transferred to ${res.to}.`
          : `${plural(done)} deleted.`
        : transfer
          ? "No leads were transferred."
          : "No leads were deleted.") + skippedText(res.skipped || []),
    );
    setBulk(null);
    setSelected(new Set());
    setAgain((n) => n + 1);
    reload().catch(() => {});
  };

  const clearSearch = () => {
    setSearch("");
    setTerm("");
    setPage(0);
  };
  const chips = filterChips(defs, filters);
  const empty = leadsEmptyMessage({ search: !!term, filtered: chips.length > 0, view, viewName });
  const selecting = !kanban && selected.size > 0;
  const summary = pageSummary({ start: page * size, size, total, noun: "lead" });

  return (
    <>
      <section className="card table-card leads-card" aria-label={`${viewName || "Leads"} list`}>
        {selecting ? (
          // while leads are ticked, the bar takes the toolbar's place (searching, filtering or switching to Kanban
          // would clear the ticks)
          <div className="selection-bar" role="region" aria-label="Selected leads">
            <p className="selection-summary">
              <b aria-live="polite">{plural(ticked.count)} selected</b>
              <span>{ticked.where}</span>
              {pooledTicked && pooledIds.length < selected.size && (
                <span className="selection-pool-note">
                  {plural(pooledIds.length)} in the Unassigned Pool: untick {pooledIds.length === 1 ? "it" : "them"} for actions on your own
                  leads
                </span>
              )}
            </p>
            <button type="button" className="link selection-clear" onClick={clearSelection}>
              Clear selection
            </button>
            <div className="selection-actions">
              {actions.map((a) => (
                <button
                  key={a.key}
                  type="button"
                  className={`sf-button ${a.danger ? "danger-text" : ""}`}
                  aria-disabled={a.disabled || undefined}
                  aria-describedby={a.disabled && a.reason ? `lead-action-${a.key}-why` : undefined}
                  title={a.disabled ? a.reason : undefined}
                  // an action that is off sends nothing: it says why (as the Actions menu did under the item)
                  onClick={() => (a.disabled ? a.reason && setNotice({ title: a.label, message: a.reason }) : run[a.key]())}
                >
                  {a.label}
                </button>
              ))}
            </div>
            {actions
              .filter((a) => a.disabled && a.reason)
              .map((a) => (
                <span key={a.key} id={`lead-action-${a.key}-why`} className="sr-only">
                  {a.reason}
                </span>
              ))}
          </div>
        ) : (
          (!onSearch || chips.length > 0) && (
          <div className="leads-toolbar">
            {!onSearch && (
            <div className="list-search leads-search">
              <Icon name="search" size={14} />
              <input
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                onKeyDown={(e) => e.key === "Escape" && search && (e.stopPropagation(), clearSearch())}
                placeholder="Search name, company, email, phone…"
                aria-label="Search this list"
              />
              {search && (
                <button type="button" className="search-clear" onClick={clearSearch} aria-label="Clear search" title="Clear search">
                  <Icon name="close" size={14} />
                </button>
              )}
            </div>
            )}
            {chips.length > 0 && (
              <div className="filter-chips" role="group" aria-label="Applied filters">
                {chips.map((c) => (
                  <span key={c.key} className="filter-chip">
                    <span>{c.text}</span>
                    <button type="button" onClick={() => onFilter(c.without)} aria-label={`Remove filter ${c.text}`} title="Remove this filter">
                      <Icon name="close" size={12} />
                    </button>
                  </span>
                ))}
                <button type="button" className="link clear-all" onClick={() => (onFilter({}), clearSearch())}>
                  Clear all
                </button>
              </div>
            )}
            <div className="toolbar-end">
              {onMode && (
                <div className="toggle-group view-toggle" role="group" aria-label="Display as">
                  <button type="button" className={kanban ? "" : "on"} onClick={() => onMode("table")} aria-pressed={!kanban}>
                    <Icon name="list" size={15} />
                    <span>List</span>
                  </button>
                  <button type="button" className={kanban ? "on" : ""} onClick={() => onMode("kanban")} aria-pressed={kanban}>
                    <Icon name="kanban" size={15} />
                    <span>Kanban</span>
                  </button>
                </div>
              )}
            </div>
          </div>
          )
        )}
        {error && (
          <div className="alert leads-alert" role="alert">
            <Icon name="warn" size={16} />
            <span>
              <b>The leads couldn&apos;t be loaded.</b> {error}
            </span>
            <button type="button" className="sf-button small" onClick={() => setAgain((n) => n + 1)} disabled={kanban ? boardBusy : loading}>
              {(kanban ? boardBusy : loading) ? "Trying…" : "Try again"}
            </button>
          </div>
        )}
        {kanban && (
          // the List page's filters, as buttons (the board has no column headers), with the sort and cards per column
          <div className="board-bar" role="group" aria-label="Kanban filters, sorting and cards per column">
            <div className="board-filters">
              <span className="board-bar-label">Filter</span>
              {/* Region included: the same searchable menu as its column header in the List */}
              {defs
                .filter((def) => !def.multi)
                .map((def) => (
                  <FilterButton key={def.key} def={def} values={filters} onChange={onFilter} />
                ))}
              {chips.length > 0 && (
                <button type="button" className="link board-clear" onClick={() => onFilter({})}>
                  Clear filters
                </button>
              )}
            </div>
            <div className="board-options">
              {/* the field only: each starts in its default order (dates newest first, text A–Z); the summary under
                  the page title says the order in use */}
              <label className="board-select">
                <span>Sort by</span>
                <select value={sort.col} onChange={(e) => setSort({ col: e.target.value, dir: defaultSortDirection(e.target.value) })}>
                  {COLUMNS.filter(([, , , sortable]) => sortable !== false).map(([label, col]) => (
                    <option key={col} value={col}>
                      {label}
                    </option>
                  ))}
                </select>
              </label>
              <label className="board-select">
                <span>Cards per column</span>
                <select value={cardSize} onChange={(e) => setCardSize(Number(e.target.value))}>
                  {PAGE_SIZES.map((n) => (
                    <option key={n} value={n}>
                      {n}
                    </option>
                  ))}
                </select>
              </label>
            </div>
          </div>
        )}
        {kanban ? (
          <LeadsKanban
            columns={columns}
            board={board}
            user={user}
            setModal={setModal}
            size={cardSize}
            pages={pagesNow}
            busy={busyCols}
            onPage={goToColumnPage}
            tasks={tasks}
            openTask={openTask}
            openEmail={openEmail}
            onRequest={canRequestPool(user) ? (lead) => setPoolRequest({ ids: [lead.id], others: 0 }) : null}
          />
        ) : (
          <>
            <div
              className={`table-scroll leads-scroll ${scrolled ? "scrolled" : ""} ${loading && result ? "is-loading" : ""}`}
              role="region"
              aria-label="Leads table"
              tabIndex={0}
              onScroll={(e) => {
                const sideways = e.currentTarget.scrollLeft > 0;
                if (sideways !== scrolled) setScrolled(sideways);
              }}
            >
              <table ref={tableRef} className="sf-table leads-table" aria-busy={loading || undefined}>
                <caption className="sr-only">
                  {viewName || "Leads"}. {result ? summary : "Loading"}. Select a column name to sort; the arrow beside it filters.
                </caption>
                <colgroup>
                  <col style={{ width: 40 }} />
                  <col style={{ width: 44 }} />
                  {COLUMNS.map(([, col, width]) => (
                    <col key={col} style={{ width }} />
                  ))}
                </colgroup>
                <thead>
                  <tr>
                    <th className="select-col sticky-col">
                      <Check
                        inputRef={selectAll}
                        checked={allOnPage}
                        some={ticked.onPage > 0}
                        onChange={togglePage}
                        disabled={!pageIds.length}
                        label={`Select all ${pageIds.length} leads on this page`}
                      />
                    </th>
                    <th className="rownum sticky-col" aria-label="Row number" />
                    {COLUMNS.map(([label, col, , sortable]) => (
                      <Th
                        key={col}
                        label={label}
                        className={col === "name" ? "col-name sticky-col" : ""}
                        sorted={sort.col === col}
                        flip={sort.dir === "asc"}
                        onSort={sortable === false ? undefined : () => sortBy(col)}
                        filter={defs.find((f) => f.key === col && !f.multi)}
                        values={filters}
                        onChange={onFilter}
                      />
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {items.map((l, i) => (
                    <tr key={l.id} className={selected.has(l.id) ? "row-selected" : undefined}>
                      <td className="select-col sticky-col">
                        <input
                          type="checkbox"
                          className="row-check"
                          checked={selected.has(l.id)}
                          onChange={() => toggle(l.id)}
                          aria-label={`Select ${l.name}`}
                        />
                      </td>
                      <td className="rownum sticky-col">{(page * size + i + 1).toLocaleString()}</td>
                      <PreviewCell
                        preview={preview}
                        value={l.name}
                        label="name"
                        href={`#/leads/${l.id}`}
                        linkClass="lead-link"
                        className="col-name sticky-col"
                      />
                      <PreviewCell preview={preview} value={l.company} label="company" className="strong" />
                      <PreviewCell preview={preview} value={l.title} label="title" />
                      <PreviewCell
                        preview={preview}
                        value={l.email}
                        label="email"
                        href={l.email ? `mailto:${l.email}` : undefined}
                        linkClass={l.email_invalid_at ? "email-invalid" : l.unsubscribed_at ? "email-off" : ""}
                        note={l.email_invalid_at ? `Invalid email${l.email_invalid_reason ? `: ${l.email_invalid_reason}` : ""}` : l.unsubscribed_at ? "Unsubscribed" : ""}
                      />
                      <Cell className="phone">
                        <PhoneReveal value={l.phone} />
                      </Cell>
                      {/* the country by the same name as the Region filter's menu (the phone's country list); shown on
                          pooled leads too, whose email, phone and LinkedIn alone stay hidden */}
                      <Cell className="region" title={regionName(l.phone_country) || l.region || "Not specified"}>
                        {regionName(l.phone_country) || l.region || ""}
                      </Cell>
                      <td className="cell">
                        <StageBadge stage={l.stage} />
                      </td>
                      <td className="cell">
                        <InStage clock={l.in_stage} stage={l.stage} pooled={l.in_pool} />
                      </td>
                      <td className="cell">
                        <TaskSummary summary={l.task_summary} name={l.name} />
                      </td>
                      <Cell title={l.uploaded_from ? `Uploaded from ${l.uploaded_from}` : l.source}>{l.source}</Cell>
                      {/* Owner (the full name on hover, focus or ⋯): "Unassigned" while the lead is in the Unassigned
                          Pool; Transferred To shows a later owner and Created By who added it */}
                      <PreviewCell
                        preview={preview}
                        value={l.owner_name || (l.in_pool ? POOL_LABEL : "")}
                        label="owner"
                        className={l.in_pool ? "strong pool-owner" : "strong"}
                      />
                      <Cell
                        className="transferred"
                        title={l.last_transferred_to ? `Transferred to ${l.last_transferred_to} on ${dateTime(l.last_transferred_at)}` : "Not transferred"}
                      >
                        {l.last_transferred_to && (
                          <>
                            {l.last_transferred_to} <small className="muted">{dateTime(l.last_transferred_at)}</small>
                          </>
                        )}
                      </Cell>
                      <PreviewCell preview={preview} value={l.created_by_name} label="creator" />
                      <Cell className="date" title={dateTime(l.created_at)}>
                        <DateCell value={l.created_at} />
                      </Cell>
                      <Cell className="date" title={dateTime(l.updated_at)}>
                        <DateCell value={l.updated_at} />
                      </Cell>
                    </tr>
                  ))}
                </tbody>
              </table>
              {!result && !error && (
                <p className="list-state" role="status">
                  <span className="spinner small" aria-hidden="true" />
                  Loading leads…
                </p>
              )}
              {result && !result.items.length && !loading && (
                <div className="list-state list-empty" role="status">
                  <b>{empty.title}</b>
                  <span>{empty.text}</span>
                  {empty.clear && (
                    <div className="list-state-actions">
                      {term && (
                        <button type="button" className="sf-button" onClick={clearSearch}>
                          Clear search
                        </button>
                      )}
                      {chips.length > 0 && (
                        <button type="button" className="sf-button" onClick={() => onFilter({})}>
                          Clear filters
                        </button>
                      )}
                    </div>
                  )}
                </div>
              )}
            </div>
            {result && (
              <Pagination
                noun="lead"
                label="Leads pages"
                page={page + 1}
                pages={pages}
                size={size}
                total={total}
                start={page * size}
                busy={loading}
                // next to Previous / Next: ticked leads stay ticked on other pages
                note={selected.size > 0 && pages > 1 ? `${plural(selected.size)} selected; ticks stay when you change pages` : ""}
                setPage={(p) => setPage(p - 1)}
                setSize={(n) => (setSize(n), setPage(0))}
              />
            )}
          </>
        )}
      </section>
      <CellPreview ref={preview} />
      {notice && <NoticeDialog title={notice.title} message={notice.message} onClose={() => setNotice(null)} />}
      {bulk && (
        <BulkDialog
          action={bulk}
          count={bulk.ids.length}
          users={users}
          me={user}
          onClose={() => setBulk(null)}
          onDone={finish}
        />
      )}
      {assignFor && (
        <BulkAssignDialog
          pooled={assignFor.pooled}
          owned={assignFor.owned}
          user={user}
          users={users}
          onClose={(changed) => {
            setAssignFor(null);
            if (changed) {
              // the assigned leads leave the pool: start again with nothing ticked, and refresh the list and counts
              setSelected(new Set());
              setAgain((n) => n + 1);
              reload().catch(() => {});
            }
          }}
        />
      )}
      {poolRequest && (
        <BulkRequestDialog
          leadIds={poolRequest.ids}
          others={poolRequest.others}
          onClose={(changed) => {
            setPoolRequest(null);
            if (changed) {
              setSelected(new Set());
              setAgain((n) => n + 1);
            }
          }}
        />
      )}
      {campaignFor && (
        <NewCampaign
          user={user}
          users={users}
          leadIds={campaignFor}
          onClose={() => setCampaignFor(null)}
          onCreated={(c) => {
            setCampaignFor(null);
            setSelected(new Set());
            notify(queuedMessage(c));
            watchCampaign(c); // the progress pop-up
            window.location.hash = `#/campaigns/${c.id}`;
          }}
        />
      )}
    </>
  );
}
