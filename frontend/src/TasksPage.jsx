import React, { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { shortDate, shortDateTime } from "./format";
import { Icon, ObjectIcon, Pagination, usePaged } from "./ui";
import { applyFilters, filterSummary, opts, ownerOptions, TASK_DUE_RANGES, Th, useFilters } from "./Filters";
import { can } from "./permissions";
import { PRIORITIES } from "./domain";
import { isMyOpenTask, OVERDUE_SHORTCUT_FILTERS, taskViews } from "./listHelpers";

const todayKey = () => {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
};

// A select-all checkbox that also shows the "some selected" dash
function Check({ checked, some = false, onChange, label }) {
  const ref = useRef(null);
  useEffect(() => {
    if (ref.current) ref.current.indeterminate = some && !checked;
  }, [some, checked]);
  return <input ref={ref} type="checkbox" className="row-check" checked={checked} onChange={onChange} aria-label={label} />;
}

export default function TasksPage({ data, user, toggleTask, openTask, setModal, query, reload, notify }) {
  const params = new URLSearchParams(query);
  const team = can(user, "view_team_records");
  const fromLink = params.get("task") ? "task" : params.get("view") === "overdue" ? "overdue" : "";
  // ?task=ID (from a notification or search) opens that task
  useEffect(() => {
    const task = data.tasks.find((t) => t.id === params.get("task"));
    if (task) setModal({ type: "task", record: task });
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  // the list view picker is the page heading ("All Tasks ▾"), like the other list pages (listHelpers.js taskViews)
  const views = taskViews(user.id, team);
  const [view, setView] = useState("All Tasks");
  const [pickerOpen, setPickerOpen] = useState(false);
  const pickerRef = useRef(null);
  useEffect(() => {
    if (!pickerOpen) return undefined;
    const away = (e) => !pickerRef.current?.contains(e.target) && setPickerOpen(false);
    document.addEventListener("mousedown", away);
    return () => document.removeEventListener("mousedown", away);
  }, [pickerOpen]);
  const [search, setSearch] = useState("");
  const [picked, setPicked] = useState(() => new Set());
  const [reassignTo, setReassignTo] = useState("");
  const [busy, setBusy] = useState(false);
  // One list; the column headers filter it: Status, Due Date, Priority, Type, Related To and (team) Assigned To
  const defs = [
    { key: "status", label: "Status", options: opts(["Open", "Done", "Auto-closed"]), get: (t) => t.status },
    { key: "due", label: "Due Date", type: "date", future: true, ranges: TASK_DUE_RANGES, get: (t) => t.due },
    { key: "priority", label: "Priority", options: opts(PRIORITIES), get: (t) => t.priority },
    { key: "kind", label: "Type", options: [["auto", "Automatic"], ["manual", "Manual"]], get: (t) => (t.is_auto ? "auto" : "manual") },
    { key: "related", label: "Record Type", options: [["leads", "Lead"], ["opportunities", "Opportunity"], ["general", "General"]], get: (t) => t.relatedType },
    ...(team ? [{ key: "owner", label: "Assigned To", options: ownerOptions(data.users || [], user), get: (t) => String(t.owner_id) }] : []),
  ];
  const [stored, setStored] = useFilters("tasks");
  // Home > "You have N overdue tasks": your open overdue tasks, as a temporary view. Its filter is kept here, not saved,
  // so the filters you saved yourself are untouched and come back when you leave it (Show all tasks, or another view)
  const [shortcut, setShortcut] = useState(fromLink === "overdue");
  const [shortcutFilters, setShortcutFilters] = useState(OVERDUE_SHORTCUT_FILTERS);
  const filterValues = shortcut ? shortcutFilters : stored;
  const setFilterValues = shortcut ? setShortcutFilters : setStored;
  const leaveShortcut = (nextView = "All Tasks") => {
    setShortcut(false);
    setView(nextView);
    window.history.replaceState(null, "", "#/tasks"); // a reload then opens the normal list
  };
  // a link to one task starts without leftover filters, so the task is in the list
  useEffect(() => {
    if (fromLink === "task") setStored({});
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  const active = Object.fromEntries(
    Object.entries(filterValues).filter(([k, v]) => {
      const f = defs.find((d) => d.key === k.split("_")[0]);
      if (!f || !filterValues[f.key]) return false;
      if (f.type === "date") return k !== f.key || v === "custom" || f.ranges.some(([o]) => o === v);
      return !f.options || k !== f.key || f.options.some(([o]) => o === v);
    }),
  );
  const viewTest = shortcut ? (t) => isMyOpenTask(t, user.id) : views.find(([name]) => name === view)[1];
  const rows = applyFilters(data.tasks.filter(viewTest), defs, active)
    .filter((t) => !search.trim() || `${t.title} ${t.related_to || ""}`.toLowerCase().includes(search.trim().toLowerCase()))
    .sort((a, b) => Number(a.completed) - Number(b.completed) || a.due_date.localeCompare(b.due_date));
  const resetKey = `${shortcut ? "shortcut" : view}|${search}|${JSON.stringify(active)}`;
  const { pageRows, pager } = usePaged(rows, resetKey);
  useEffect(() => setPicked(new Set()), [resetKey]);

  const selectable = (t) => !t.completed; // only open tasks are marked done or reassigned
  const pageIds = pageRows.filter(selectable).map((t) => t.id);
  const pageTicked = pageIds.filter((id) => picked.has(id)).length;
  const allOnPage = pageIds.length > 0 && pageTicked === pageIds.length;
  const togglePage = () =>
    setPicked((s) => {
      const next = new Set(s);
      pageIds.forEach((id) => (allOnPage ? next.delete(id) : next.add(id)));
      return next;
    });
  const toggleOne = (id) =>
    setPicked((s) => {
      const next = new Set(s);
      next.has(id) ? next.delete(id) : next.add(id);
      return next;
    });
  const openRows = rows.filter(selectable);
  const selectAllRows = () => setPicked(new Set(openRows.map((t) => t.id)));
  const canReassign = can(user, "reassign_owner");
  const people = (data.users || []).filter((u) => u.is_active !== false && u.role !== "Admin");

  const runBulk = async (action) => {
    setBusy(true);
    try {
      const result = await api.bulkTasks({
        ids: [...picked].map(Number),
        action,
        ...(action === "reassign" ? { owner_id: Number(reassignTo) } : {}),
      });
      const n = result.done.length;
      const who = action === "reassign" ? people.find((u) => String(u.id) === reassignTo)?.full_name : "";
      const doneText =
        action === "complete" ? `${n} task${n === 1 ? "" : "s"} marked as done.` : `${n} task${n === 1 ? "" : "s"} reassigned to ${who}.`;
      const skipped = result.skipped.length
        ? ` ${result.skipped.length} skipped: ${result.skipped
            .slice(0, 3)
            .map((s) => `${s.title} (${s.reason})`)
            .join(", ")}${result.skipped.length > 3 ? "…" : ""}`
        : "";
      notify?.(doneText + skipped);
      setPicked(new Set());
      setReassignTo("");
      await reload?.();
    } catch (err) {
      notify?.(err.message);
    } finally {
      setBusy(false);
    }
  };

  const count = picked.size;

  return (
    <div className="page">
      <section className="list-header card leads-header">
        <div className="list-title">
          <ObjectIcon type="task" size={36} />
          <div>
            {/* like the other list pages: the object, the list view picker as the heading, then the count */}
            <p className="list-eyebrow">Tasks</p>
            <div className="view-picker task-view-picker" ref={pickerRef}>
              <h1>
                <button
                  type="button"
                  className="view-button"
                  onClick={() => setPickerOpen((o) => !o)}
                  aria-haspopup="listbox"
                  aria-expanded={pickerOpen}
                  title="Choose a list view"
                >
                  {shortcut ? "My Overdue Tasks" : view}
                  <Icon name="down" size={14} />
                </button>
              </h1>
              {pickerOpen && (
                <ul className="menu-pop" role="listbox" aria-label="List views">
                  <li className="menu-label" role="presentation" aria-hidden="true">
                    LIST VIEWS
                  </li>
                  {views.map(([name]) => (
                    <li key={name} role="none">
                      <button
                        type="button"
                        role="option"
                        aria-selected={!shortcut && name === view}
                        onClick={() => {
                          if (shortcut) leaveShortcut(name);
                          else setView(name);
                          setPickerOpen(false);
                        }}
                      >
                        {!shortcut && name === view && <Icon name="check" size={13} />} {name}
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </div>
            <p className="list-count" aria-live="polite">
              <b>
                {rows.length.toLocaleString()} task{rows.length === 1 ? "" : "s"}
              </b>
              <span>Sorted by Due Date</span>
            </p>
          </div>
          <div className="list-buttons task-actions">
            {count > 0 && (
              <>
                <span className="task-picked">
                  {count} selected
                  {count < openRows.length && allOnPage && (
                    <button className="link" onClick={selectAllRows}>
                      Select all {openRows.length}
                    </button>
                  )}
                  <button className="link" onClick={() => setPicked(new Set())}>
                    Clear
                  </button>
                </span>
                {canReassign && (
                  <select value={reassignTo} onChange={(e) => setReassignTo(e.target.value)} aria-label="Reassign to" className="task-reassign">
                    <option value="">Reassign to…</option>
                    {people.map((u) => (
                      <option key={u.id} value={u.id}>
                        {u.id === user.id ? `${u.full_name} (me)` : u.full_name}
                      </option>
                    ))}
                  </select>
                )}
                {canReassign && reassignTo && (
                  <button className="sf-button" disabled={busy} onClick={() => runBulk("reassign")}>
                    Reassign
                  </button>
                )}
              </>
            )}
            {/* Mark as Done works on the ticked tasks: a secondary action. New Task is the page's main action. */}
            <button
              className="sf-button"
              disabled={busy || !count}
              onClick={() => runBulk("complete")}
              title={count ? `Mark the ${count} selected task${count === 1 ? "" : "s"} as done` : "Tick tasks in the list first"}
            >
              <Icon name="check" size={14} />
              Mark as Done
            </button>
            <button className="sf-button brand" onClick={() => openTask()}>
              <Icon name="plus" size={14} />
              New Task
            </button>
          </div>
        </div>
        {/* second row: the search, then what the list is filtered by */}
        <div className="list-controls">
          <label className="list-search">
            <Icon name="search" size={14} />
            <input placeholder="Search this list..." value={search} onChange={(e) => setSearch(e.target.value)} aria-label="Search tasks" />
          </label>
          {shortcut ? (
            <p className="filter-line shortcut-line" role="status">
              From Home: your open tasks that are overdue. Your saved filters aren&apos;t changed.{" "}
              <button className="link filter-clear" onClick={() => leaveShortcut()}>
                Show all tasks
              </button>
            </p>
          ) : (
            filterSummary(defs, active) && (
              <p className="filter-line">
                Filtered by <b className="filter-note">{filterSummary(defs, active)}</b>{" "}
                <button className="link filter-clear" onClick={() => setFilterValues({})}>
                  Clear filters
                </button>
              </p>
            )
          )}
        </div>
      </section>
      <section className="card table-card">
        <div className="table-scroll">
          <table className="sf-table">
            <thead>
              <tr>
                <th className="rownum">
                  <Check checked={allOnPage} some={pageTicked > 0} onChange={togglePage} label="Select all open tasks on this page" />
                </th>
                {[
                  ["Subject"],
                  ["Type", "kind"],
                  ["Due Date", "due", "date"],
                  ["Related To", "related"],
                  ["Priority", "priority"],
                  ["Status", "status"],
                  ["Assigned To", "owner"],
                  ["Reminder", null, "date"],
                ].map(([label, key, className]) => (
                  <Th key={label} label={label} className={className} filter={key && defs.find((f) => f.key === key)} values={active} onChange={setFilterValues} />
                ))}
              </tr>
            </thead>
            <tbody>
              {pageRows.map((t) => (
                <tr key={t.id} className={`${t.completed ? "row-done" : ""} ${picked.has(t.id) ? "row-selected" : ""}`}>
                  <td className="rownum">
                    <input
                      type="checkbox"
                      className="row-check"
                      checked={t.completed || picked.has(t.id)}
                      disabled={t.completed}
                      onChange={() => toggleOne(t.id)}
                      aria-label={t.completed ? `${t.title}: ${t.status}` : `Select ${t.title}`}
                      title={t.completed ? t.status : "Select (then Mark as Done or Reassign)"}
                    />
                  </td>
                  <td>
                    <button className="link" onClick={() => setModal({ type: "task", record: t })}>
                      {t.title}
                    </button>
                  </td>
                  <td className="muted">{t.is_auto ? "Automatic" : "Manual"}</td>
                  <td className={`date ${!t.completed && t.isOverdue ? "overdue" : ""}`}>{shortDate(t.due_date)}</td>
                  <td>
                    {t.relatedType !== "general" ? (
                      <a href={`#/${t.relatedType}/${t.relatedId}`}>{t.related_to}</a>
                    ) : (
                      <span className="muted">General</span>
                    )}
                  </td>
                  <td className={t.priority === "High" ? "high" : ""}>{t.priority}</td>
                  <td>{t.status}</td>
                  <td>{t.owner}</td>
                  <td className="date">{shortDateTime(t.reminder_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {!rows.length && <p className="table-empty">No tasks match these filters.</p>}
        </div>
        <Pagination {...pager} noun="task" label="Tasks pages" />
      </section>
    </div>
  );
}
