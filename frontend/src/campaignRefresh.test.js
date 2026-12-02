// A campaign page that refreshes itself (campaignTracking.js createCampaignRefresher, used by CampaignsPage.jsx
// CampaignDetail): a controlled clock and a pretend server, nothing waits for real time.
import test from "node:test";
import assert from "node:assert/strict";
import { campaignRefreshPlan, createCampaignRefresher, MAX_REFRESH_MS, REQUEST_TIMEOUT_MS } from "./campaignTracking.js";

const flush = () => new Promise((resolve) => setImmediate(resolve));

function clock() {
  let now = 0;
  let timers = [];
  let next = 1;
  return {
    now: () => now,
    setTimer: (fn, ms) => {
      const id = next++;
      timers.push({ id, at: now + ms, fn });
      return id;
    },
    clearTimer: (id) => (timers = timers.filter((t) => t.id !== id)),
    pending: () => timers.length,
    async advance(ms) {
      const end = now + ms;
      for (;;) {
        await flush();
        const due = timers.filter((t) => t.at <= end).sort((a, b) => a.at - b.at)[0];
        if (!due) break;
        timers = timers.filter((t) => t !== due);
        now = due.at;
        due.fn();
      }
      now = end;
      await flush();
    },
  };
}

// a completed campaign with tracked emails out and no signals yet; the Admin's switch; requests can be held
function server(c, { status = "Completed", allowed = true, trackedOut = true } = {}) {
  const s = {
    status,
    allowed,
    fail: false,
    hold: false,
    campaign: [], // times the campaign was asked for
    setting: [], // times the tracking setting was asked for
    open: 0,
    most: 0,
    released: [],
    signals: [],
  };
  const answer = (signal, value) => {
    s.open += 1;
    s.most = Math.max(s.most, s.open);
    s.signals.push(signal);
    return new Promise((resolve, reject) => {
      const done = () => {
        s.open -= 1;
        if (s.fail) reject(new Error("The backend took too long to respond. Try again."));
        else resolve(value());
      };
      signal.addEventListener("abort", () => (s.open -= 1, reject(Object.assign(new Error("aborted"), { name: "AbortError" }))));
      if (s.hold) s.released.push(done);
      else done();
    });
  };
  s.loadCampaign = (signal) => {
    s.campaign.push(c.now());
    return answer(signal, () => ({
      status: s.status,
      tracking: { allowed_now: s.allowed, track_opens: true, track_clicks: true, sent_with_open_tracking: trackedOut ? 3 : 0,
        sent_with_click_tracking: trackedOut ? 3 : 0, open_signals: 0, click_signals: 0 },
    }));
  };
  s.loadSetting = (signal) => {
    s.setting.push(c.now());
    return answer(signal, () => ({ enabled: s.allowed }));
  };
  return s;
}

function refresher(c, s, extra = {}) {
  const seen = { campaigns: 0, errors: [] };
  const r = createCampaignRefresher({
    loadCampaign: s.loadCampaign,
    loadSetting: s.loadSetting,
    onCampaign: () => seen.campaigns++,
    onError: (err, latest) => seen.errors.push([err.message, !!latest]),
    setTimer: c.setTimer,
    clearTimer: c.clearTimer,
    ...extra,
  });
  return { r, seen };
}

test("Refresh: a Completed campaign with tracked emails out and no signals yet keeps refreshing every 30 s", async () => {
  const c = clock();
  const s = server(c);
  const { r, seen } = refresher(c, s);
  r.start();
  await c.advance(95000);
  assert.deepEqual(s.campaign, [0, 30000, 60000, 90000]);
  assert.equal(seen.campaigns, 4);
  assert.deepEqual(s.setting, []);
  assert.equal(s.most, 1); // never two requests at once
  r.stop();
});

test("Refresh: tracking turned off stops asking for the campaign; turned back on, the open page resumes by itself", async () => {
  const c = clock();
  const s = server(c);
  const { r } = refresher(c, s);
  r.start();
  await c.advance(10000);
  s.allowed = false; // the Admin turns tracking off: nothing is collected from now on
  await c.advance(20000); // the 30 s refresh sees it
  assert.deepEqual(s.campaign, [0, 30000]);
  await c.advance(5 * 60000);
  assert.deepEqual(s.campaign, [0, 30000]); // no more campaign requests while it's off
  assert.deepEqual(s.setting, [90000, 150000, 210000, 270000, 330000]); // only the small setting, once a minute
  s.allowed = true; // turned back on (by the Admin, anywhere): no navigation or reload here
  await c.advance(60000);
  assert.deepEqual(s.setting.at(-1), 390000);
  assert.deepEqual(s.campaign.slice(2), [390000]); // the campaign at once
  await c.advance(60000);
  assert.deepEqual(s.campaign.slice(2), [390000, 420000, 450000]); // and every 30 s again
  assert.equal(s.most, 1);
  r.stop();
});

test("Refresh: one request at a time, also when the server is slow, and a request that hangs gives up after 15 s", async () => {
  const c = clock();
  const s = server(c);
  const { r, seen } = refresher(c, s);
  r.start();
  await c.advance(30000); // the second request starts...
  s.hold = true;
  await c.advance(30000);
  s.hold = true;
  assert.equal(s.campaign.length, 3);
  // ...the third is held: nothing else starts while it's open (the timeout aborts it after 15 s)
  await c.advance(REQUEST_TIMEOUT_MS - 1);
  assert.equal(s.campaign.length, 3);
  assert.equal(s.open, 1);
  await c.advance(1);
  assert.equal(s.signals.at(-1).aborted, true);
  assert.equal(s.open, 0);
  assert.deepEqual(seen.errors.at(-1), ["aborted", true]); // a refresh problem, the page keeps what it has
  s.hold = false;
  await c.advance(60000); // after a failure the wait doubles (60 s)
  assert.deepEqual(s.campaign.slice(3), [60000 + REQUEST_TIMEOUT_MS + 60000]);
  assert.equal(s.most, 1);
  r.stop();
});

test("Refresh: failures back off up to 2 minutes; a hidden page waits and catches up when shown", async () => {
  const c = clock();
  const s = server(c);
  let hidden = false;
  const { r, seen } = refresher(c, s, { isHidden: () => hidden });
  r.start();
  s.fail = true;
  await c.advance(30000 + 60000 + 120000 + 120000);
  assert.deepEqual(s.campaign, [0, 30000, 90000, 210000, 330000]); // 30 s, then 60, 120, 120 (the most)
  assert.equal(MAX_REFRESH_MS, 120000);
  assert.ok(seen.errors.every(([, kept]) => kept)); // the page keeps the last campaign it had
  s.fail = false;
  await c.advance(120000);
  hidden = true;
  r.visibility(); // the tab goes to the background
  await c.advance(10 * 60000);
  const asked = s.campaign.length;
  assert.equal(c.pending(), 0); // nothing planned while hidden
  hidden = false;
  r.visibility(); // shown again: at once
  await c.advance(0);
  assert.equal(s.campaign.length, asked + 1);
  await c.advance(30000);
  assert.equal(s.campaign.length, asked + 2);
  r.stop();
});

test("Refresh: leaving the page (or another filter or page) cancels the request in flight and asks nothing more", async () => {
  const c = clock();
  const s = server(c);
  const { r } = refresher(c, s);
  r.start();
  await c.advance(30000);
  s.hold = true;
  await c.advance(30000);
  assert.equal(s.open, 1);
  r.stop();
  await flush();
  assert.equal(s.signals.at(-1).aborted, true);
  assert.equal(s.open, 0);
  await c.advance(10 * 60000);
  assert.equal(s.campaign.length, 3);
  assert.equal(c.pending(), 0);
});

test("Refresh: nothing that can change, nothing asked; sending refreshes every 10 s", async () => {
  const c = clock();
  const quiet = server(c, { trackedOut: false });
  const a = refresher(c, quiet);
  a.r.start();
  await c.advance(10 * 60000);
  assert.deepEqual(quiet.campaign, [0]);
  assert.deepEqual(quiet.setting, []);
  a.r.stop();
  const d = clock();
  const sending = server(d, { status: "Sending", allowed: false, trackedOut: false });
  const b = refresher(d, sending);
  b.r.start();
  await d.advance(25000);
  assert.deepEqual(sending.campaign, [0, 10000, 20000]);
  sending.status = "Completed"; // done, no tracked emails: it stops
  await d.advance(60000);
  assert.deepEqual(sending.campaign, [0, 10000, 20000, 30000]);
  b.r.stop();
  // the plan, for the record
  const tracked = { allowed_now: true, track_opens: true, track_clicks: false, sent_with_open_tracking: 2, sent_with_click_tracking: 0, open_signals: 0 };
  assert.deepEqual(campaignRefreshPlan({ status: "Completed", tracking: tracked }), { kind: "campaign", ms: 30000 });
  assert.deepEqual(campaignRefreshPlan({ status: "Completed", tracking: { ...tracked, allowed_now: false } }), { kind: "setting", ms: 60000 });
  assert.deepEqual(campaignRefreshPlan({ status: "Sending", tracking: { ...tracked, allowed_now: false } }), { kind: "campaign", ms: 10000 });
  assert.equal(campaignRefreshPlan({ status: "Completed", tracking: null }), null);
});
