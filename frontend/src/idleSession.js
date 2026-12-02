// Automatic sign-out after inactivity: the browser's part (the server's backstop is backend/app/sessions.py).
//
// Timing (an assumption: no interval was specified): a warning after 30 minutes without activity, a 60-second
// countdown with Continue Session, then sign-out. The server sends its setting with the login (SESSION_IDLE_MINUTES,
// SESSION_WARNING_SECONDS; 0 minutes = off); IDLE_DEFAULTS apply until it does.
//
// - Activity is only what the person does: typing, clicking, touching, the mouse wheel, moving the mouse
//   (ACTIVITY_EVENTS, checked by personActivity). API requests, background refreshes (the bell, campaign progress and
//   engagement) and timers never count; nor do events a script makes, a mousemove without movement (browsers send one
//   when the page changes under a still pointer), or a scroll on its own (a refresh that shortens a list can scroll
//   the page; a person scrolls with the wheel, keys, touch or a click).
// - Every tab shares one clock: the last activity is kept in localStorage (ACTIVITY_KEY), so activity in any tab keeps
//   all of them signed in, the warning shows in each, and Continue Session in one closes it in all.
// - Wall-clock time (Date.now): a sleeping computer or a background tab whose timers were held back is signed out as
//   soon as it wakes if the time ran out meanwhile (no warning then). A reload keeps the clock: loading a page isn't
//   activity by itself.
// - While the warning shows, only Continue Session (or Sign out now) answers it; moving the mouse doesn't.
// - The server hears about activity at most every 15 seconds across all tabs (REPORT_EVERY_MS), and at once on
//   Continue Session. It ends a session with none reported for the idle time + the warning + 30 seconds (31:30): the
//   15 s a last activity can wait for its report, and 15 s for a report to arrive (backend/app/sessions.py). So a
//   closed or sleeping browser, or a copied token, is signed out there too, at most 30 s after this browser would.

export const IDLE_DEFAULTS = { idle_minutes: 30, warning_seconds: 60 };
export const ACTIVITY_KEY = "crm-last-activity";
export const REPORTED_KEY = "crm-activity-reported";
export const REPORT_EVERY_MS = 15000; // backend/app/sessions.py REPORT_EVERY_SECONDS
export const ACTIVITY_EVENTS = ["pointerdown", "keydown", "wheel", "touchstart", "mousemove"];

// Whether a DOM event is the person's own activity. `last` is where the pointer was at the previous mousemove (null
// before the first): returns { counts, last }.
export function personActivity(event, last = null) {
  if (event.isTrusted === false) return { counts: false, last }; // made by a script
  if (event.type !== "mousemove") return { counts: true, last };
  const point = `${event.screenX},${event.screenY}`;
  return { counts: last !== null && point !== last, last: point }; // only a pointer that really moved
}

const minutesText = (minutes) => `${minutes} minute${minutes === 1 ? "" : "s"}`;

// The setting in milliseconds; idleMs 0 = no automatic sign-out
export function idlePolicy(policy) {
  const minutes = Number(policy?.idle_minutes ?? IDLE_DEFAULTS.idle_minutes);
  const seconds = Number(policy?.warning_seconds ?? IDLE_DEFAULTS.warning_seconds);
  return {
    idleMs: Number.isFinite(minutes) && minutes > 0 ? minutes * 60000 : 0,
    warningMs: (Number.isFinite(seconds) && seconds > 0 ? seconds : IDLE_DEFAULTS.warning_seconds) * 1000,
  };
}

// Where the person is at `now`, from their last activity: "active", "warning" (with the seconds left) or "expired"
export function idleState(now, lastActivity, policy) {
  const { idleMs, warningMs } = idlePolicy(policy);
  if (!idleMs) return { phase: "active", warnAt: Infinity, signOutAt: Infinity, secondsLeft: null };
  const warnAt = lastActivity + idleMs;
  const signOutAt = warnAt + warningMs;
  if (now >= signOutAt) return { phase: "expired", warnAt, signOutAt, secondsLeft: 0 };
  if (now >= warnAt) return { phase: "warning", warnAt, signOutAt, secondsLeft: Math.ceil((signOutAt - now) / 1000) };
  return { phase: "active", warnAt, signOutAt, secondsLeft: null };
}

// 0:59, 1:00
export const countdownText = (seconds) => `${Math.floor(seconds / 60)}:${String(Math.max(0, seconds) % 60).padStart(2, "0")}`;

function readTime(storage, key) {
  try {
    const value = Number(storage?.getItem(key));
    return Number.isFinite(value) && value > 0 ? value : null;
  } catch {
    return null; // storage blocked: this tab keeps its own clock
  }
}
function writeTime(storage, key, value) {
  try {
    storage?.setItem(key, String(value));
  } catch {
    /* storage blocked: this tab only */
  }
}

// the last activity this browser saw (any tab), or null
export const lastActivityTime = (storage) => readTime(storage, ACTIVITY_KEY);

// what the sign-in page says after the automatic sign-out
export const idleNotice = (policy) =>
  `You were signed out after ${minutesText(idlePolicy(policy).idleMs / 60000 || IDLE_DEFAULTS.idle_minutes)} without activity. Sign in to continue where you left off.`;
export const idleWarningText = (minutes) =>
  `For your security, SalesTrack signs you out after ${minutesText(minutes)} without activity. Select Continue Session to stay signed in.`;

// A new sign-in starts the clock (and the next activity is reported at once); a sign-out clears it
export function startActivityClock(storage, at = Date.now()) {
  writeTime(storage, ACTIVITY_KEY, at);
  try {
    storage?.removeItem(REPORTED_KEY);
  } catch {
    /* ignore */
  }
}
export function clearActivityClock(storage) {
  try {
    storage?.removeItem(ACTIVITY_KEY);
    storage?.removeItem(REPORTED_KEY);
  } catch {
    /* ignore */
  }
}

// The timer for one tab. The clock, storage and timers are passed in, so tests run it on a controlled clock.
// onChange(state) on every change of phase and every second of the countdown; onExpire() once, when time is up.
export function createIdleTracker({
  policy,
  storage,
  now = () => Date.now(),
  setTimer = (fn, ms) => setTimeout(fn, ms),
  clearTimer = (id) => clearTimeout(id),
  report = () => {},
  onChange = () => {},
  onExpire = () => {},
}) {
  let timer = null;
  let stopped = false;
  let phase = null;
  let own = readTime(storage, ACTIVITY_KEY) ?? now(); // no stored clock (storage blocked): from this page's start
  const last = () => Math.max(readTime(storage, ACTIVITY_KEY) ?? 0, own);

  const schedule = (state) => {
    clearTimer(timer);
    timer = null;
    // a second at a time during the countdown; otherwise wake up when the warning is due (activity elsewhere is
    // picked up then: the clock is read again)
    const at = state.phase === "warning" ? Math.min(state.signOutAt, now() + 1000) : state.warnAt;
    if (at !== Infinity) timer = setTimer(check, Math.max(0, at - now()));
  };

  function check() {
    if (stopped) return;
    const state = idleState(now(), last(), policy);
    if (state.phase !== phase || state.phase === "warning") {
      phase = state.phase;
      onChange(state);
    }
    if (state.phase === "expired") {
      stop();
      onExpire();
      return;
    }
    schedule(state);
  }

  const sendReport = (at, force) => {
    if (!force && at - (readTime(storage, REPORTED_KEY) ?? 0) < REPORT_EVERY_MS) return;
    writeTime(storage, REPORTED_KEY, at);
    report();
  };

  // the person did something (ACTIVITY_EVENTS)
  const activity = () => {
    if (stopped || phase !== "active") return; // the warning is answered only by Continue Session
    const at = now();
    if (idleState(at, last(), policy).phase !== "active") return check(); // woke up after the time ran out
    if (at - own < 1000) return; // at most one write a second (mousemove)
    own = at;
    writeTime(storage, ACTIVITY_KEY, at);
    sendReport(at, false);
  };

  const continueSession = () => {
    if (stopped) return;
    const at = now();
    if (idleState(at, last(), policy).phase === "expired") return check(); // too late: signed out
    own = at;
    writeTime(storage, ACTIVITY_KEY, at);
    sendReport(at, true);
    check();
  };

  function stop() {
    stopped = true;
    clearTimer(timer);
    timer = null;
  }

  return { start: check, check, activity, continueSession, stop, lastActivity: last };
}
