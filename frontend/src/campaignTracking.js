// Campaign open and click tracking, as the pages show it (backend/app/tracking.py). Signals, not proof: an open signal
// means the email's tracking image was loaded, a click signal that a tracked link was requested. Mail apps, privacy
// features and security scanners do both on their own, some apps never load images, and a forwarded email records its
// new reader's activity against the original recipient. Engagement is kept apart from sending (a signal never means
// "Delivered"), and no signal is "No open detected", never "Unread".

// What the Admin's settings and every report say, in the same words
export const TRACKING_FACTS = [
  "Only campaigns that ask for it are tracked (Track opens / Track clicks on New Campaign). Existing campaigns aren't changed.",
  "An open signal means the email's tracking image was loaded; a click signal means a tracked link was requested. Mail apps, privacy features and security scanners can do this on their own, and some apps never load images: signals don't prove anyone read the email.",
  "A forwarded email records its new reader's activity against the original recipient.",
  "Signals never change a lead (owner, priority or follow-ups) and never count as delivery.",
];

// "33.3%" for a rate the server gave, "—" when nothing was sent with that tracking (never a division by zero)
export const rateText = (pct) => (pct == null ? "—" : `${pct}%`);

// One recipient's opens or clicks: not tracked (the email didn't carry it), none detected, or the signals so far
export function signalText(tracked, count, kind = "open") {
  if (!tracked) return { text: "Not tracked", tone: "muted" };
  if (!count) return { text: kind === "open" ? "No open detected" : "No click detected", tone: "muted" };
  return { text: `${count} ${kind} signal${count === 1 ? "" : "s"}`, tone: "on" };
}

// What an open campaign page does next (CampaignsPage.jsx CampaignDetail, through createCampaignRefresher):
// - { kind: "campaign", ms: 10 s } while it's sending or scheduled (progress);
// - { kind: "campaign", ms: 30 s } once tracked emails are out and the Admin's tracking is on: new open / click signals
//   can come, also after it's Completed and also when none have come yet;
// - { kind: "setting", ms: 60 s } when tracked emails are out but tracking is turned off: nothing is collected, so the
//   campaign isn't asked for again; only the small tracking setting is, so the page picks tracking up again by itself;
// - null when nothing on it can change (no tracked emails out, nothing sending).
// After failed requests the wait doubles, up to 2 minutes.
export const SENDING_REFRESH_MS = 10000;
export const SIGNALS_REFRESH_MS = 30000;
export const TRACKING_CHECK_MS = 60000;
export const MAX_REFRESH_MS = 120000;
export const REQUEST_TIMEOUT_MS = 15000;
export function campaignRefreshPlan(c, failures = 0) {
  if (!c) return null;
  const t = c.tracking;
  const trackedOut = !!t && ((t.track_opens && t.sent_with_open_tracking > 0) || (t.track_clicks && t.sent_with_click_tracking > 0));
  const next = ["Sending", "Scheduled"].includes(c.status)
    ? { kind: "campaign", ms: SENDING_REFRESH_MS }
    : trackedOut && t.allowed_now
      ? { kind: "campaign", ms: SIGNALS_REFRESH_MS }
      : trackedOut
        ? { kind: "setting", ms: TRACKING_CHECK_MS }
        : null;
  return next && { ...next, ms: Math.min(next.ms * 2 ** Math.max(0, failures), MAX_REFRESH_MS) };
}
// how often the campaign itself is refreshed (null: it isn't)
export function campaignRefreshMs(c, failures = 0) {
  const next = campaignRefreshPlan(c, failures);
  return next?.kind === "campaign" ? next.ms : null;
}

// The refresher for one open campaign page: loads the campaign now, then follows campaignRefreshPlan. One request at a
// time (the next is planned only once the last has answered or failed, and each gives up after 15 s); nothing while
// the page is hidden, catching up at once when it's shown again (visibility()); stop() on leaving the page or choosing
// another filter or page cancels the timer and the request in flight. The timers are passed in for tests.
export function createCampaignRefresher({
  loadCampaign,
  loadSetting,
  onCampaign = () => {},
  onError = () => {},
  isHidden = () => false,
  setTimer = (fn, ms) => setTimeout(fn, ms),
  clearTimer = (id) => clearTimeout(id),
}) {
  let stopped = false;
  let timer = null;
  let inFlight = null;
  let failures = 0;
  let latest = null;

  const request = async (load) => {
    const controller = new AbortController();
    const timeout = setTimer(() => controller.abort(), REQUEST_TIMEOUT_MS);
    inFlight = controller;
    try {
      return await load(controller.signal);
    } finally {
      clearTimer(timeout);
      inFlight = null;
    }
  };

  async function refreshCampaign() {
    timer = null;
    if (stopped || inFlight) return;
    try {
      const c = await request(loadCampaign);
      if (stopped) return;
      latest = c;
      failures = 0;
      onCampaign(c);
    } catch (err) {
      if (stopped) return;
      failures += 1;
      onError(err, latest);
    }
    plan();
  }

  async function checkSetting() {
    timer = null;
    if (stopped || inFlight) return;
    let on = false;
    try {
      on = !!(await request(loadSetting))?.enabled;
      if (stopped) return;
      failures = 0;
    } catch {
      if (stopped) return;
      failures += 1;
    }
    if (on) return refreshCampaign(); // tracking is back on: the campaign at once, then every 30 s
    plan();
  }

  function plan() {
    if (stopped || timer || inFlight || isHidden()) return;
    const next = campaignRefreshPlan(latest, failures);
    if (next) timer = setTimer(next.kind === "campaign" ? refreshCampaign : checkSetting, next.ms);
  }

  return {
    start: () => refreshCampaign(),
    visibility() {
      if (stopped) return;
      if (isHidden()) {
        clearTimer(timer);
        timer = null;
      } else if (!timer && !inFlight) {
        const next = campaignRefreshPlan(latest, failures);
        if (next) (next.kind === "campaign" ? refreshCampaign : checkSetting)(); // back on the page: catch up now
      }
    },
    stop() {
      stopped = true;
      clearTimer(timer);
      timer = null;
      inFlight?.abort();
    },
  };
}

// The settings address check: tracking addresses must open from the recipient's own computer
export const reachNote = (settings) =>
  !settings
    ? ""
    : !settings.public_https
      ? `Tracking addresses point to ${settings.tracking_base}, which only works on this computer or network. ` +
        "People outside can't load the image or follow tracked links through it: production needs a public https " +
        "address (PUBLIC_URL)."
      : `Tracking addresses point to ${settings.tracking_base}. It looks public, but SalesTrack can't test from here ` +
        "that people outside your network can open it: check one tracked link from a phone off your network first.";
