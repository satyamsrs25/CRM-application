import React, { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { api } from "./api";
import { BrandMark } from "./Login";
import { can, canManageAccess } from "./permissions";
import { canSeeActivityLog } from "./activityLog.js";
import { Avatar, Icon, ObjectIcon } from "./ui";
import { notificationTime, notificationTimeFull, shortNotification } from "./notificationText";

export const TABS = [
  ["home", "Home", "/", "home"],
  ["assistant", "AI Assistant", "/assistant", "assistant"],
  ["opportunities", "Opportunities", "/opportunities", "opportunity"],
  ["leads", "Leads", "/leads", "lead"],
  ["tasks", "Tasks", "/tasks", "task"],
  ["accounts", "Accounts", "/accounts", "account"],
  ["contacts", "Contacts", "/contacts", "contact"],
];

// "App Launcher" (the 9 dots): every page of the app plus the test inbox (API docs are for developers, not shown here)
const LAUNCHER_LINKS = [
  ["Test Inbox", "Emails the app has sent (local test mailbox)", "http://localhost:8026", "note"],
];

function AppLauncher({ onClose }) {
  const [q, setQ] = useState("");
  const match = (text) => text.toLowerCase().includes(q.trim().toLowerCase());
  return (
    <div className="launcher" role="dialog" aria-label="App Launcher">
      <div className="launcher-head">
        <h2>App Launcher</h2>
        <label className="list-search">
          <Icon name="search" size={14} />
          <input autoFocus placeholder="Search apps and items..." value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search apps and items" />
        </label>
      </div>
      <h3>Sales</h3>
      <div className="launcher-grid">
        {TABS.filter(([, label]) => match(label)).map(([key, label, path, icon]) => (
          <a key={key} href={`#${path}`} onClick={onClose}>
            <ObjectIcon type={icon} size={32} />
            <span>{label}</span>
          </a>
        ))}
      </div>
      <h3>Tools</h3>
      <div className="launcher-grid">
        {LAUNCHER_LINKS.filter(([label]) => match(label)).map(([label, text, url, icon]) => (
          <a key={label} href={url} target="_blank" rel="noreferrer" onClick={onClose}>
            <ObjectIcon type={icon} size={32} />
            <span>
              {label}
              <small>{text}</small>
            </span>
          </a>
        ))}
      </div>
    </div>
  );
}

const routeFor = {
  Lead: "leads",
  Opportunity: "opportunities",
  Account: "accounts",
  Contact: "contacts",
  Task: "tasks",
};

// Closes a popover when clicking outside it or pressing Escape (also the campaign engagement Help)
export function useDismiss(open, setOpen) {
  const ref = useRef(null);
  useEffect(() => {
    if (!open) return;
    const onClick = (e) => !ref.current?.contains(e.target) && setOpen(false);
    const onKey = (e) => e.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", onClick);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onClick);
      document.removeEventListener("keydown", onKey);
    };
  }, [open, setOpen]);
  return ref;
}

function GlobalSearch() {
  const [q, setQ] = useState("");
  const [results, setResults] = useState([]);
  const [open, setOpen] = useState(false);
  const ref = useDismiss(open, setOpen);
  useEffect(() => {
    if (!q.trim()) {
      setResults([]);
      return;
    }
    const t = setTimeout(() => {
      api
        .search(q.trim())
        .then(setResults)
        .catch(() => setResults([]));
    }, 250);
    return () => clearTimeout(t);
  }, [q]);
  const pick = (r) => {
    window.location.hash = r.type === "Task" ? `/tasks?task=${r.id}` : `/${routeFor[r.type]}/${r.id}`;
    setQ("");
    setOpen(false);
  };
  return (
    <div className="global-search" ref={ref}>
      <Icon name="search" size={16} />
      <input
        aria-label="Search"
        placeholder="Search..."
        value={q}
        onFocus={() => setOpen(true)}
        onChange={(e) => {
          setQ(e.target.value);
          setOpen(true);
        }}
      />
      {open && q.trim() && (
        <div className="search-drop" role="listbox">
          {results.length ? (
            results.map((r) => (
              <button key={r.type + r.id} role="option" onClick={() => pick(r)}>
                <ObjectIcon type={r.type} size={24} />
                <span>
                  <b>{r.name}</b>
                  <small>
                    {r.type}
                    {r.detail ? ` • ${r.detail}` : ""}
                  </small>
                </span>
              </button>
            ))
          ) : (
            <p>No results for "{q.trim()}"</p>
          )}
        </div>
      )}
    </div>
  );
}

const POLL_MS = 15000;
const iconFor = (n) =>
  n.kind === "reminder" ? "task" : /^(New )?leads?\b/i.test(n.title) ? "lead" : n.title.startsWith("Opportunity") ? "opportunity" : "task";

// A corner pop-up: it has its own timer from the moment it appears (newer pop-ups don't restart it), goes after four
// seconds, or at once with its close button, and slides out briefly. Going (by itself or dismissed) only removes the
// pop-up: the notification stays in the bell, unread. Clicking the pop-up opens the notification, which marks it read.
const POPUP_MS = 4000;
const POPUP_EXIT_MS = 200;
function Popup({ n, onOpen, onGone }) {
  const [leaving, setLeaving] = useState(false);
  useEffect(() => {
    const t = setTimeout(() => setLeaving(true), POPUP_MS);
    return () => clearTimeout(t);
  }, []);
  useEffect(() => {
    if (!leaving) return undefined;
    const t = setTimeout(onGone, POPUP_EXIT_MS); // the exit animation's length
    return () => clearTimeout(t);
  }, [leaving]);
  return (
    <div className={`popup ${n.kind === "reminder" ? "reminder" : ""} ${leaving ? "leaving" : ""}`}>
      <button className="popup-body" onClick={onOpen} tabIndex={leaving ? -1 : undefined}>
        <ObjectIcon type={iconFor(n)} size={28} />
        <span>
          <small>{n.kind === "reminder" ? "Reminder" : "Update"}</small>
          <b>{n.title}</b>
          <span>{shortNotification(n.message).split("\n")[0]}</span>
        </span>
      </button>
      <button className="popup-close" aria-label="Dismiss" onClick={() => setLeaving(true)} tabIndex={leaving ? -1 : undefined}>
        <Icon name="close" size={12} />
      </button>
    </div>
  );
}

// The bell. Two kinds of notifications:
//  - updates (stage changes, assignments): pop up in the corner when they arrive (each pop-up goes away by
//    itself after four seconds) and stay in the bell list for 30 days; unread ones have a blue dot and count in the red badge
//  - reminders (tasks, demos, close dates, overdue): stay on the bell until the task is done
// Clicking a notification or "Mark all read" only clears the dot; nothing is removed from the list.
function Bell({ data, open, setOpen, notify }) {
  const [items, setItems] = useState(data.notifications);
  const [popups, setPopups] = useState([]);
  const known = useRef(null);

  const receive = (list) => {
    setItems(list);
    if (known.current === null) {
      known.current = new Set(list.map((n) => n.id)); // first load: no pop-ups for old items
      return;
    }
    const fresh = list.filter((n) => !n.is_read && !known.current.has(n.id));
    fresh.forEach((n) => known.current.add(n.id));
    if (fresh.length) setPopups((p) => [...fresh.slice(0, 3), ...p].slice(0, 3));
  };
  useEffect(() => receive(data.notifications), [data.notifications]);
  useEffect(() => {
    const timer = setInterval(() => {
      if (document.hidden) return;
      api.notifications().then(receive).catch(() => {});
    }, POLL_MS);
    return () => clearInterval(timer);
  }, []);
  const unread = items.filter((n) => !n.is_read);
  const markAllRead = () => {
    setItems((list) => list.map((n) => ({ ...n, is_read: true })));
    api.readAllNotifications().catch((err) => notify(err.message));
  };
  useEffect(() => {
    if (open) setPopups([]); // the list shows them now
  }, [open]);

  const go = (n) => {
    setOpen(false);
    setPopups((p) => p.filter((x) => x.id !== n.id));
    if (!n.is_read) {
      setItems((list) => list.map((x) => (x.id === n.id ? { ...x, is_read: true } : x)));
      api.readNotification(n.id).catch(() => {});
    }
    window.location.hash = n.link || (n.task_id ? `/tasks?task=${n.task_id}` : "/tasks");
  };
  const row = (n) => (
    <button
      key={n.id}
      className={`notification ${n.kind === "reminder" ? "reminder" : ""} ${n.is_read ? "read" : "unread"}`}
      onClick={() => go(n)}
      title={n.message || undefined}
    >
      <ObjectIcon type={iconFor(n)} size={24} />
      <span>
        <b>
          {n.title}
          {!n.is_read && <i className="new-dot" aria-label="new" />}
        </b>
        <small className="notification-text">{shortNotification(n.message)}</small>
        <small className="when" title={notificationTimeFull(n.created_at)}>
          {notificationTime(n.created_at)}
        </small>
      </span>
    </button>
  );
  const updates = items.filter((n) => n.kind !== "reminder");
  const reminders = items.filter((n) => n.kind === "reminder");

  return (
    <>
      <button
        className="plain-icon header-icon"
        title="Notifications"
        aria-label={`Notifications${unread.length ? `, ${unread.length} new` : ""}`}
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        <Icon name="bell" size={20} />
        {unread.length > 0 && <span className="bell-count">{unread.length}</span>}
      </button>
      {open && (
        <div className="menu-pop notifications-pop">
          <div className="notifications-head">
            <h3>Notifications</h3>
            {unread.length > 0 && (
              <button className="link" onClick={markAllRead}>
                Mark all read
              </button>
            )}
          </div>
          {!updates.length && !reminders.length && <p className="muted">No notifications in the last 30 days.</p>}
          {reminders.length > 0 && (
            <>
              <h4 className="bell-section">Reminders</h4>
              {reminders.map(row)}
            </>
          )}
          {updates.length > 0 && (
            <>
              <h4 className="bell-section">Updates</h4>
              {updates.map(row)}
            </>
          )}
        </div>
      )}
      {popups.length > 0 && !open && (
        <div className="popups" role="status" aria-live="polite">
          {popups.map((n) => (
            <Popup key={n.id} n={n} onOpen={() => go(n)} onGone={() => setPopups((p) => p.filter((x) => x.id !== n.id))} />
          ))}
        </div>
      )}
    </>
  );
}

// Log Out asks first. Cancel (or Escape, or a click beside the dialog) keeps the session as it is; Log Out signs out the
// usual way. Only the menu's Log Out asks: the automatic sign-out after inactivity and an expired session sign out
// directly. Shown over the whole page (outside the header, whose stacking would put it under the page).
function LogoutConfirm({ onCancel, onConfirm }) {
  const box = useRef(null);
  const cancel = useRef(null);
  useEffect(() => {
    cancel.current?.focus();
    const key = (e) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onCancel();
      }
      if (e.key !== "Tab") return;
      // keep the keyboard in the dialog: Tab goes round its two buttons
      const buttons = [...(box.current?.querySelectorAll("button") || [])];
      const at = buttons.indexOf(document.activeElement);
      const next = buttons[(at + (e.shiftKey ? -1 : 1) + buttons.length) % buttons.length];
      if (next) {
        e.preventDefault();
        next.focus();
      }
    };
    document.addEventListener("keydown", key);
    return () => document.removeEventListener("keydown", key);
  }, [onCancel]);
  return createPortal(
    <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && onCancel()}>
      <section ref={box} className="modal small-modal logout-confirm" role="alertdialog" aria-modal="true" aria-labelledby="logout-title" aria-describedby="logout-text">
        <header className="modal-header">
          <h2 id="logout-title">Log Out</h2>
        </header>
        <div className="modal-body">
          <p id="logout-text">Are you sure you want to log out?</p>
        </div>
        <footer className="modal-footer">
          <button type="button" ref={cancel} className="sf-button" onClick={onCancel}>
            Cancel
          </button>
          <button type="button" className="sf-button brand" onClick={onConfirm}>
            Log Out
          </button>
        </footer>
      </section>
    </div>,
    document.body
  );
}

export default function Header({ section, user, data, onLogout, openNew, notify, toggleSidebar, navCollapsed = false }) {
  const [menu, setMenu] = useState(null); // "apps" (App Launcher, hidden for now) | "bell" | "user"
  const [confirmLogout, setConfirmLogout] = useState(false);
  const userButton = useRef(null);
  const cancelLogout = React.useCallback(() => {
    setConfirmLogout(false);
    userButton.current?.focus(); // back where the person was
  }, []);
  const toggle = (name) => setMenu((m) => (m === name ? null : name));
  const ref = useDismiss(!!menu, () => setMenu(null));
  useEffect(() => setMenu(null), [section]);
  return (
    <header className="global-header" ref={ref}>
      <div className="header-top">
        <div className="header-left">
          <button
            className="plain-icon menu-toggle"
            aria-label="Show or hide the navigation"
            title={navCollapsed ? "Show page names" : "Show icons only"}
            aria-controls="main-nav"
            aria-expanded={!navCollapsed}
            onClick={toggleSidebar}
          >
            <Icon name="list" size={20} />
          </button>
          {/* App Launcher - hidden for now. Remove these comment marks to show it again.
          <div className="pop-wrap">
            <button
              className={`launcher-button ${menu === "apps" ? "on" : ""}`}
              aria-label="App Launcher"
              title="App Launcher"
              aria-expanded={menu === "apps"}
              onClick={() => toggle("apps")}
            >
              <Icon name="apps" size={18} />
            </button>
            {menu === "apps" && <AppLauncher onClose={() => setMenu(null)} />}
          </div> 
          */}
          <a className="header-brand" href="#/" aria-label="SalesTrack home">
            <BrandMark size={34} />
            <span>SalesTrack</span>
          </a>
        </div>
        <GlobalSearch />
        <div className="header-icons">
          <div className="pop-wrap">
            <Bell data={data} open={menu === "bell"} setOpen={(v) => setMenu(v ? "bell" : null)} notify={notify} />
          </div>
          <div className="pop-wrap">
            <button ref={userButton} className="avatar-button header-user" aria-label="View profile" aria-expanded={menu === "user"} onClick={() => toggle("user")}>
              <Avatar name={user.full_name} size={32} />
              <span className="header-user-text">
                <b>{user.full_name}</b>
                <small>{user.base_role || user.role}{user.grant_admin ? " · Admin access" : user.grant_manager ? " · Manager access" : ""}</small>
              </span>
              <Icon name="down" size={12} />
            </button>
            {menu === "user" && (
              <div className="menu-pop user-pop">
                <div className="user-card">
                  <Avatar name={user.full_name} size={44} />
                  <div>
                    <b>{user.full_name}</b>
                    <small>{user.base_role || user.role}{user.grant_admin ? " · Admin access" : user.grant_manager ? " · Manager access" : ""}</small>
                  </div>
                </div>
                {/* My Profile opens as its own page, not a pop-up */}
                <a href="#/profile" onClick={() => setMenu(null)}>
                  <Icon name="user" size={16} /> My Profile
                </a>
                {/* Manage Access is in the side panel and Change Password on My Profile, so the menu stays short */}
                <button onClick={() => (setMenu(null), setConfirmLogout(true))}>
                  <Icon name="logout" size={16} /> Log Out
                </button>
              </div>
            )}
          </div>
        </div>
      </div>
      {confirmLogout && <LogoutConfirm onCancel={cancelLogout} onConfirm={onLogout} />}
    </header>
  );
}

// Left navigation panel (collapses to icons)
export function Sidebar({ section, data, user, collapsed }) {
  const openTasks = data.tasks.filter((t) => !t.completed && t.owner_id === user.id).length;
  return (
    <nav id="main-nav" className={`sidebar ${collapsed ? "collapsed" : ""}`} aria-label="Main navigation">
      <ul>
        {[
          ...TABS,
          ...(can(user, "send_campaigns") || user.role === "Admin" ? [["campaigns", "Email Campaigns", "/campaigns", "campaign"]] : []),
          ...(canManageAccess(user) ? [["users", "Manage Access", "/users", "contact"]] : []),
          ...(canSeeActivityLog(user) ? [["activity-log", "Activity Log", "/activity-log", "activity"]] : []),
        ].map(([key, label, path, icon]) => (
          <li key={key}>
            <a
              href={`#${path}`}
              className={
                section === key ||
                (key === "users" && section === "permissions") ||
                (key === "leads" && section === "transfer-requests") ||
                (key === "home" && section === "analytics")
                  ? "active"
                  : ""
              }
              aria-current={section === key ? "page" : undefined}
              title={collapsed ? label : undefined}
            >
              <ObjectIcon type={icon} size={24} />
              {/* icons only (collapsed, or a narrow screen): the name is still read out, and the task count stays as a badge */}
              <span className={`nav-label ${collapsed ? "sr-only" : ""}`}>{label}</span>
              {key === "tasks" && openTasks > 0 && (
                <span className="nav-count">
                  {openTasks}
                  <span className="sr-only"> open</span>
                </span>
              )}
            </a>
          </li>
        ))}
      </ul>
    </nav>
  );
}
