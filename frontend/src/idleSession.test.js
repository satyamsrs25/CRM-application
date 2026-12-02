// Automatic sign-out after inactivity (idleSession.js, IdleSession.jsx, App.jsx): a controlled clock and timers, one
// shared storage for several tabs. Nothing waits for real time.
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  ACTIVITY_EVENTS,
  ACTIVITY_KEY,
  REPORT_EVERY_MS,
  REPORTED_KEY,
  countdownText,
  createIdleTracker,
  idleNotice,
  idleState,
  idleWarningText,
  personActivity,
  startActivityClock,
} from "./idleSession.js";

const MIN = 60000;
const source = (file) => readFileSync(new URL(file, import.meta.url), "utf8").replace(/\r\n/g, "\n");

// a browser: one clock, timers that fire when the clock passes them, one localStorage shared by its tabs
function browser(start = Date.UTC(2026, 11, 1, 9, 0, 0)) {
  let now = start;
  let timers = [];
  let nextId = 1;
  const items = new Map();
  const storage = {
    getItem: (k) => (items.has(k) ? items.get(k) : null),
    setItem: (k, v) => items.set(k, String(v)),
    removeItem: (k) => items.delete(k),
  };
  const b = {
    storage,
    now: () => now,
    setTimer: (fn, ms) => {
      const id = nextId++;
      timers.push({ id, at: now + ms, fn });
      return id;
    },
    clearTimer: (id) => (timers = timers.filter((t) => t.id !== id)),
    pending: () => timers.length,
    // time passes and due timers fire (a tab that sleeps doesn't: use sleep)
    advance(ms) {
      const end = now + ms;
      for (;;) {
        const due = timers.filter((t) => t.at <= end).sort((a, c) => a.at - c.at)[0];
        if (!due) break;
        timers = timers.filter((t) => t !== due);
        now = due.at;
        due.fn();
      }
      now = end;
    },
    sleep(ms) {
      now += ms; // the computer slept: no timer fired
    },
    tab(policy = { idle_minutes: 30, warning_seconds: 60 }) {
      const seen = { changes: [], expired: 0, reports: 0 };
      const tracker = createIdleTracker({
        policy,
        storage,
        now: b.now,
        setTimer: b.setTimer,
        clearTimer: b.clearTimer,
        report: () => seen.reports++,
        onChange: (state) => seen.changes.push(state),
        onExpire: () => seen.expired++,
      });
      tracker.start();
      return { tracker, seen, phase: () => seen.changes.at(-1)?.phase };
    },
  };
  return b;
}

test("Idle: a warning after exactly 30 minutes without activity, a 60-second countdown, then one sign-out", () => {
  const b = browser();
  startActivityClock(b.storage, b.now()); // signing in starts the clock
  const { seen, phase } = b.tab();
  assert.equal(phase(), "active");
  b.advance(30 * MIN - 1);
  assert.equal(phase(), "active"); // 29:59.999: no warning yet
  b.advance(1);
  assert.equal(phase(), "warning");
  assert.equal(seen.changes.at(-1).secondsLeft, 60);
  b.advance(15000);
  assert.equal(seen.changes.at(-1).secondsLeft, 45); // the countdown, a second at a time
  assert.equal(countdownText(45), "0:45");
  assert.equal(countdownText(60), "1:00");
  b.advance(44999);
  assert.equal(seen.expired, 0); // 30:59.999
  b.advance(1);
  assert.equal(seen.expired, 1);
  assert.equal(phase(), "expired");
  assert.equal(b.pending(), 0); // nothing left running
  b.advance(60 * MIN);
  assert.equal(seen.expired, 1); // once
  assert.match(idleNotice({ idle_minutes: 30 }), /signed out after 30 minutes without activity/);
  assert.match(idleNotice({ idle_minutes: 1 }), /signed out after 1 minute without activity/);
  assert.equal(idleWarningText(30), "For your security, SalesTrack signs you out after 30 minutes without activity. Select Continue Session to stay signed in.");
});

test("Idle: only the person's own activity counts; while the warning shows, only Continue Session answers it", () => {
  const b = browser();
  startActivityClock(b.storage, b.now());
  const { tracker, seen, phase } = b.tab();
  b.advance(20 * MIN);
  tracker.activity(); // a click 20 minutes in
  b.advance(30 * MIN - 1);
  assert.equal(phase(), "active");
  b.advance(1);
  assert.equal(phase(), "warning");
  tracker.activity(); // moving the mouse during the warning doesn't keep the session
  b.advance(30000);
  assert.equal(phase(), "warning");
  tracker.continueSession();
  assert.equal(phase(), "active");
  assert.equal(seen.expired, 0);
  b.advance(30 * MIN);
  assert.equal(phase(), "warning"); // a new 30 minutes from Continue Session
  // the idle setting turned off on the server: never a warning
  const off = browser();
  const quiet = off.tab({ idle_minutes: 0, warning_seconds: 60 });
  off.advance(24 * 60 * MIN);
  assert.equal(quiet.phase(), "active");
  assert.equal(quiet.seen.expired, 0);
  assert.equal(off.pending(), 0);
});

test("Idle: background refreshes never count as activity, and only the tracker reports activity to the server", () => {
  // the activity clock is touched only by the tracker (DOM input events) and by sign-in / sign-out in App.jsx
  for (const file of ["./api.js", "./Header.jsx", "./CampaignsPage.jsx", "./useWorkspace.js"])
    assert.doesNotMatch(source(file), /ACTIVITY_KEY|crm-last-activity|\.activity\(|reportActivity\(/, file);
  assert.deepEqual(ACTIVITY_EVENTS, ["pointerdown", "keydown", "wheel", "touchstart", "mousemove"]); // no "scroll"
  const idle = source("./IdleSession.jsx");
  assert.match(idle, /report: \(\) => api\.reportActivity\(\)/);
  assert.match(idle, /const seen = personActivity\(event, pointer\);\s+pointer = seen\.last;\s+if \(seen\.counts\) t\.activity\(\);/);
  // events a script makes, and a mousemove without movement (sent when the page changes under a still pointer), aren't
  // the person's activity; a real move, a click, a key or the wheel are
  const at = (x, y, extra = {}) => ({ type: "mousemove", isTrusted: true, screenX: x, screenY: y, ...extra });
  let seen = personActivity(at(10, 10), null);
  assert.deepEqual(seen, { counts: false, last: "10,10" }); // the first one only says where the pointer is
  seen = personActivity(at(10, 10), seen.last);
  assert.equal(seen.counts, false); // the same place: the page changed under it
  seen = personActivity(at(14, 9), seen.last);
  assert.equal(seen.counts, true); // it moved
  assert.equal(personActivity(at(30, 30, { isTrusted: false }), "14,9").counts, false); // dispatched by a script
  for (const type of ["pointerdown", "keydown", "wheel", "touchstart"]) assert.equal(personActivity({ type, isTrusted: true }).counts, true, type);
  assert.equal(personActivity({ type: "keydown", isTrusted: false }).counts, false);
  // polling with no input: the warning still comes at 30 minutes
  const b = browser();
  startActivityClock(b.storage, b.now());
  const { phase } = b.tab();
  for (let i = 0; i < 60; i++) b.advance(30000); // e.g. the bell refreshing every 30 s
  assert.equal(phase(), "warning");
});

test("Idle: tabs share one clock: activity in one keeps the others, Continue in one closes the warning in all", () => {
  const b = browser();
  startActivityClock(b.storage, b.now());
  const a = b.tab();
  const c = b.tab();
  b.advance(25 * MIN);
  a.tracker.activity(); // working in tab A
  b.advance(10 * MIN); // 35 minutes since tab C saw anything itself
  assert.equal(c.phase(), "active");
  b.advance(20 * MIN); // 30 minutes after the activity in A: both warn
  assert.equal(a.phase(), "warning");
  assert.equal(c.phase(), "warning");
  a.tracker.continueSession();
  c.tracker.check(); // the storage event in tab C
  assert.equal(c.phase(), "active");
  b.advance(30 * MIN + 60000);
  assert.equal(a.seen.expired + c.seen.expired, 2); // both sign out together when nobody does anything
});

test("Idle: activity is reported at most every 15 seconds across tabs, and at once on Continue Session", () => {
  assert.equal(REPORT_EVERY_MS, 15000);
  const b = browser();
  startActivityClock(b.storage, b.now());
  const a = b.tab();
  const c = b.tab();
  a.tracker.activity(); // under a second after the sign-in: not written again
  b.advance(2000);
  a.tracker.activity();
  assert.equal(a.seen.reports, 1); // the first activity after signing in is reported
  b.advance(10000);
  a.tracker.activity();
  c.tracker.activity();
  assert.equal(a.seen.reports + c.seen.reports, 1); // within 15 s: not again, from either tab
  b.advance(5000);
  c.tracker.activity();
  assert.equal(c.seen.reports, 1); // 15 s after the last report
  b.advance(30 * MIN);
  c.tracker.continueSession();
  assert.equal(c.seen.reports, 2);
  assert.ok(Number(b.storage.getItem(REPORTED_KEY)) === b.now());
});

test("Idle: a reload keeps the clock; a tab that slept past the time signs out at once, without a warning", () => {
  const b = browser();
  startActivityClock(b.storage, b.now());
  const first = b.tab();
  b.advance(29 * MIN);
  first.tracker.stop(); // the page is reloaded
  const reloaded = b.tab();
  assert.equal(reloaded.phase(), "active");
  b.advance(MIN);
  assert.equal(reloaded.phase(), "warning"); // loading the page wasn't activity: 30 minutes since the last
  reloaded.tracker.continueSession();
  // the computer sleeps for two hours: no timer fires meanwhile
  b.sleep(120 * MIN);
  reloaded.tracker.activity(); // the first event after waking
  assert.equal(reloaded.seen.expired, 1);
  assert.ok(!reloaded.seen.changes.slice(-2).some((s) => s.phase === "warning")); // straight to signed out
  // a page opened after the time ran out (e.g. the next morning): signed out before anything else
  const late = b.tab();
  assert.equal(late.seen.expired, 1);
  assert.equal(idleState(b.now(), Number(b.storage.getItem(ACTIVITY_KEY)), null).phase, "expired");
  const app = source("./App.jsx");
  assert.match(app, /function openingState\(\) \{[\s\S]*?phase === "expired"[\s\S]*?api\.logout\("idle"\)[\s\S]*?saveSession\(null\)/);
});

test("Idle: signing out ends the session on the server, clears this browser and keeps the address after an automatic sign-out", () => {
  const app = source("./App.jsx");
  const signOut = app.slice(app.indexOf("const signOut = "), app.indexOf("update(null);\n  };", app.indexOf("const signOut = ")) + 20);
  // the server first (the request carries the token), then the browser forgets the login
  assert.ok(signOut.indexOf("api.logout(") < signOut.indexOf("update(null)"), signOut);
  assert.match(signOut, /clearActivityClock\(storage\(\)\)/);
  assert.match(signOut, /sessionStorage\.removeItem\("crm-campaign-watch"\)/);
  assert.match(signOut, /keepAddress = reason === "idle"/); // deep links: sign in again and continue where you were
  assert.match(signOut, /if \(!keepAddress\) window\.location\.hash = "\/";/);
  assert.match(app, /onLogout=\{\(\) => signOut\("logout"\)\}/);
  assert.match(app, /<IdleSignOut key=\{session\.token\} policy=\{session\.policy\}/);
  // the other tabs follow a sign-in or sign-out (the storage event), with the automatic sign-out's words
  assert.match(app, /addEventListener\("storage", onStorage\)/);
  assert.match(app, /setToken\(""\);/);
  // the inactivity clock starts at sign-in; the login page says why the last session ended
  assert.match(app, /startActivityClock\(storage\(\)\); \/\/ the inactivity clock starts at sign-in/);
  assert.match(source("./Login.jsx"), /typeof sessionExpired === "string" \? sessionExpired/);
  // every listener IdleSession.jsx adds is removed when it unmounts (sign-out), with its timer
  const idle = source("./IdleSession.jsx");
  for (const [target, name] of [["window", "name"], ["document", '"visibilitychange"'], ["window", '"focus"'], ["window", '"storage"']]) {
    const added = new RegExp(`${target}\\.addEventListener\\(${name}`).test(idle);
    const removed = new RegExp(`${target}\\.removeEventListener\\(${name}`).test(idle);
    assert.ok(added && removed, `${target} ${name}`);
  }
  assert.match(idle, /return \(\) => \{\s+t\.stop\(\);/);
  // the warning: an alert dialog with Continue Session (focused) and Sign out now
  assert.match(idle, /role="alertdialog"/);
  assert.match(idle, />\s+Continue Session\s+</);
  assert.match(idle, />\s+Sign out now\s+</);
  // the API's reason for a 401 (signed out after inactivity, password changed) reaches the sign-in page
  assert.match(source("./api.js"), /new CustomEvent\("crm-logout", \{ detail:/);
});

// ---------- the browser and the server agree (approved: warn at 30 minutes, 60 s to continue, then sign out) ----------

const backend = readFileSync(new URL("../../backend/app/sessions.py", import.meta.url), "utf8");
const constant = (name) => Number(new RegExp(`^${name} = (\\d+)`, "m").exec(backend)[1]);
const REPORT_S = constant("REPORT_EVERY_SECONDS");
const MARGIN_S = constant("SYNC_MARGIN_SECONDS");
const SERVER_LIMIT = (30 * 60 + 60 + REPORT_S + MARGIN_S) * 1000; // backend sessions.server_idle_limit()

// The server's view: the session's last activity is the sign-in or the last report it received (here: at once)
const serverEnds = (b, signIn) => Math.max(Number(b.storage.getItem(REPORTED_KEY)) || 0, signIn) + SERVER_LIMIT;

test("Idle: the server's limit is 31:30, with the same reporting interval as the browser", () => {
  assert.equal(REPORT_S * 1000, REPORT_EVERY_MS);
  assert.equal(MARGIN_S, 15);
  assert.equal(SERVER_LIMIT, 31 * MIN + 30000);
  assert.match(backend, /^SYNC_TOLERANCE_SECONDS = REPORT_EVERY_SECONDS \+ SYNC_MARGIN_SECONDS/m);
});

test("Idle: the server never ends a session the browser keeps, and ends it at most 30 s after the browser signs out", () => {
  // busy in two tabs, a click every 14 s (just under the reporting interval: the most a report can lag), then idle
  for (const gap of [1000, 7000, 14000, 14999]) {
    const b = browser();
    const signIn = b.now();
    startActivityClock(b.storage, signIn);
    const tabs = [b.tab(), b.tab()];
    for (let i = 0; i < 30; i++) {
      b.advance(gap);
      tabs[i % 2].tracker.activity();
    }
    const last = Number(b.storage.getItem(ACTIVITY_KEY));
    const browserOut = last + 31 * MIN;
    const serverOut = serverEnds(b, signIn);
    assert.ok(serverOut >= browserOut + MARGIN_S * 1000, `gap ${gap}: the server keeps it for a last-second Continue`);
    assert.ok(serverOut <= browserOut + 30000, `gap ${gap}: and ends it at most 30 s after the browser`);
    // background polling meanwhile changes neither side; the browser signs out on time, before the server
    b.advance(browserOut - b.now() - 1);
    assert.equal(tabs[0].seen.expired + tabs[1].seen.expired, 0);
    b.advance(1);
    assert.equal(tabs[0].seen.expired + tabs[1].seen.expired, 2);
    assert.ok(b.now() < serverOut);
  }
});

test("Idle: Continue Session in the last second still reaches the server in time (15 s to arrive)", () => {
  const b = browser();
  const signIn = b.now();
  startActivityClock(b.storage, signIn);
  const t = b.tab();
  b.advance(2000);
  t.tracker.activity(); // reported
  b.advance(14000);
  t.tracker.activity(); // not reported: the last activity is 14 s after the last report
  const browserOut = Number(b.storage.getItem(ACTIVITY_KEY)) + 31 * MIN;
  const serverOut = serverEnds(b, signIn);
  b.advance(browserOut - b.now() - 1); // the countdown's last millisecond
  assert.equal(t.phase(), "warning");
  t.tracker.continueSession();
  assert.ok(b.now() + MARGIN_S * 1000 <= serverOut, "the report arrives before the server's limit");
  assert.equal(Number(b.storage.getItem(REPORTED_KEY)), b.now()); // and starts the server's 31:30 again
  assert.equal(t.phase(), "active");
});

test("Idle: a sleeping or reloaded tab: the server's limit still follows the last reported activity", () => {
  const b = browser();
  const signIn = b.now();
  startActivityClock(b.storage, signIn);
  const first = b.tab();
  b.advance(5 * MIN);
  first.tracker.activity();
  first.tracker.stop(); // reloaded
  const again = b.tab();
  const serverOut = serverEnds(b, signIn);
  b.sleep(2 * 60 * MIN); // the computer sleeps two hours: the server ended the session meanwhile
  assert.ok(b.now() > serverOut);
  again.tracker.activity(); // waking up: the browser signs out at once, no report is sent
  assert.equal(again.seen.expired, 1);
  assert.equal(again.seen.reports, 0);
});
