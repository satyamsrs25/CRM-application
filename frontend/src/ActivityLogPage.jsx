// Activity Log (#/activity-log, below Manage Access in the navigation): what was done in SalesTrack, by whom and when.
// The Admin sees everyone's activity (System lines included); a Manager sees their own and their team's (the API sets
// the scope, GET /api/activity). Filters, counts and pages are worked out by the API over every permitted line.
// The list refreshes when the page is opened, with Refresh, and when you come back to the browser tab (at most once a
// minute); reading it never counts as activity for the inactivity timer and changes nothing.
import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import { activityParams, activityZone, detailLines, formatActivityTime, hasFilters, NO_FILTERS } from "./activityLog.js";
import { Icon, Pagination } from "./ui";

const RETURN_REFRESH_MS = 60000;

// Done by: one choice per person; two people with the same name are told apart by their email
const people = (list = []) => {
  const counts = {};
  list.forEach((p) => (counts[p.name] = (counts[p.name] || 0) + 1));
  return list.map((p) => [String(p.id), counts[p.name] > 1 && p.email ? `${p.name} (${p.email})` : p.name]);
};

// "Anyone ▾" and "Any action ▾": a dropdown whose list opens right under its own button, left edges lined up, so it
// never covers the filter beside it (the browser's own select list did). Esc or a click outside closes it.
function FilterSelect({ label, value, options, onChange }) {
  const [open, setOpen] = useState(false);
  const ref = useRef(null);
  const list = useRef(null);
  const current = options.find(([v]) => v === value) || options[0];
  useEffect(() => {
    if (!open) return undefined;
    list.current?.querySelector('[aria-selected="true"]')?.focus();
    const away = (e) => ref.current && !ref.current.contains(e.target) && setOpen(false);
    const key = (e) => {
      if (e.key === "Escape") {
        setOpen(false);
        ref.current?.querySelector("button")?.focus();
        return;
      }
      if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
      e.preventDefault();
      const buttons = [...(list.current?.querySelectorAll("button") || [])];
      const at = buttons.indexOf(document.activeElement);
      buttons[(at + (e.key === "ArrowDown" ? 1 : -1) + buttons.length) % buttons.length]?.focus();
    };
    document.addEventListener("mousedown", away);
    document.addEventListener("keydown", key);
    return () => {
      document.removeEventListener("mousedown", away);
      document.removeEventListener("keydown", key);
    };
  }, [open]);
  return (
    <div className="log-filter" ref={ref}>
      <button
        type="button"
        className={`log-filter-button${value ? " on" : ""}`}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-label={`${label}: ${current[1]}`}
        onClick={() => setOpen((o) => !o)}
      >
        <span>{current[1]}</span>
        <Icon name="down" size={14} />
      </button>
      {open && (
        <ul className="menu-pop log-filter-pop" role="listbox" aria-label={label} ref={list}>
          {options.map(([v, text]) => (
            <li key={v || "any"} role="none">
              <button
                type="button"
                role="option"
                aria-selected={v === value}
                onClick={() => {
                  onChange(v);
                  setOpen(false);
                }}
              >
                <span className="log-filter-check">{v === value && <Icon name="check" size={13} />}</span>
                {text}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export default function ActivityLogPage({ user }) {
  const [zone, setZone] = useState(activityZone);
  const [filters, setFilters] = useState(NO_FILTERS);
  const [search, setSearch] = useState(""); // the search box, applied a moment after typing stops
  const [page, setPage] = useState(1);
  const [size, setSize] = useState(25);
  const [result, setResult] = useState(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [version, setVersion] = useState(0); // Refresh, and coming back to the tab
  const lastLoad = useRef(0);
  const set = (key) => (value) => setFilters((f) => ({ ...f, [key]: value, ...(key === "category" ? { action: "" } : {}) }));

  useEffect(() => {
    const t = setTimeout(() => setSearch(filters.query.trim()), 300);
    return () => clearTimeout(t);
  }, [filters.query]);
  // a new filter shows its first page
  useEffect(() => setPage(1), [filters.category, filters.person, filters.action, filters.from, filters.to, search, size, zone.name]);
  useEffect(() => {
    let stale = false;
    setLoading(true);
    api
      .activity(activityParams(filters, search, page, size, zone))
      .then((r) => {
        if (stale) return;
        setResult(r);
        setError("");
        lastLoad.current = Date.now();
        if (r.page !== page) setPage(r.page); // the list got shorter: the API answered its last page
      })
      .catch((err) => !stale && setError(err.message || "The Activity Log could not be loaded."))
      .finally(() => !stale && setLoading(false));
    return () => {
      stale = true;
    };
  }, [filters.category, filters.person, filters.action, filters.from, filters.to, search, page, size, version, zone.name]); // eslint-disable-line react-hooks/exhaustive-deps
  // back to this browser tab after a while: show what happened meanwhile (bounded; no timer runs in the background)
  useEffect(() => {
    const back = () => {
      if (document.visibilityState === "visible") {
        const next = activityZone();
        setZone((current) => current.name === next.name ? current : next);
      }
      if (document.visibilityState === "visible" && Date.now() - lastLoad.current > RETURN_REFRESH_MS) setVersion((v) => v + 1);
    };
    document.addEventListener("visibilitychange", back);
    return () => document.removeEventListener("visibilitychange", back);
  }, []);
  const refresh = useCallback(() => setVersion((v) => v + 1), []);

  const team = result?.scope === "team" || (!result && user.role === "Manager");
  const counts = result?.counts || {};
  const tabs = [{ key: "", label: "All", n: result?.all }, ...(result?.categories || []).map((c) => ({ ...c, n: counts[c.key] }))];
  const label = (key) => (result?.categories || []).find((c) => c.key === key)?.label || "Other";
  const rows = result?.rows || [];
  return (
    <div className="page">
      <section className="card access-card activity-page" aria-busy={loading}>
        <header className="access-header activity-header">
          <div>
            <h1>Activity Log</h1>
            <p>
              {team
                ? "Your own activity and your team's (the Salespeople who report to you), and when your team's campaigns finish (System). The Admin's actions and other automatic changes are not shown here."
                : "Everything done in SalesTrack: who did what, to which record, and when. System marks automatic changes."}
            </p>
          </div>
          <button className="sf-button" onClick={refresh} disabled={loading}>
            <Icon name="refresh" size={14} /> Refresh
          </button>
        </header>
        <div className="log-tabs" role="tablist" aria-label="Activity type">
          {tabs.map((t) => (
            <button
              key={t.key || "all"}
              role="tab"
              aria-selected={filters.category === t.key}
              className={`log-tab ${filters.category === t.key ? "on" : ""}`}
              onClick={() => set("category")(t.key)}
            >
              {t.label}
              <b>{t.n ?? "–"}</b>
            </button>
          ))}
        </div>
        <div className="people-toolbar activity-filters">
          <label className="search-field">
            <Icon name="search" size={15} />
            <input
              value={filters.query}
              onChange={(e) => set("query")(e.target.value)}
              placeholder="Search by user, action, record or details"
              aria-label="Search activity"
            />
          </label>
          <FilterSelect
            label="Done by"
            value={filters.person}
            onChange={set("person")}
            options={[["", "Anyone"], ...people(result?.people)]}
          />
          <FilterSelect
            label="Action"
            value={filters.action}
            onChange={set("action")}
            options={[["", "Any action"], ...(result?.actions || []).map((a) => [a, a])]}
          />
          <label className="date-range">
            From
            <input type="date" value={filters.from} max={filters.to || undefined} onChange={(e) => set("from")(e.target.value)} aria-label={`From date (${zone.label})`} />
          </label>
          <label className="date-range">
            To
            <input type="date" value={filters.to} min={filters.from || undefined} onChange={(e) => set("to")(e.target.value)} aria-label={`To date (${zone.label})`} />
          </label>
          <button className="sf-button small" onClick={() => setFilters(NO_FILTERS)} disabled={!hasFilters(filters)}>
            Clear filters
          </button>
        </div>
        <p className="field-hint activity-zone">
          Dates and times use your device’s time zone: {zone.name}. Date filters use the same local days.
        </p>
        {error && (
          <div className="alert" role="alert">
            <Icon name="warn" size={16} />
            <span>{error}</span>
            <button className="sf-button small" onClick={refresh}>
              Try again
            </button>
          </div>
        )}
        <div className="table-scroll">
          <table className="sf-table users-table activity-table">
            <thead>
              <tr>
                <th>Date &amp; time ({zone.label})</th>
                <th>Done by</th>
                <th>Type</th>
                <th>Action</th>
                <th>Record</th>
                <th>Details</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.id}>
                  <td className="nowrap">
                    <time dateTime={r.at || undefined}>{formatActivityTime(r.at, zone)}</time>
                  </td>
                  <td className={r.by_id ? "" : "muted"}>{r.by}</td>
                  <td>
                    <span className={`activity-kind ${r.category}`}>{label(r.category)}</span>
                  </td>
                  <td className="nowrap">
                    <b>{r.action}</b>
                  </td>
                  <td>{r.link ? <a href={`#${r.link}`}>{r.target}</a> : r.target}</td>
                  <td className="muted activity-details">
                    {detailLines(r.details).length ? (
                      <ul className="detail-lines">
                        {detailLines(r.details).map((line, i) => (
                          <li key={i}>{line}</li>
                        ))}
                      </ul>
                    ) : (
                      "—"
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {!result && loading && <p className="table-empty">Loading…</p>}
          {result && !rows.length && !error && (
            <p className="table-empty">{result.all || hasFilters(filters) ? "No activity matches these filters." : "No activity yet."}</p>
          )}
          {!result && error && <p className="table-empty">The Activity Log could not be loaded.</p>}
        </div>
        {result && (
          <Pagination
            page={result.page}
            pages={result.pages}
            size={size}
            total={result.total}
            start={(result.page - 1) * size}
            setPage={setPage}
            setSize={setSize}
            noun="event"
            busy={loading}
          />
        )}
      </section>
    </div>
  );
}
