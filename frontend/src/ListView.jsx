import { DownloadLeads, TransferHistory, UploadLeads } from "./LeadFiles";
import { can, canCreateOpportunity, canCreateSales } from "./permissions";
import DeletedLeads from "./DeletedLeads";
import LeadsTable from "./LeadsTable";
import { applyFilters, filterSummary, opts, ownerOptions, Th, useFilters } from "./Filters";
import {
  boardColumns,
  dateFilterOffered,
  IN_STAGE_FILTERS,
  LEAD_DATE_RANGES,
  opportunityClockSummary,
  overdueOrStuck,
  ownerChoiceGroups,
  REGION_NONE,
  toggleCount,
} from "./listHelpers";
import { PHONE_COUNTRIES } from "./phone";
import {
  isPooledLead,
  LEAD_OPEN_STAGES,
  LEAD_SOURCES,
  LEAD_STAGES,
  OPPORTUNITY_OPEN_STAGES,
  OPPORTUNITY_STAGES,
  POOL_LABEL,
  POOL_OWNER,
  UPLOAD_SOURCE,
  initials,
} from "./domain";
import React, { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { amount, compactMoneyMix, CURRENCIES, dateTime, DEFAULT_CURRENCY, maskPhone, shortDate } from "./format";
import { ActionMenu, DateCell, Icon, ObjectIcon, Pagination, PhoneReveal, StageBadge, usePaged } from "./ui";
import { bulkResultMessage, OpportunityBulkDialog } from "./OpportunityBulk";
import { api } from "./api";
import { CardDetails, LeadFilterRow, OpportunityFilterRow, SavedViewDialog } from "./OpportunityTools";

const OPEN_LEAD = LEAD_OPEN_STAGES;
const OPEN_OPP = OPPORTUNITY_OPEN_STAGES;
const KANBAN_STAGES = OPPORTUNITY_STAGES;

const ownerName = (data, id) => data.users.find((u) => u.id === id)?.full_name || "";

// In stage on the Opportunities list: the server's time in the current stage (in_stage), coloured by its rating like
// the Leads list (Won, Lost and Not recorded neutral); the full wording is the tooltip and what a screen reader says
function OpportunityInStage({ clock, stage }) {
  const s = opportunityClockSummary(clock, stage);
  if (!s) return <span className="muted">—</span>;
  const label = clock.since ? `${s.text}${s.badge ? `: ${s.badge}` : ""} (since ${dateTime(clock.since)})` : `Not recorded: ${s.text}`;
  return (
    <span className={`stage-badge in-stage ${s.tone}`} title={label}>
      <span aria-hidden="true">{s.short}</span>
      <span className="sr-only">{label}</span>
    </span>
  );
}
// the In stage column's sort value: seconds when timed; "duration" columns keep untimed ones last either way
const inStageSeconds = (r) => (r.in_stage?.state === "timed" ? r.in_stage.seconds : null);

// Leads list views and their server-side filter (the Leads list is loaded page by page, see LeadsTable.jsx)
const LEAD_VIEWS = {
  "All Open Leads": "all_open",
  "My Open Leads": "my_open",
  "All Leads": "all",
  "My Leads": "my",
  // the Unassigned Pool: leads with no owner yet (every bulk upload). Everyone can list it; the Admin or a Manager
  // assigns a lead from its page, a Salesperson requests one there
  "Unassigned Leads": "unassigned",
  "Converted Leads": "converted",
  "Lost Leads": "lost",
  "Unqualified Leads": "unqualified",
  "Revisit Due": "revisit_due",
  "Uploaded Leads": "uploaded",
  "My Uploaded Leads": "my_uploaded",
  // left out of every email campaign
  "Invalid Emails": "invalid_email",
  "Unsubscribed Leads": "unsubscribed",
  "Working Emails": "email_ok",
  "No Email": "no_email",
  // open leads with no update or activity for 3+ days (the daily No Activity summary links here)
  "No Activity (3+ Days)": "idle",
};

const DELETED_LEADS = "Deleted Leads";

// The list view menu stays short: these views still open from links (Home, notifications, saved views) and show in the
// menu while they are the open view, but aren't listed otherwise.
const MENU_HIDDEN = {
  leads: ["Uploaded Leads", "My Uploaded Leads", "Invalid Emails", "Unsubscribed Leads", "Working Emails", "No Email"],
  opportunities: ["My Open Opportunities", "My Won Opportunities", "My Lost Opportunities"],
};

// List views per object, like the Salesforce "list view" picker
function views(collection, user) {
  const mine = (r) => r.owner_id === user.id;
  return {
    leads: [
      ["All Open Leads", (r) => OPEN_LEAD.includes(r.stage)],
      ["My Open Leads", (r) => mine(r) && OPEN_LEAD.includes(r.stage)],
      ["All Leads", () => true],
      ["My Leads", mine],
      ["Unassigned Leads", isPooledLead],
      ["Converted Leads", (r) => r.stage === "Converted"],
      ["Lost Leads", (r) => r.stage === "Lost"],
      ["Unqualified Leads", (r) => r.stage === "Unqualified"],
      ["Revisit Due", (r) => r.stage === "Revisit" && r.revisit_date && new Date(r.revisit_date) < new Date(new Date().toDateString()).getTime() + 864e5],
      ["Uploaded Leads", () => true],
      ["My Uploaded Leads", () => true],
      ["Invalid Emails", (r) => !!r.email_invalid_at],
      ["Unsubscribed Leads", (r) => !!r.unsubscribed_at],
      ["Working Emails", (r) => !!r.email && !r.email_invalid_at && !r.unsubscribed_at],
      ["No Email", (r) => !r.email],
      ["No Activity (3+ Days)", () => true],
      // the Admin and Managers restore deleted leads to the Unassigned Pool (DeletedLeads.jsx)
      ...(user.role === "Admin" || user.role === "Manager" ? [[DELETED_LEADS, () => false]] : []),
    ],
    opportunities: [
      ["All Opportunities", () => true],
      ["My Opportunities", mine],
      ["My Open Opportunities", (r) => mine(r) && OPEN_OPP.includes(r.stage)],
      ["My Won Opportunities", (r) => mine(r) && r.stage === "Won"],
      ["My Lost Opportunities", (r) => mine(r) && r.stage === "Lost"],
      ["Open Opportunities", (r) => OPEN_OPP.includes(r.stage)],
      ["Won Opportunities", (r) => r.stage === "Won"],
      ["Lost Opportunities", (r) => r.stage === "Lost"],
      // open deals with no update or activity for 3+ days (the daily No Activity summary links here)
      ["No Activity (3+ Days)", (r) => !!r.idle],
    ],
    accounts: [
      ["All Accounts", () => true],
      ["My Accounts", mine],
    ],
    contacts: [
      ["All Contacts", () => true],
      ["My Contacts", mine],
    ],
  }[collection];
}

function columns(collection, data) {
  const link = (r, text) => <a href={`#/${collection}/${r.id}`}>{text}</a>;
  const account = (r) => (r.account_id ? <a href={`#/accounts/${r.account_id}`}>{r.account_name}</a> : "");
  return {
    leads: [
      ["Name", (r) => r.name, (r) => link(r, r.name)],
      ["Title", (r) => r.title || ""],
      ["Company", (r) => r.company || ""],
      ["Phone", (r) => maskPhone(r.phone), (r) => <PhoneReveal value={r.phone} />, "phone"],
      ["Email", (r) => r.email || "", (r) => (r.email ? <a href={`mailto:${r.email}`}>{r.email}</a> : "")],
      ["Status", (r) => r.stage, (r) => <StageBadge stage={r.stage} />],
      ["Source", (r) => r.source || ""],
      ["Owner", (r) => r.owner || ""],
      ["Created", (r) => r.created_at || "", (r) => <DateCell value={r.created_at} />, "date"],
      ["Transferred", (r) => r.last_transferred_at || "", (r) => <DateCell value={r.last_transferred_at} />, "date"],
    ],
    opportunities: [
      ["Opportunity Name", (r) => r.name, (r) => link(r, r.name)],
      // label only (Opportunities table): the same values, link, sorting and filters
      ["Client POC", (r) => r.lead_name || "", (r) => r.lead_id && r.lead_name ? <a href={`#/leads/${r.lead_id}`}>{r.lead_name}</a> : "—"],
      ["Account Name", (r) => r.account_name || "", account],
      ["Amount", (r) => Number(r.value ?? -1), (r) => amount(r.value, r.currency), "num"],
      ["Close Date", (r) => r.expected_close_date || "", (r) => shortDate(r.expected_close_date)],
      ["Stage", (r) => r.stage, (r) => <StageBadge stage={r.stage} />],
      ["In stage", inStageSeconds, (r) => <OpportunityInStage clock={r.in_stage} stage={r.stage} />, "duration"],
      ["Owner", (r) => r.owner || ""],
      ["Created", (r) => r.created_at || "", (r) => <DateCell value={r.created_at} />, "date"],
      ["Last Modified", (r) => r.updated_at || "", (r) => <DateCell value={r.updated_at} />, "date"],
    ],
    accounts: [
      ["Account Name", (r) => r.name, (r) => link(r, r.name)],
      ["Industry", (r) => r.industry || ""],
      ["Phone", (r) => maskPhone(r.phone), (r) => <PhoneReveal value={r.phone} />, "phone"],
      ["Website", (r) => r.website || ""],
      ["Owner", (r) => r.owner_name || ""],
      ["Created", (r) => r.created_at || "", (r) => <DateCell value={r.created_at} />, "date"],
      // the latest change on the account, its contacts, deals, their tasks or emails
      ["Last Activity", (r) => r.last_activity_at || "", (r) => <DateCell value={r.last_activity_at} />, "date"],
    ],
    contacts: [
      ["Name", (r) => r.full_name, (r) => link(r, r.full_name)],
      ["Account Name", (r) => r.account_name || "", account],
      ["Title", (r) => r.job_title || ""],
      ["Phone", (r) => maskPhone(r.phone), (r) => <PhoneReveal value={r.phone} />, "phone"],
      ["Email", (r) => r.email || "", (r) => (r.email ? <a href={`mailto:${r.email}`}>{r.email}</a> : "")],
      ["Owner", (r) => ownerName(data, r.owner_id)],
      ["Created", (r) => r.created_at || "", (r) => <DateCell value={r.created_at} />, "date"],
      ["Last Modified", (r) => r.updated_at || "", (r) => <DateCell value={r.updated_at} />, "date"],
    ],
  }[collection];
}

// Filters per object. Status choices follow the list view (open views offer only open statuses);
// Owner is offered to people who see the team's records, except on "My ..." views.
function filterDefs(collection, data, user, viewName, fixedStage) {
  const team = can(user, "view_team_records") && !viewName.startsWith("My ");
  const owner = team ? [{ key: "owner", column: "Owner", label: "Owner", options: ownerOptions(data.users || [], user), get: (r) => String(r.owner_id) }] : [];
  const created = { key: "created", column: "Created", label: "Created", type: "date", get: (r) => r.created_at };
  const modified = { key: "modified", column: "Last Modified", label: "Last Modified", type: "date", get: (r) => r.updated_at };
  const stages = (all, open) => {
    if (fixedStage) return null;
    if (/Open/.test(viewName)) return open;
    if (/Converted|Won|Lost/.test(viewName)) return null;
    return all;
  };
  const distinct = (list) => [...new Set(list.filter(Boolean))].sort((a, b) => a.localeCompare(b));
  if (collection === "leads") {
    const st = stages(LEAD_STAGES, OPEN_LEAD);
    // Owner: several people and Unassigned (the Unassigned Pool) for everyone, in the filter row above the List and the
    // Kanban (one control: no column arrow or board button). People who see only their own leads get Me and
    // Unassigned. Not on "My ..." views (only the user's own) or Unassigned Leads (the pool already). Filtered on the
    // server before paging, where the list view still decides whose leads (and whether the pool) this user sees.
    const leadGroups = [...ownerChoiceGroups(data.users || [], user, team), { label: "Unassigned Pool", options: [[POOL_OWNER, POOL_LABEL]] }];
    const leadOwner =
      viewName.startsWith("My ") || viewName === "Unassigned Leads"
        ? []
        : [{ key: "owner", label: "Owner", multi: true, groups: leadGroups, options: leadGroups.flatMap((g) => g.options) }];
    // Region (the country chosen beside the phone; not the Location's state): the Region column's filter arrow, like
    // Status (a Region button in the Kanban's filter bar), filtered on the server. All Regions, Not specified, then
    // every country of the phone's country list by name (never a code or calling code), in a menu searchable by name.
    const region = {
      key: "region",
      label: "Region",
      allLabel: "All Regions",
      options: [[REGION_NONE, "Not specified"], ...PHONE_COUNTRIES.map((c) => [c.code, c.name])],
      search: { placeholder: "Search countries", none: "No country matches" },
    };
    // In stage: the In stage column's filter arrow (an In stage button in the Kanban's filter bar), filtered on the
    // server before paging. Leads that aren't timed (Not started, Not recorded, closed) are in All only, so it isn't
    // offered on lists that hold only those (a choice left over from another list is dropped there: validFilters).
    const inStage = /^(Converted|Lost|Unqualified|Unassigned) Leads$/.test(viewName)
      ? []
      : [{ key: "in_stage", label: "In stage", allLabel: "All", options: IN_STAGE_FILTERS }];
    // Created and Last Modified: Any time, Today, Last week, Last month or a custom range (List and Kanban)
    return [
      ...(st ? [{ key: "stage", label: "Lead Status", options: opts(st) }] : []),
      ...inStage,
      { key: "source", label: "Lead Source", options: opts([...LEAD_SOURCES, UPLOAD_SOURCE]) },
      ...leadOwner,
      region,
      { ...created, ranges: LEAD_DATE_RANGES },
      { ...modified, ranges: LEAD_DATE_RANGES },
    ];
  }
  if (collection === "opportunities") {
    const st = stages(OPPORTUNITY_STAGES, OPEN_OPP);
    // In stage: the In stage column's arrow (the server's rating; Won, Lost and Not recorded are in All only), so not
    // offered on the Won / Lost lists. Filtered before paging, List and Kanban alike (the line above says so).
    const inStage = /(Won|Lost) Opportunities$/.test(viewName)
      ? []
      : [{ key: "in_stage", column: "In stage", label: "In stage", allLabel: "All", options: IN_STAGE_FILTERS, get: (r) => r.in_stage?.category || "" }];
    // the filter row above the List and the Kanban (OpportunityTools.jsx): Owner (several people; only those whose deals
    // this user sees, and not on "My ..." views), Currency, and Overdue / Stuck (open deals only, so not on Won / Lost).
    // Closing This Month is the Close Date filter's This month. One value per filter: the row, the column arrows and
    // the line under the title show the same choices.
    const groups = ownerChoiceGroups(data.users || [], user, team);
    const ownerMulti = viewName.startsWith("My ")
      ? []
      : [{ key: "owner", label: "Owner", multi: true, groups, options: groups.flatMap((g) => g.options), get: (r) => String(r.owner_id) }];
    const flagged = /(Won|Lost) Opportunities$/.test(viewName)
      ? []
      : [{ key: "overdue_stuck", label: "Overdue / Stuck", toggle: true, options: [["1", "Overdue / Stuck"]], test: (r, v, now) => overdueOrStuck(r, now) }];
    return [
      ...(st ? [{ key: "stage", column: "Stage", label: "Stage", options: opts(st), get: (r) => r.stage }] : []),
      ...inStage,
      ...ownerMulti,
      { key: "currency", label: "Currency", options: opts(CURRENCIES), get: (r) => r.currency || DEFAULT_CURRENCY },
      ...flagged,
      { key: "close", column: "Close Date", label: "Close Date", type: "date", future: true, get: (r) => r.expected_close_date },
      created,
      modified,
    ];
  }
  if (collection === "accounts") {
    const activity = { key: "activity", column: "Last Activity", label: "Last Activity", type: "date", get: (r) => r.last_activity_at };
    return [{ key: "industry", column: "Industry", label: "Industry", options: opts(distinct(data.accounts.map((a) => a.industry))), get: (r) => r.industry }, ...owner, created, activity];
  }
  // Account Name: type part of the name (a list of every account doesn't work with hundreds of accounts)
  return [{ key: "account", column: "Account Name", label: "Account", type: "text", placeholder: "Type part of the account name", get: (r) => r.account_name }, ...owner, created, modified];
}

// keep only filter values the current view offers (e.g. a "Lost" status left over from All Leads, or a date choice
// such as "Last 7 days" that the Leads page no longer offers): nothing is ever filtered without a chip saying so
function validFilters(defs, values) {
  const out = {};
  for (const f of defs) {
    const v = values[f.key];
    if (v && f.multi) {
      // several people: only those still on offer (someone outside this user's access is never kept)
      const kept = String(v).split(",").filter((id) => f.options.some(([o]) => o === id));
      if (kept.length) out[f.key] = kept.join(",");
      continue;
    }
    if (!v || (f.options && !f.options.some(([o]) => o === v))) continue;
    if (f.type === "date" && !dateFilterOffered(f, values)) continue;
    out[f.key] = v;
    if (f.type === "date") for (const k of ["from", "to"]) if (values[`${f.key}_${k}`]) out[`${f.key}_${k}`] = values[`${f.key}_${k}`];
  }
  return out;
}

const LABEL = { leads: "Leads", opportunities: "Opportunities", accounts: "Accounts", contacts: "Contacts" };
const NEW_TYPE = { leads: "lead", opportunities: "newOpportunity", accounts: "account", contacts: "contact" };
// "28 opportunities", "1 account"
const NOUNS = { opportunities: ["opportunity", "opportunities"], accounts: ["account", "accounts"], contacts: ["contact", "contacts"] };
const countText = (collection, n) => `${n.toLocaleString()} ${(NOUNS[collection] || ["item", "items"])[n === 1 ? 0 : 1]}`;
const NEW_LABEL = { leads: "New Lead", opportunities: "New Opportunity", accounts: "New Account", contacts: "New Contact" };

const CARD_BATCH = 50; // cards drawn per column at first (Show more draws the next ones); counts and totals cover all
const HOVER_OPEN = 350; // ms: a pointer passing over the board doesn't open every card's details
const HOVER_CLOSE = 250;
// a red border: an open opportunity the server rates Stalled (Won and Lost never are)
const isStalled = (r) => OPEN_OPP.includes(r.stage) && r.in_stage?.state === "timed" && r.in_stage.category === "stalled";

function Kanban({ records, setModal, contacts = [], tasks = [], openTask, openEmail }) {
  const [over, setOver] = useState(null);
  const [drawn, setDrawn] = useState({}); // stage -> how many cards are drawn
  const [details, setDetails] = useState(null); // the card whose details are open: { id, by: "hover" | "focus" | "tap" }
  const cards = useRef({});
  const timer = useRef(null);
  // every column over the whole filtered list: its count, stalled count and amounts per currency
  const columns = boardColumns(records, KANBAN_STAGES, OPEN_OPP);
  useEffect(() => setDrawn({}), [records]);
  useEffect(() => () => clearTimeout(timer.current), []);
  const later = (fn, ms) => {
    clearTimeout(timer.current);
    timer.current = setTimeout(fn, ms);
  };
  useEffect(() => {
    // open details close with Esc (the keyboard goes back to the card's details button), a click or tap anywhere
    // else, a scroll of the page or the board (not of the details themselves) or a resize
    if (!details) return;
    const card = () => cards.current[details.id];
    const key = (e) => {
      if (e.key !== "Escape") return;
      if (card()?.contains(document.activeElement)) card().querySelector(".kanban-info")?.focus({ preventScroll: true });
      setDetails(null);
    };
    const away = (e) => !card()?.contains(e.target) && setDetails(null);
    const scroll = (e) => !card()?.querySelector(".card-details")?.contains(e.target) && setDetails(null);
    const resize = () => setDetails(null);
    document.addEventListener("keydown", key);
    document.addEventListener("mousedown", away);
    document.addEventListener("touchstart", away, { passive: true });
    window.addEventListener("scroll", scroll, true);
    window.addEventListener("resize", resize);
    return () => {
      document.removeEventListener("keydown", key);
      document.removeEventListener("mousedown", away);
      document.removeEventListener("touchstart", away);
      window.removeEventListener("scroll", scroll, true);
      window.removeEventListener("resize", resize);
    };
  }, [details]);
  // the details' actions open the app's own forms (nothing happens until they are submitted)
  const actionsFor = (r) => ({
    addTask: openTask ? () => (setDetails(null), openTask(r.id, "opportunities")) : null,
    logCall: (contactName) => (setDetails(null), setModal({ type: "call", collection: "opportunities", record: r, contactName })),
    email: openEmail
      ? (poc) => (
          setDetails(null),
          openEmail({
            type: "opportunity",
            field: "opportunity_id",
            id: r.id,
            name: r.name,
            email: poc.email,
            firstName: poc.contact?.first_name,
            stage: r.stage,
            noEmail: poc.missing || "The primary contact has no email address.",
          })
        )
      : null,
  });
  const drop = (stage, id) => {
    setOver(null);
    const record = records.find((r) => r.id === id);
    if (!record || record.stage === stage || !OPEN_OPP.includes(record.stage)) return;
    if (stage === "Won") setModal({ type: "won", record });
    else if (stage === "Lost") setModal({ type: "lost", collection: "opportunities", record });
    else setModal({ type: "stage", collection: "opportunities", record, stage });
  };
  return (
    <div className="kanban opportunity-board">
      {columns.map(({ stage, open, items, count, stalled, totals }) => {
        const shown = drawn[stage] || CARD_BATCH;
        return (
          <section
            key={stage}
            className={`kanban-col stage-${stage.toLowerCase()} ${over === stage ? "drag-over" : ""}`}
            onDragOver={(e) => {
              e.preventDefault();
              setOver(stage);
            }}
            onDragLeave={() => setOver(null)}
            onDrop={(e) => drop(stage, e.dataTransfer.getData("text/plain"))}
          >
            <header>
              <div>
                <h3 className={`kanban-stage k-${stage.toLowerCase()}`}>{stage}</h3>
                {/* the amounts of every card in the column, per currency (never added across currencies) */}
                <p>
                  {open ? "Open" : "Closed"} • {compactMoneyMix(totals)}
                </p>
                {open && <p className={`kanban-stalled${stalled ? " on" : ""}`}>{stalled.toLocaleString()} stalled</p>}
              </div>
              <span className="kanban-count" aria-label={`${count} opportunities`}>
                {count}
              </span>
            </header>
            <div className="kanban-cards">
              {items.slice(0, shown).map((r) => (
                <article
                  key={r.id}
                  ref={(el) => {
                    if (el) cards.current[r.id] = el;
                    else delete cards.current[r.id];
                  }}
                  className={`kanban-card${isStalled(r) ? " stalled" : ""}`}
                  draggable={OPEN_OPP.includes(r.stage)}
                  title={OPEN_OPP.includes(r.stage) ? "Drag to another column to change its stage" : undefined}
                  onDragStart={(e) => {
                    if (e.target.closest?.(".card-details")) return e.preventDefault(); // selecting text in the details
                    setDetails(null);
                    e.dataTransfer.setData("text/plain", r.id);
                  }}
                  // a mouse resting on the card opens its details; leaving the card and its details closes them
                  onPointerEnter={(e) => e.pointerType === "mouse" && later(() => setDetails((d) => (d && d.by !== "hover" ? d : { id: r.id, by: "hover" })), HOVER_OPEN)}
                  onPointerLeave={(e) => e.pointerType === "mouse" && later(() => setDetails((d) => (d?.id === r.id && d.by === "hover" ? null : d)), HOVER_CLOSE)}
                  onBlur={(e) => !e.currentTarget.contains(e.relatedTarget) && setDetails((d) => (d?.id === r.id && d.by === "focus" ? null : d))}
                >
                  <div className="kanban-card-head">
                    <span className="kanban-initials" aria-hidden="true">{initials(r.name)}</span>
                    <a href={`#/opportunities/${r.id}`}>{r.name}</a>
                    {/* the keyboard (focus) and a tap open the details too */}
                    <button
                      type="button"
                      className="kanban-info"
                      aria-label={`Details: ${r.name}`}
                      aria-expanded={details?.id === r.id}
                      aria-controls={details?.id === r.id ? `card-details-${r.id}` : undefined}
                      onFocus={(e) => e.currentTarget.matches(":focus-visible") && setDetails({ id: r.id, by: "focus" })}
                      onClick={() => setDetails((d) => (d?.id === r.id && d.by !== "hover" ? null : { id: r.id, by: "tap" }))}
                    >
                      <Icon name="info" size={15} />
                    </button>
                  </div>
                  <p className={`kanban-line${r.account_name ? "" : " none"}`} title="Account Name">
                    <Icon name="building" size={13} /> <span>{r.account_name || "No account"}</span>
                  </p>
                  <p className={`kanban-line${r.expected_close_date ? "" : " none"}`}>
                    <Icon name="calendar" size={13} /> <span>{r.expected_close_date ? `Closes ${shortDate(r.expected_close_date)}` : "No close date"}</span>
                  </p>
                  {/* time in the stage, coloured by its rating (Won, Lost and Not recorded neutral) */}
                  <div className="kanban-age">
                    <OpportunityInStage clock={r.in_stage} stage={r.stage} />
                  </div>
                  <div className="kanban-card-foot">
                    <span className="kanban-owner">{r.owner || "No owner"}</span>
                    <b className="kanban-amount">{amount(r.value, r.currency) || "—"}</b>
                  </div>
                  {details?.id === r.id && (
                    <CardDetails id={`card-details-${r.id}`} record={r} contacts={contacts} tasks={tasks} actions={actionsFor(r)} />
                  )}
                </article>
              ))}
              {count > shown && (
                <button type="button" className="link kanban-more" onClick={() => setDrawn((d) => ({ ...d, [stage]: shown + CARD_BATCH }))}>
                  Show {Math.min(CARD_BATCH, count - shown)} more of {count.toLocaleString()}
                </button>
              )}
            </div>
          </section>
        );
      })}
    </div>
  );
}

export default function ListView({ collection, data, user, openNew, setModal, query, notify, reload, openTask, openEmail }) {
  const [files, setFiles] = useState(null); // "upload" | "download" | "history" (Leads and Opportunities; History: Admin and Managers only)
  // Opportunities: the deals ticked in the list, and the Actions dialog open for them ({ type: "owner" | "lost", ids })
  const [picked, setPicked] = useState(() => new Set());
  const [oppBulk, setOppBulk] = useState(null);
  const ticks = collection === "opportunities";
  const opps = collection === "opportunities";
  const dataList = collection === "leads" || collection === "opportunities";
  // Opportunities and Leads: this user's own saved views of this list (beside the standard ones), the one chosen and
  // its dialogs. (The In stage limits are fixed: listHelpers.js LEAD_STAGE_DAYS / OPPORTUNITY_STAGE_DAYS.)
  const savable = opps || collection === "leads";
  const [savedViews, setSavedViews] = useState([]);
  const [viewsLoaded, setViewsLoaded] = useState(false);
  const [savedId, setSavedId] = useState(null);
  const [viewDialog, setViewDialog] = useState(null); // "save" | "rename" | "delete"
  useEffect(() => {
    if (!savable) return;
    api
      .savedViews(collection)
      .then(setSavedViews)
      .catch(() => setSavedViews([]))
      .finally(() => setViewsLoaded(true));
  }, [collection]); // eslint-disable-line react-hooks/exhaustive-deps
  const savedView = savedViews.find((v) => v.id === savedId) || null;
  // Leads: the table keeps its own search and sort (LeadsTable.jsx); it tells them here (leadState), and a saved view
  // or Clear All sets them there (leadPreset)
  const [leadState, setLeadState] = useState({ search: "", sort: { col: "created", dir: "desc" } });
  const [leadPreset, setLeadPreset] = useState(null);
  const [leadSearch, setLeadSearch] = useState(""); // Leads: the search box in the header (LeadsTable runs it)
  const [uploads, setUploads] = useState(0); // reloads the Leads list after an upload
  const params = new URLSearchParams(query);
  const stageFilter = params.get("stage");
  const allViews = views(collection, user);
  const listParam = params.get("list");
  // opened from a Home card: only records created in Home's period (from <= created_at < to), and from an activity pill
  // only the records with that activity (Leads, Accounts, Contacts)
  const activity = ["upcoming", "past", "none"].includes(params.get("activity")) ? params.get("activity") : null;
  const validTime = (v) => (v && !Number.isNaN(new Date(v).getTime()) ? v : null);
  const createdFrom = validTime(params.get("from"));
  const createdTo = validTime(params.get("to"));
  const [viewName, setViewName] = useState(
    stageFilter
      ? `${stageFilter} ${LABEL[collection]}`
      : allViews.some(([name]) => name === listParam)
        ? listParam
        : collection === "leads"
          ? "All Open Leads"
          : allViews[0][0],
  );
  const [pickerOpen, setPickerOpen] = useState(false);
  const pickerRef = useRef(null);
  const pickerButton = useRef(null);
  const pickerList = useRef(null);
  const closePicker = () => {
    setPickerOpen(false);
    pickerButton.current?.focus();
  };
  useEffect(() => {
    // the list-view menu opens on the current view; arrow keys move, Esc closes (back to the button), and a click
    // anywhere else closes it
    if (!pickerOpen) return;
    const options = () => [...(pickerList.current?.querySelectorAll('[role="option"]') || [])];
    (options().find((o) => o.getAttribute("aria-selected") === "true") || options()[0])?.focus();
    const away = (e) => pickerRef.current && !pickerRef.current.contains(e.target) && setPickerOpen(false);
    const key = (e) => {
      if (e.key === "Escape") return closePicker();
      if (e.key === "Tab") return setPickerOpen(false);
      if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(e.key)) return;
      e.preventDefault();
      const list = options();
      const at = list.indexOf(document.activeElement);
      const next = e.key === "Home" ? 0 : e.key === "End" ? list.length - 1 : (at + (e.key === "ArrowDown" ? 1 : -1) + list.length) % list.length;
      list[next]?.focus();
    };
    document.addEventListener("mousedown", away);
    document.addEventListener("keydown", key);
    return () => {
      document.removeEventListener("mousedown", away);
      document.removeEventListener("keydown", key);
    };
  }, [pickerOpen]);
  const [mode, setMode] = useState(params.get("view") === "kanban" ? "kanban" : "table");
  const opportunityScroll = useRef(null);
  const opportunityTable = useRef(null);
  const [opportunityEdge, setOpportunityEdge] = useState(null);
  const [opportunityScrolled, setOpportunityScrolled] = useState(false);
  useLayoutEffect(() => {
    const box = opportunityScroll.current;
    const table = opportunityTable.current;
    if (!opps || mode === "kanban" || !box || !table || typeof ResizeObserver === "undefined") return;
    const measure = () => {
      const cells = table.tHead?.rows[0]?.cells;
      if (!cells || cells.length < 3) return;
      const numberLeft = cells[0].getBoundingClientRect().width;
      const nameLeft = numberLeft + cells[1].getBoundingClientRect().width;
      const left = nameLeft + cells[2].getBoundingClientRect().width;
      const height = Math.min(box.clientHeight, table.getBoundingClientRect().height);
      setOpportunityEdge((old) => old && old.left === left && old.height === height && old.numberLeft === numberLeft && old.nameLeft === nameLeft
        ? old : { left, height, numberLeft, nameLeft });
      setOpportunityScrolled(box.scrollLeft > 0);
    };
    const observer = new ResizeObserver(measure);
    observer.observe(box);
    observer.observe(table);
    Array.from(table.tHead?.rows[0]?.cells || []).slice(0, 3).forEach((cell) => observer.observe(cell));
    measure();
    return () => observer.disconnect();
  }, [opps, mode]);
  // the workspace is loaded again only after a saved change (e.g. a stage popup): the Leads list then reloads too
  const [saved, setSaved] = useState(0);
  const firstData = useRef(data);
  useEffect(() => {
    if (data !== firstData.current) setSaved((n) => n + 1);
  }, [data]);
  const [search, setSearch] = useState("");
  const [leadSummary, setLeadSummary] = useState(null); // Leads: { loaded, total, sort } from LeadsTable, under the title
  const cols = columns(collection, data);
  const [sort, setSort] = useState({ col: 0, dir: 1 });

  const fixedStage = stageFilter && viewName === `${stageFilter} ${LABEL[collection]}` ? stageFilter : null;
  const defs = filterDefs(collection, data, user, viewName, fixedStage);
  const [filterValues, setFilterValues] = useFilters(collection, user?.id);
  // Manage Access > People > Open Leads opens #/leads?list=All Open Leads&owner=<user id>: that person's open leads
  const ownerParam = collection === "leads" ? params.get("owner") : null;
  useEffect(() => {
    if (ownerParam && /^\d+$/.test(ownerParam)) setFilterValues({ owner: ownerParam });
  }, [ownerParam]); // eslint-disable-line react-hooks/exhaustive-deps
  const active = validFilters(defs, filterValues);

  const filter = stageFilter && viewName === `${stageFilter} ${LABEL[collection]}`
    ? (r) => r.stage === stageFilter
    : allViews.find(([name]) => name === viewName)?.[1] || (() => true);

  // the records this list view holds (the server already sent only what this user may see), searched; then the
  // filters, all before paging
  const base = useMemo(() => {
    const term = search.trim().toLowerCase();
    const [after, before] = [createdFrom && new Date(createdFrom).getTime(), createdTo && new Date(createdTo).getTime()];
    const fromHome = (r) => {
      const at = new Date(r.created_at).getTime();
      return (!activity || r.activity === activity) && (!after || at >= after) && (!before || at < before);
    };
    return (collection === "leads" ? data.leads : data[collection].filter(filter).filter(fromHome)).filter((r) => !term || cols.some(([, get]) => String(get(r)).toLowerCase().includes(term)));
  }, [data, collection, search, viewName]); // eslint-disable-line react-hooks/exhaustive-deps
  const rows = useMemo(() => {
    const list = collection === "leads" ? base : applyFilters(base, defs, active);
    const get = cols[sort.col][1];
    const kind = cols[sort.col][3];
    return [...list].sort((a, b) => {
      const x = get(a), y = get(b);
      if (kind === "duration") return x === y ? 0 : x === null ? 1 : y === null ? -1 : (x - y) * sort.dir; // untimed last
      return (typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y))) * sort.dir;
    });
  }, [base, sort, JSON.stringify(active)]); // eslint-disable-line react-hooks/exhaustive-deps
  const { pageRows, start, pager } = usePaged(rows, `${collection}|${viewName}|${search}|${JSON.stringify(active)}`);
  // a different view, search or filter starts again from page 1 (above) with nothing ticked
  const filterKey = `${viewName}|${savedId}|${search}|${JSON.stringify(active)}`;
  useEffect(() => setPicked(new Set()), [filterKey]);
  // Overdue / Stuck's number: with every other choice as it is (each opportunity once)
  const flagCount = useMemo(() => (opps ? toggleCount(base, defs, active, "overdue_stuck") : 0), [base, JSON.stringify(active)]); // eslint-disable-line react-hooks/exhaustive-deps
  // Clear All: the filters and the search. The list view (its scope) stays, and the server's access rules always apply.
  const canClearAll = Object.keys(active).length > 0 || !!search.trim();
  const clearAll = () => {
    setFilterValues({});
    setSearch("");
  };
  // the list as it is now: its search and sort (Leads: the table's), in the form a saved view keeps them
  const leads = collection === "leads";
  const currentSearch = leads ? leadState.search : search.trim();
  const currentSort = leads ? { column: leadState.sort.col, dir: leadState.sort.dir } : { column: cols[sort.col][0], dir: sort.dir };
  const currentFilters = fixedStage ? { ...active, stage: fixedStage } : active;
  // a saved view: its standard view, filters, search and sort (owners no longer allowed were left out by the server).
  // keep: after a reload, the filters, search and sort as they were left (unsaved changes stay unsaved, not lost)
  const applySaved = (v, keep = null) => {
    setSavedId(v.id);
    setViewName(v.base_view);
    if (!keep) setFilterValues(v.filters);
    const state = keep || { search: v.search || "", sort: v.sort };
    if (leads) {
      setLeadPreset({ search: state.search, sort: { col: state.sort.column, dir: state.sort.dir }, nonce: Date.now() });
    } else {
      setSearch(state.search);
      const col = cols.findIndex(([label]) => label === state.sort?.column);
      setSort({ col: col >= 0 ? col : 0, dir: state.sort?.dir === -1 ? -1 : 1 });
    }
    if (v.adjusted) notify?.(`Some of "${v.name}"'s choices don't apply to your access now, so they were left out.`);
  };
  const ordered = (o) => JSON.stringify(Object.entries(o).sort(([a], [b]) => a.localeCompare(b)));
  // unsaved changes: the filters, search or sort differ from what the chosen view saved (nothing is saved by itself)
  const savedChanged =
    !!savedView &&
    (ordered(currentFilters) !== ordered(savedView.filters) || currentSearch !== (savedView.search || "") ||
      currentSort.column !== savedView.sort.column || currentSort.dir !== savedView.sort.dir);
  // the chosen saved view and its unsaved search and sort are remembered in this browser, so a reload comes back to them
  // (the filters are remembered already: useFilters)
  const memoryKey = `salestrack.savedView.${user?.id}.${collection}`;
  const restored = useRef(false);
  useEffect(() => {
    if (!savable || !viewsLoaded || restored.current) return;
    restored.current = true;
    let memo = null;
    try {
      memo = JSON.parse(localStorage.getItem(memoryKey));
    } catch {
      memo = null;
    }
    const v = memo && savedViews.find((x) => x.id === memo.id);
    if (v && !listParam && !stageFilter) applySaved(v, { search: memo.search || "", sort: memo.sort || v.sort });
  }, [viewsLoaded]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (!savable || !restored.current) return;
    try {
      if (savedId) localStorage.setItem(memoryKey, JSON.stringify({ id: savedId, search: currentSearch, sort: currentSort }));
      else localStorage.removeItem(memoryKey);
    } catch {
      /* private window: not remembered */
    }
  }, [savedId, currentSearch, currentSort.column, currentSort.dir]); // eslint-disable-line react-hooks/exhaustive-deps
  const noun = leads ? "lead" : "opportunity";
  const submitView = async (name) => {
    if (viewDialog === "save") {
      const created = await api.createSavedView({
        collection,
        name,
        base_view: allViews.some(([n]) => n === viewName) && viewName !== DELETED_LEADS ? viewName : leads ? "All Open Leads" : allViews[0][0],
        filters: currentFilters,
        search: currentSearch,
        sort: currentSort,
      });
      setSavedViews((list) => [...list, created].sort((a, b) => a.name.localeCompare(b.name)));
      applySaved(created); // chosen at once: Manage View replaces Save as View
      notify?.(`View "${created.name}" saved. Only you see it.`);
    } else if (viewDialog === "rename") {
      const renamed = await api.renameSavedView(savedView.id, name, collection);
      setSavedViews((list) => list.map((v) => (v.id === renamed.id ? renamed : v)).sort((a, b) => a.name.localeCompare(b.name)));
      notify?.(`View renamed to "${renamed.name}".`);
    } else {
      await api.deleteSavedView(savedView.id, collection);
      setSavedViews((list) => list.filter((v) => v.id !== savedView.id));
      setSavedId(null); // back to the standard view it was made from
      notify?.(`View "${savedView.name}" deleted. No ${noun} changed.`);
    }
    setViewDialog(null);
  };
  // Update View: the chosen view takes the list's current filters, search and sort (only when something changed)
  const updateView = async () => {
    try {
      const updated = await api.updateSavedView(savedView.id, { collection, filters: currentFilters, search: currentSearch, sort: currentSort });
      setSavedViews((list) => list.map((v) => (v.id === updated.id ? updated : v)));
      notify?.(`View "${updated.name}" updated.`);
    } catch (err) {
      notify?.(err.message);
    }
  };
  const viewControls = {
    savedView,
    changed: savedChanged,
    onSave: () => setViewDialog("save"),
    onUpdate: updateView,
    onRename: () => setViewDialog("rename"),
    onDelete: () => setViewDialog("delete"),
  };

  // "More actions" (top right): the page's other actions in one menu, so the header stays one tidy row
  const go = (hash) => () => (window.location.hash = hash);
  const convertLeads = collection === "opportunities" && canCreateSales(user); // opportunities come from converting leads
  const moreActions = [
    dataList && can(user, "import_leads") && { label: "Upload", onClick: () => setFiles("upload") },
    dataList && can(user, "export_data") && { label: "Download", onClick: () => setFiles("download") },
    leads && { label: "Transfer Requests", title: "Ask for someone else's lead, or approve requests for yours", onClick: go("/transfer-requests") },
    dataList && (user.role === "Admin" || user.role === "Manager") && {
      label: "History",
      title: "Who uploaded or downloaded, when and why",
      onClick: () => setFiles("history"),
    },
    convertLeads && canCreateOpportunity(user) && {
      label: "Convert a Lead",
      title: "Opportunities are created by converting a lead",
      onClick: go("/leads"),
    },
    collection === "accounts" && canCreateOpportunity(user) && { label: "New Opportunity", onClick: () => openNew("newOpportunity") },
  ];
  // the page's main action: the same filled button with a + on every list page
  const primary =
    opps && !canCreateOpportunity(user) ? (
      convertLeads ? (
        <a className="sf-button brand" href="#/leads" title="Opportunities are created by converting a lead">
          Convert a Lead
        </a>
      ) : null
    ) : (
      <button
        className="sf-button brand"
        onClick={() => openNew(NEW_TYPE[collection])}
        title={opps ? "Add an opportunity directly (no lead)" : undefined}
      >
        <Icon name="plus" size={14} />
        {NEW_LABEL[collection]}
      </button>
    );

  const menuViews = allViews.filter(([name]) => !(MENU_HIDDEN[collection] || []).includes(name) || name === viewName);
  const pickerViews = stageFilter ? [[`${stageFilter} ${LABEL[collection]}`], ...menuViews] : menuViews;

  return (
    <div className="page">
      <section className="list-header card leads-header">
        <div className="list-title">
          <ObjectIcon type={collection} size={36} />
          <div>
            {/* the object above the list view's name, and the count and sort order under it */}
            <p className="list-eyebrow">{LABEL[collection]}</p>
            <div className="view-picker" ref={pickerRef}>
              <h1>
                <button
                  ref={pickerButton}
                  type="button"
                  className="view-button"
                  onClick={() => setPickerOpen((o) => !o)}
                  aria-haspopup="listbox"
                  aria-expanded={pickerOpen}
                  title="Choose a list view"
                >
                  {savedView ? savedView.name : viewName}
                  <Icon name="down" size={14} />
                </button>
              </h1>
              {pickerOpen && (
                <ul className="menu-pop" role="listbox" aria-label="List views" ref={pickerList}>
                  <li className="menu-label" role="presentation" aria-hidden="true">
                    LIST VIEWS
                  </li>
                  {pickerViews.map(([name]) => (
                    <li key={name} role="none">
                      <button
                        type="button"
                        role="option"
                        aria-selected={!savedView && name === viewName}
                        onClick={() => {
                          setSavedId(null);
                          setViewName(name);
                          closePicker();
                        }}
                      >
                        {!savedView && name === viewName && <Icon name="check" size={13} />} {name}
                      </button>
                    </li>
                  ))}
                  {savable && savedViews.length > 0 && (
                    <>
                      <li className="menu-label" role="presentation" aria-hidden="true">
                        MY VIEWS
                      </li>
                      {savedViews.map((v) => (
                        <li key={`saved-${v.id}`} role="none">
                          <button
                            type="button"
                            role="option"
                            aria-selected={savedId === v.id}
                            onClick={() => {
                              applySaved(v);
                              closePicker();
                            }}
                          >
                            {savedId === v.id && <Icon name="check" size={13} />} {v.name}
                          </button>
                        </li>
                      ))}
                    </>
                  )}
                </ul>
              )}
            </div>
            {/* the count and the sort order under the list view's name (every list page the same) */}
            <p className="list-count" aria-live="polite">
              {leads ? (
                leadSummary?.loaded ? (
                  <>
                    <b>
                      {leadSummary.total.toLocaleString()} lead{leadSummary.total === 1 ? "" : "s"}
                    </b>
                    {leadSummary.sort && <span>{leadSummary.sort}</span>}
                  </>
                ) : leadSummary?.failed ? (
                  "The count isn't available"
                ) : (
                  "Loading leads…"
                )
              ) : (
                <>
                  <b>{countText(collection, rows.length)}</b>
                  <span>Sorted by {cols[sort.col][0]}</span>
                  {!opps && filterSummary(defs, active) && (
                    <span>
                      <b className="filter-note">{filterSummary(defs, active)}</b>{" "}
                      <button className="link filter-clear" onClick={() => setFilterValues({})}>
                        Clear filters
                      </button>
                    </span>
                  )}
                </>
              )}
            </p>
          </div>
          {/* right: List / Kanban, Actions (ticked opportunities), More actions, then the page's main action */}
          <div className="list-buttons">
            {(leads || opps) && viewName !== DELETED_LEADS && (
              <div className="toggle-group view-toggle" role="group" aria-label="Display as">
                <button type="button" className={mode === "kanban" ? "" : "on"} onClick={() => setMode("table")} aria-pressed={mode !== "kanban"}>
                  <Icon name="list" size={15} />
                  <span>List</span>
                </button>
                <button type="button" className={mode === "kanban" ? "on" : ""} onClick={() => setMode("kanban")} aria-pressed={mode === "kanban"}>
                  <Icon name="kanban" size={15} />
                  <span>Kanban</span>
                </button>
              </div>
            )}
            {ticks && mode !== "kanban" && picked.size > 0 && (
              <ActionMenu
                label="Actions"
                badge={picked.size.toLocaleString()}
                items={[
                  (user.role === "Admin" || can(user, "reassign_owner") || can(user, "transfer_leads")) && {
                    label: "Change Owner",
                    disabled: picked.size > 500,
                    onClick: () => setOppBulk({ type: "owner", ids: [...picked] }),
                  },
                  {
                    label: "Mark as Lost",
                    danger: true,
                    disabled: picked.size > 500,
                    onClick: () => setOppBulk({ type: "lost", ids: [...picked] }),
                  },
                  "-",
                  { label: "Clear Selection", onClick: () => setPicked(new Set()) },
                ]}
              />
            )}
            <ActionMenu label="More actions" items={moreActions} />
            {primary}
          </div>
        </div>
        {/* second row: the search, then the filters, Clear All and Save as View */}
        <div className="list-controls">
          {leads ? (
            viewName !== DELETED_LEADS && (
              <label className="list-search leads-search">
                <Icon name="search" size={14} />
                <input
                  value={leadSearch}
                  onChange={(e) => setLeadSearch(e.target.value)}
                  onKeyDown={(e) => e.key === "Escape" && leadSearch && (e.stopPropagation(), setLeadSearch(""))}
                  placeholder="Search name, company, email, phone…"
                  aria-label="Search this list"
                />
                {leadSearch && (
                  <button type="button" className="search-clear" onClick={() => setLeadSearch("")} aria-label="Clear search" title="Clear search">
                    <Icon name="close" size={14} />
                  </button>
                )}
              </label>
            )
          ) : (
            <label className="list-search">
              <Icon name="search" size={14} />
              <input placeholder="Search this list..." value={search} onChange={(e) => setSearch(e.target.value)} aria-label="Search this list" />
            </label>
          )}
          {opps && (
            <OpportunityFilterRow
              defs={defs}
              values={active}
              onChange={setFilterValues}
              overdueStuck={flagCount}
              canClear={canClearAll}
              onClearAll={clearAll}
              views={viewControls}
            />
          )}
          {leads && viewName !== DELETED_LEADS && (
            <LeadFilterRow
              defs={defs}
              values={active}
              onChange={setFilterValues}
              stalled={leadSummary?.stalled}
              canClear={Object.keys(active).length > 0 || !!leadSearch}
              onClearAll={() => {
                // the filters and the search; the list view (its scope) stays
                setFilterValues({});
                setLeadSearch("");
              }}
              views={viewControls}
            />
          )}
        </div>
      </section>

      {collection === "leads" && viewName === DELETED_LEADS ? (
        <DeletedLeads notify={notify} reload={reload} onSummary={setLeadSummary} />
      ) : collection === "leads" ? (
        <LeadsTable
          view={LEAD_VIEWS[viewName] || "all"}
          activity={activity}
          createdFrom={createdFrom}
          createdTo={createdTo}
          viewName={viewName}
          stage={fixedStage}
          filters={active}
          defs={defs}
          onFilter={setFilterValues}
          onSummary={setLeadSummary}
          refresh={uploads + saved}
          mode={mode}
          search={leadSearch}
          onSearch={setLeadSearch}
          user={user}
          setModal={setModal}
          users={data.users || []}
          notify={notify}
          reload={reload}
          preset={leadPreset}
          onState={setLeadState}
          tasks={data.tasks || []}
          openTask={openTask}
          openEmail={openEmail}
        />
      ) : mode === "kanban" && collection === "opportunities" ? (
        <Kanban
          records={rows}
          setModal={setModal}
          contacts={data.contacts || []}
          tasks={data.tasks || []}
          openTask={openTask}
          openEmail={openEmail}
        />
      ) : (
        <section className="card table-card">
          <div ref={opps ? opportunityScroll : undefined}
            className={`table-scroll${opps ? ` opportunities-scroll${opportunityScrolled ? " scrolled" : ""}` : ""}`}
            style={opps && opportunityEdge ? { "--opportunity-number-left": `${opportunityEdge.numberLeft}px`, "--opportunity-name-left": `${opportunityEdge.nameLeft}px` } : undefined}
            onScroll={opps ? (e) => setOpportunityScrolled(e.currentTarget.scrollLeft > 0) : undefined}>
            {opps && <div className="name-col-shadow" aria-hidden="true">
              {opportunityEdge && <span style={{ left: opportunityEdge.left, height: opportunityEdge.height }} />}
            </div>}
            <table ref={opps ? opportunityTable : undefined} className={`sf-table${opps ? " opportunities-table" : ""}`}>
              <thead>
                <tr>
                  {ticks && (
                    <th className="select-col">
                      <input
                        type="checkbox"
                        className="row-check"
                        aria-label="Select all opportunities on this page"
                        checked={pageRows.length > 0 && pageRows.every((r) => picked.has(r.id))}
                        onChange={(e) =>
                          setPicked((old) => {
                            const next = new Set(old);
                            pageRows.forEach((r) => (e.target.checked ? next.add(r.id) : next.delete(r.id)));
                            return next;
                          })
                        }
                      />
                    </th>
                  )}
                  <th className="rownum" aria-label="Row number" />
                  {cols.map(([label, , , kind], i) => (
                    <Th
                      key={label}
                      label={label}
                      className={kind || ""}
                      sorted={sort.col === i}
                      flip={sort.dir > 0}
                      onSort={() => setSort((s) => ({ col: i, dir: s.col === i ? -s.dir : 1 }))}
                      filter={defs.find((f) => f.column === label)}
                      values={active}
                      onChange={setFilterValues}
                    />
                  ))}
                </tr>
              </thead>
              <tbody>
                {pageRows.map((r, i) => (
                  <tr key={r.id} className={ticks && picked.has(r.id) ? "row-selected" : undefined}>
                    {ticks && (
                      <td className="select-col">
                        <input
                          type="checkbox"
                          className="row-check"
                          aria-label={`Select ${r.name}`}
                          checked={picked.has(r.id)}
                          onChange={(e) =>
                            setPicked((old) => {
                              const next = new Set(old);
                              e.target.checked ? next.add(r.id) : next.delete(r.id);
                              return next;
                            })
                          }
                        />
                      </td>
                    )}
                    <td className="rownum">{start + i + 1}</td>
                    {cols.map(([label, get, render, kind]) => {
                      const text = get(r);
                      return (
                        <td key={label} className={kind || ""} title={typeof text === "string" && text.length > 24 ? text : undefined}>
                          {render ? render(r) : text}
                        </td>
                      );
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
            {!rows.length && <p className="table-empty">No items to display.</p>}
          </div>
          <Pagination
            {...pager}
            noun={collection === "accounts" ? "account" : collection === "contacts" ? "contact" : collection === "opportunities" ? "opportunity" : undefined}
            nouns={collection === "opportunities" ? "opportunities" : undefined}
            label={`${LABEL[collection]} pages`}
          />
        </section>
      )}
      {files === "upload" && (
        <UploadLeads
          object={collection}
          user={user}
          data={data}
          notify={notify}
          onClose={() => setFiles(null)}
          onDone={() => {
            setFiles(null);
            if (collection === "leads") {
              setViewName("My Open Leads");
              setUploads((n) => n + 1);
            }
            reload?.().catch(() => {});
          }}
        />
      )}
      {oppBulk && (
        <OpportunityBulkDialog
          action={oppBulk}
          users={data.users || []}
          me={user}
          onClose={() => setOppBulk(null)}
          onDone={(res) => {
            setOppBulk(null);
            setPicked(new Set());
            notify(
              bulkResultMessage(
                res,
                oppBulk.type === "owner"
                  ? `${res.transferred} opportunit${res.transferred === 1 ? "y" : "ies"} moved to ${res.to}.`
                  : `${res.closed} opportunit${res.closed === 1 ? "y" : "ies"} marked as Lost.`,
              ),
            );
            reload?.().catch(() => {});
          }}
        />
      )}
      {viewDialog && <SavedViewDialog mode={viewDialog} view={savedView} onClose={() => setViewDialog(null)} onSubmit={submitView} />}
      {files === "download" && <DownloadLeads object={collection} notify={notify} onClose={() => setFiles(null)} />}
      {files === "history" && <TransferHistory object={collection} onClose={() => setFiles(null)} />}
    </div>
  );
}
