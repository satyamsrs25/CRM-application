// The Activity Log page (ActivityLogPage.jsx, activityLog.js): who sees it, how times are shown, the filters, and its
// place in the navigation. All data is made up.
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { activityParams, activityZone, canSeeActivityLog, formatActivityTime, hasFilters, NO_FILTERS } from "./activityLog.js";

const IST = { label: "IST", name: "Asia/Kolkata" };
const person = (role, permissions = []) => ({ role, permissions });

test("only the Admin and Managers with team rights see the Activity Log; never a Salesperson", () => {
  assert.equal(canSeeActivityLog(person("Admin")), true);
  assert.equal(canSeeActivityLog(person("Manager", ["manage_team"])), true);
  assert.equal(canSeeActivityLog(person("Manager", ["view_team_records"])), true);
  assert.equal(canSeeActivityLog(person("Manager", [])), false);
  // a Salesperson is refused even with team visibility or user management (the API refuses too)
  assert.equal(canSeeActivityLog(person("Salesperson", ["view_team_records", "manage_team", "manage_users"])), false);
  assert.equal(canSeeActivityLog(null), false);
});

test("one instant follows each viewer's time zone, including daylight saving", () => {
  // 13:31 in New York on 2 Dec is 00:01 on 3 Dec in India
  assert.equal(formatActivityTime("2026-12-02T13:31:07-05:00", IST), "Dec 3, 2026, 12:01 AM");
  assert.equal(formatActivityTime("2026-12-02T13:29:00-05:00", IST), "Dec 2, 2026, 11:59 PM");
  // an older answer with microseconds and an offset still reads; nothing readable shows a dash, not "Invalid Date"
  assert.equal(formatActivityTime("2026-12-03T00:45:34.285938-05:00", IST), "Dec 3, 2026, 11:15 AM");
  assert.equal(formatActivityTime("", IST), "—");
  assert.equal(formatActivityTime("not a date", IST), "—");
  const winter = "2026-12-02T18:31:07Z";
  assert.equal(formatActivityTime(winter, { name: "America/New_York" }), "Dec 2, 2026, 1:31 PM");
  assert.equal(formatActivityTime(winter, { name: "America/Los_Angeles" }), "Dec 2, 2026, 10:31 AM");
  assert.equal(formatActivityTime(winter, { name: "Europe/London" }), "Dec 2, 2026, 6:31 PM");
  const summer = "2026-07-02T18:31:07Z";
  assert.equal(formatActivityTime(summer, { name: "America/New_York" }), "Jul 2, 2026, 2:31 PM");
  assert.equal(formatActivityTime(summer, { name: "Europe/London" }), "Jul 2, 2026, 7:31 PM");
  assert.equal(activityZone().name, Intl.DateTimeFormat().resolvedOptions().timeZone);
});

test("a device whose time zone can't be read falls back to UTC instead of an unknown name", () => {
  const original = Intl.DateTimeFormat;
  try {
    for (const reported of ["Etc/Unknown", undefined, ""]) {
      Intl.DateTimeFormat = function () {
        return { resolvedOptions: () => ({ timeZone: reported }) };
      };
      assert.deepEqual(activityZone(), { name: "UTC", label: "UTC" });
    }
    Intl.DateTimeFormat = function () {
      return { resolvedOptions: () => ({ timeZone: "Asia/Calcutta" }) }; // Chrome's name for India is sent as is
    };
    assert.deepEqual(activityZone(), { name: "Asia/Calcutta", label: "Asia/Calcutta" });
  } finally {
    Intl.DateTimeFormat = original;
  }
});

test("Clear filters empties every filter, and empty ones are left out of the request", () => {
  assert.equal(hasFilters(NO_FILTERS), false);
  assert.equal(hasFilters({ ...NO_FILTERS, person: "0" }), true); // System
  assert.deepEqual(activityParams({ ...NO_FILTERS, category: "leads", from: "2026-12-01" }, "maya", 2, 25, IST), {
    category: "leads", actor_id: "", action: "", date_from: "2026-12-01", date_to: "", q: "maya", page: 2, page_size: 25, timezone: "Asia/Kolkata",
  });
});

test("the Activity Log is its own page below Manage Access, and old addresses lead to it", () => {
  const header = readFileSync(new URL("./Header.jsx", import.meta.url), "utf8");
  const nav = header.slice(header.indexOf("export function Sidebar"));
  assert.ok(nav.indexOf('"Manage Access", "/users"') < nav.indexOf('"Activity Log", "/activity-log"'));
  assert.match(nav, /canSeeActivityLog\(user\) \? \[\["activity-log"/);
  const app = readFileSync(new URL("./App.jsx", import.meta.url), "utf8");
  assert.match(app, /section === "activity-log" && canSeeActivityLog\(user\)/);
  assert.match(app, /OLD_ACTIVITY_ROUTES\.includes\(section\)\) window\.location\.replace\(`#\$\{ACTIVITY_LOG_PATH\}`\)/);
  const users = readFileSync(new URL("./UsersPage.jsx", import.meta.url), "utf8");
  assert.doesNotMatch(users, /ActivityTab|#\/team-activity|"Activity Log", "#\/activity"/);
  const page = readFileSync(new URL("./ActivityLogPage.jsx", import.meta.url), "utf8");
  assert.match(page, /Date &amp; time \(\{zone\.label\}\)/); // the column says which zone
  assert.doesNotMatch(page, /setInterval/); // no timer: reading never keeps a session awake
  assert.doesNotMatch(page, /reportActivity/);
});

test("an entry's details show one fact per line", async () => {
  const { detailLines } = await import("./activityLog.js");
  assert.deepEqual(detailLines("Account: Umbrella Labs (existing account) • Contact: Priya Test (existing contact)"), [
    "Account: Umbrella Labs (existing account)",
    "Contact: Priya Test (existing contact)",
  ]);
  assert.deepEqual(detailLines("Assigned to: Administrator • Due: 06 Dec 2026\nNote: call back"), [
    "Assigned to: Administrator",
    "Due: 06 Dec 2026",
    "Note: call back",
  ]);
  assert.deepEqual(detailLines(""), []);
  assert.deepEqual(detailLines(null), []);
});
