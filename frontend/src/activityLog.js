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

// Use a region's full IANA name: the US has several zones, and offsets change with daylight saving. Chrome may report an
// older name (Asia/Calcutta for India); the API knows those too. "Etc/Unknown": the device's zone couldn't be read.
export function activityZone() {
  try {
    const name = Intl.DateTimeFormat().resolvedOptions().timeZone;
    if (!name || name === "Etc/Unknown") return { name: "UTC", label: "UTC" };
    return { name, label: name };
  } catch {
    return { name: "UTC", label: "UTC" };
  }
}

// "at" carries the server's offset: the same instant, displayed on the viewer's local clock.
export function formatActivityTime(at, zone = activityZone()) {
  const when = at ? new Date(at) : null;
  if (!when || Number.isNaN(when.getTime())) return "—";
  try {
    return new Intl.DateTimeFormat("en-US", {
      timeZone: zone?.name || "UTC",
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
export function activityParams(filters, search, page, size, zone = activityZone()) {
  return {
    category: filters.category,
    actor_id: filters.person,
    action: filters.action,
    date_from: filters.from,
    date_to: filters.to,
    q: search,
    page,
    page_size: size,
    timezone: zone.name,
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
