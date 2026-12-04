// The Activity Log page's plain rules (no React here, so the node test runner checks them directly).
import { can } from "./permissions.js";

// Who sees the page and its link (the API checks the same, GET /api/activity): the Admin, and Managers who may manage
// their team or see team records (or were given Manage users). Never a Salesperson, whatever their permissions.
export const canSeeActivityLog = (user) =>
  !!user &&
  (user.role === "Admin" ||
    (user.role === "Manager" && (can(user, "manage_users") || can(user, "manage_team") || can(user, "view_team_records"))));

// Older addresses of the log (it was a tab of Manage Access): kept working by sending them here
export const ACTIVITY_LOG_PATH = "/activity-log";
export const OLD_ACTIVITY_ROUTES = ["activity", "team-activity"];

// A line's time, in the zone the API names (the business time zone, IST), the same for every viewer. "at" carries the
// server's UTC offset, so it is one moment wherever the browser is. Unreadable: "—" instead of "Invalid Date".
export function formatActivityTime(at, zone = { name: "Asia/Kolkata" }) {
  const when = at ? new Date(at) : null;
  if (!when || Number.isNaN(when.getTime())) return "—";
  try {
    return new Intl.DateTimeFormat("en-US", {
      timeZone: zone?.name || "Asia/Kolkata",
      year: "numeric",
      month: "short",
      day: "numeric",
      hour: "numeric",
      minute: "2-digit",
    }).format(when);
  } catch {
    return when.toISOString().slice(0, 16).replace("T", " ") + " UTC";
  }
}

// The filters, empty: Clear filters puts every one back (and the list goes back to page 1)
export const NO_FILTERS = { category: "", person: "", action: "", from: "", to: "", query: "" };
export const hasFilters = (filters) => Object.entries(filters).some(([, value]) => value !== "");

// The API's query for the filters (empty ones left out; "0" = System in Done by)
export function activityParams(filters, search, page, size) {
  return {
    category: filters.category,
    actor_id: filters.person,
    action: filters.action,
    date_from: filters.from,
    date_to: filters.to,
    q: search,
    page,
    page_size: size,
  };
}

// An entry's Details as separate lines: "Account: Acme (existing account) • Contact: Ravi" is two lines. Line breaks
// already in the text are kept; empty parts are dropped.
export function detailLines(details) {
  if (!details) return [];
  return String(details)
    .split(/\s+•\s+|\n/)
    .map((part) => part.trim())
    .filter(Boolean);
}
