import { fromBusinessInput } from "./businessTime.js";
import { transferRequestQuery } from "./transferRequestRules.js";
// The React dev server proxies /api to the locally configured backend.
const BASE = (import.meta.env?.VITE_API_BASE_URL || "/api").replace(/\/$/, "");

// Login token from POST /auth/login, sent on every request. A 401 means the login ended (expired, signed out
// elsewhere, signed out after inactivity, password changed, user deactivated): the app goes back to the login page,
// with the API's reason when it gave one.
let token = "";
export const setToken = (value) => {
  token = value || "";
};
const authHeaders = () => (token ? { Authorization: `Bearer ${token}` } : {});

// A request that got no answer, or a server error (5xx), is written to the browser console only (never sent anywhere):
// the method, the path without its query string or tokens, the status and the API's request ID (the X-Request-ID
// header), which is also on the API's own log line for it (docs/logging.md). 4xx answers are normal outcomes the screen
// already shows, so they are not logged.
export function consolePath(path) {
  return String(path)
    .split(/[?#]/)[0]
    .replace(/\/(password-link|set-password|t\/[oc])\/.*/, "/$1/[redacted]");
}
export function logFailure(method, path, response, error) {
  if (response && response.status < 500) return;
  const reference = response?.headers?.get?.("X-Request-ID");
  console.error(
    `API request failed: ${method} ${consolePath(path)}`,
    response ? `status ${response.status}` : `no answer (${error?.name || "network error"})`,
    reference ? `reference ${reference}` : "",
  );
}
function checkLogin(response, detail) {
  if (response.status === 401 && token)
    window.dispatchEvent(new CustomEvent("crm-logout", { detail: typeof detail === "string" ? detail : "" }));
}

export async function apiRequest(path, { method = "GET", body, signal } = {}) {
  let response;
  try {
    response = await fetch(`${BASE}${path}`, {
      method,
      headers: { "Content-Type": "application/json", ...authHeaders() },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: signal || AbortSignal.timeout(15000),
    });
  } catch (error) {
    if (error.name !== "AbortError") logFailure(method, path, null, error); // a closed screen's request isn't a failure
    // no answer at all (offline, refused, timed out): "unreachable", never mistaken for an access problem
    throw Object.assign(
      new Error(
        error.name === "TimeoutError"
          ? "The backend took too long to respond. Try again."
          : "Cannot reach the backend. Check that it is running and try again.",
      ),
      { unreachable: true },
    );
  }
  const result = await response.json().catch(() => null);
  checkLogin(response, result?.detail);
  if (!response.ok) {
    logFailure(method, path, response);
    const detail = result?.detail;
    // a gateway in front of the API answered for it (502/503/504 without the API's own message): the API is
    // unreachable. The API's own 502/503 (an AI or mail service it calls) keep their message and aren't "unreachable".
    const gateway = [502, 503, 504].includes(response.status) && detail === undefined;
    const message = gateway
      ? `Cannot reach the backend (the server answered ${response.status}). Try again in a moment.`
      : Array.isArray(detail)
      ? detail
          .map(
            (item) =>
              `${item.loc.filter((part) => part !== "body").join(".")}: ${item.msg}`,
          )
          .join("; ")
      : typeof detail === "string"
        ? detail
        : "The backend could not complete this request.";
    // the API's field errors stay with the error, so a form can show each under its field (domain.leadServerProblems)
    throw Object.assign(new Error(message), {
      status: response.status,
      details: Array.isArray(detail) ? detail : null,
      unreachable: gateway,
    });
  }
  // an answer that isn't the API's (e.g. a web page served instead of it): the API wasn't reached
  if (response.status === 204) return null; // "No Content": done, nothing to read (e.g. a delete)
  if (result === null)
    throw Object.assign(new Error("The backend returned an unexpected response."), { unreachable: true });
  return result;
}

const optional = (value) =>
  value === "" || value === undefined ? null : value;
const numeric = (value) =>
  value === "" || value == null ? null : Number(value);
export function leadPayload(values, editing = false) {
  const payload = {
    salutation: optional(values.salutation),
    first_name: optional(values.first_name?.trim()),
    last_name: (values.last_name || "").trim(), // optional: "" = no last name
    company: values.company.trim(),
    title: optional(values.title),
    industry: optional(values.industry),
    email: optional(values.email),
    phone: optional(values.phone),
    linkedin_url: optional(values.linkedin_url?.trim()),
    company_website: optional(values.company_website?.trim()),
    company_linkedin_url: optional(values.company_linkedin_url?.trim()),
    annual_revenue: numeric(values.annual_revenue),
    currency: values.currency || "USD",
    employees: numeric(values.employees),
    location: optional(values.location?.trim()),
    source: values.source || "Other",
    // what an Other source is; any other source keeps no description
    source_detail: (values.source || "Other") === "Other" ? optional(values.source_detail?.trim()) : null,
    owner_id: numeric(values.owner_id),
  };
  if (editing) payload.demo_date = fromBusinessInput(optional(values.demo_date)); // typed in IST, sent with its offset
  // Region (PhoneField's hidden input): the country chosen beside the phone, saved with the lead; the number is checked
  // for it. Sent only once chosen (or a number was entered for it): an untouched default never becomes a Region, and an
  // edit that leaves it alone keeps the saved one.
  if (values.region) payload.phone_country = values.region;
  if (values.confirm_email_domain === "1") payload.confirm_email_domain = true; // checked: email domain differs from website
  if (values.confirm_shared_phone === "1") payload.confirm_shared_phone = true; // the phone is shared with other records
  return payload;
}
export function taskPayload(values, editing = false) {
  const payload = {
    title: values.title.trim(),
    description: optional(values.description),
    due_date: values.due_date,
    reminder_at: optional(values.reminder_at),
    priority: values.priority,
    owner_id: numeric(values.owner_id),
  };
  if (!editing) {
    payload.lead_id =
      values.relatedType === "leads" ? numeric(values.relatedId) : null;
    payload.opportunity_id =
      values.relatedType === "opportunities" ? numeric(values.relatedId) : null;
  }
  return payload;
}
export function opportunityPayload(values) {
  return {
    name: values.name.trim(),
    expected_value: numeric(values.expected_value),
    currency: values.currency || undefined,
    expected_close_date: optional(values.expected_close_date),
    primary_contact_id: numeric(values.primary_contact_id),
    owner_id: numeric(values.owner_id),
    // Discovery details (edited with the deal)
    ...("discovery_needs" in values
      ? {
          discovery_needs: optional(values.discovery_needs?.trim()),
          discovery_budget: optional(values.discovery_budget?.trim()),
          discovery_decision_maker: optional(values.discovery_decision_maker?.trim()),
          discovery_timeline: optional(values.discovery_timeline?.trim()),
        }
      : {}),
  };
}
const actor = (editing, actorId) =>
  actorId ? { [editing ? "changed_by_id" : "created_by_id"]: Number(actorId) } : {};

// Multipart upload (email with attachments, opportunity files); JSON errors are read like apiRequest does.
// The messages default to the email ones.
async function upload(
  path,
  formData,
  {
    failed = "The email could not be sent.",
    tooLarge = "The attachments are too large.",
    timedOut,
    timeout = 60000,
  } = {},
) {
  let response;
  try {
    response = await fetch(`${BASE}${path}`, {
      method: "POST",
      body: formData,
      headers: authHeaders(),
      signal: AbortSignal.timeout(timeout),
    });
  } catch (error) {
    logFailure("POST", path, null, error);
    throw new Error(
      error.name === "TimeoutError" && timedOut
        ? timedOut
        : "Cannot reach the backend. Check that it is running and try again.",
    );
  }
  const result = await response.json().catch(() => null);
  checkLogin(response, result?.detail);
  if (!response.ok) {
    logFailure("POST", path, response);
    const detail = result?.detail;
    throw new Error(
      typeof detail === "string"
        ? detail
        : Array.isArray(detail)
          ? detail.map((d) => `${d.loc.at(-1)}: ${d.msg}`).join("; ")
          : response.status === 413
            ? tooLarge
            : failed,
    );
  }
  return result;
}

// A stored file as a Blob, fetched with the login header (the token is never put in the address)
async function fileRequest(path) {
  let response;
  try {
    response = await fetch(`${BASE}${path}`, {
      headers: authHeaders(),
      cache: "no-store",
      signal: AbortSignal.timeout(120000),
    });
  } catch (error) {
    throw new Error(
      error.name === "TimeoutError"
        ? "The file took too long to download. Try again."
        : "Cannot reach the backend. Check that it is running and try again.",
    );
  }
  checkLogin(response);
  if (!response.ok) {
    logFailure("GET", path, response);
    const detail = (await response.json().catch(() => null))?.detail;
    throw new Error(typeof detail === "string" ? detail : "The file could not be opened.");
  }
  return response.blob();
}

// LinkedIn autofill (New Lead, and the contact forms): the backend asks Apollo. The error keeps the HTTP status, so the
// form knows whether trying again can help (503 = not set up on this server).
async function lookupProfile(linkedinUrl, path = "/leads/enrichment", extra = {}) {
  let response;
  try {
    response = await fetch(`${BASE}${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...authHeaders() },
      body: JSON.stringify({ linkedin_url: linkedinUrl, ...extra }),
      signal: AbortSignal.timeout(30000),
    });
  } catch (error) {
    throw Object.assign(
      new Error(
        error.name === "TimeoutError"
          ? "The lookup took too long. Try again."
          : "Cannot reach the backend. Check that it is running and try again.",
      ),
      { status: 0 },
    );
  }
  const result = await response.json().catch(() => null);
  checkLogin(response, result?.detail);
  if (!response.ok) {
    const detail = result?.detail;
    throw Object.assign(new Error(typeof detail === "string" ? detail : "The profile could not be looked up."), {
      status: response.status,
    });
  }
  return result;
}

// Change Stage / Mark as Won popups with files: one request, saved together or not at all.
// fields: [name, value] pairs (a name can repeat); empty values are left out.
function saveWithFiles(path, fields, files, { failed, what }) {
  const form = new FormData();
  for (const [name, value] of fields) if (value != null && value !== "") form.append(name, value);
  files.forEach((file) => form.append("files", file, file.name));
  return upload(path, form, {
    failed,
    tooLarge: "The files are too large. Each file can be up to 20 MB.",
    timedOut: `Saving took too long. Reload the page to check whether ${what} before trying again.`,
    timeout: 10 * 60 * 1000,
  });
}

export const api = {
  outreachGenerate: (body) => apiRequest("/outreach/generate", { method: "POST", body, signal: AbortSignal.timeout(210000) }),
  outreachChats: () => apiRequest("/outreach/conversations"),
  outreachChat: (id) => apiRequest(`/outreach/conversations/${id}`),
  createOutreachChat: (body) => apiRequest("/outreach/conversations", { method: "POST", body }),
  saveOutreachChat: (id, body) => apiRequest(`/outreach/conversations/${id}`, { method: "PUT", body }),
  renameOutreachChat: (id, title) => apiRequest(`/outreach/conversations/${id}`, { method: "PATCH", body: { title } }),
  deleteOutreachChat: (id) => apiRequest(`/outreach/conversations/${id}`, { method: "DELETE" }),
  // the email that fits a lead's or opportunity's stage (review it, then send it with sendEmail)
  recordDraft: (body, signal) =>
    apiRequest("/outreach/record-draft", { method: "POST", body, signal: signal || AbortSignal.timeout(210000) }),
  // the Email Campaigns template written by the Outreach Agent ({first_name} and {company} filled per recipient)
  outreachCampaignDraft: (body) => apiRequest("/outreach/campaign-draft", { method: "POST", body, signal: AbortSignal.timeout(210000) }),
  // actorId = the logged-in user, so the backend can tell an owner "assigned to you by ..."
  saveLead: (v, id, actorId) =>
    apiRequest(id ? `/leads/${id}` : "/leads", {
      method: id ? "PUT" : "POST",
      body: { ...leadPayload(v, !!id), ...actor(id, actorId) },
    }),
  saveOpportunity: (v, id, actorId) =>
    apiRequest(`/opportunities/${id}`, {
      method: "PUT",
      body: { ...opportunityPayload(v), ...actor(id, actorId) },
    }),
  saveTask: (v, id, actorId) =>
    apiRequest(id ? `/tasks/${id}` : "/tasks", {
      method: id ? "PUT" : "POST",
      body: { ...taskPayload(v, !!id), ...actor(id, actorId) },
    }),
  completeTask: (id) => apiRequest(`/tasks/${id}/complete`, { method: "PUT" }),
  // Tasks page: Mark as Done / Reassign the ticked tasks
  bulkTasks: (body) => apiRequest("/tasks/bulk", { method: "POST", body }),
  // Home > Whole team graphs
  teamCharts: (query = "") => apiRequest(`/home/team-charts${query ? `?${query}` : ""}`),
  unqualifyLead: (id, values) => apiRequest(`/leads/${id}/unqualified`, { method: "POST", body: values }),
  reopenLead: (id, values) => apiRequest(`/leads/${id}/reopen`, { method: "POST", body: values }),
  stage: (collection, id, values) =>
    apiRequest(`/${collection}/${id}/stage`, { method: "PUT", body: values }),
  lost: (collection, id, values) =>
    apiRequest(`/${collection}/${id}/lost`, { method: "POST", body: values }),
  won: (id, values) =>
    apiRequest(`/opportunities/${id}/won`, { method: "POST", body: values }),
  // New Opportunity (no lead) and the duplicate check shown before New Opportunity / Convert
  createOpportunity: (values) => apiRequest("/opportunities", { method: "POST", body: values }),
  opportunityDuplicateCheck: (params) =>
    apiRequest(`/opportunities/duplicate-check?${new URLSearchParams(Object.entries(params).filter(([, v]) => v !== "" && v != null))}`),
  convert: (id, values) =>
    apiRequest(`/leads/${id}/convert`, { method: "POST", body: values }),
  transferLead: (id, values) =>
    apiRequest(`/leads/${id}/transfer`, { method: "POST", body: values }),
  // the Unassigned Pool: give one pooled lead to a Salesperson (the Admin, or a Manager: their own team)
  assignLead: (id, values) => apiRequest(`/leads/${id}/assign`, { method: "POST", body: values }),
  // Assign for the ticked pooled leads (the Admin, or a Manager with Reassign owner): only these ids, each on its own
  bulkAssignLeads: (lead_ids, to_user_id, note) =>
    apiRequest("/leads/bulk-assign", { method: "POST", body: { lead_ids, to_user_id, note: note || null } }),
  // ask for someone else's lead (the owner, their Manager or the Admin approves)
  requestLeadTransfer: (id, reason) => apiRequest(`/leads/${id}/transfer-requests`, { method: "POST", body: { reason } }),
  leadTransferRequests: (id) => apiRequest(`/leads/${id}/transfer-requests`),
  // the Unassigned Pool: ask for the ticked leads at once (one request each; nothing is assigned)
  requestPoolLeads: (lead_ids, reason) => apiRequest("/transfer-requests/bulk", { method: "POST", body: { lead_ids, reason } }),
  transferRequests: (box = "all") => apiRequest(`/transfer-requests?box=${box}`),
  // the Transfer Requests page: one page of a box, filtered by Requested By on the server before paging
  transferRequestsPage: (params) => apiRequest(`/transfer-requests/page?${transferRequestQuery(params)}`),
  // Approve / Reject Selected (To Approve, the Admin or a Manager): only these ids, each decided on its own
  decideTransferRequests: (decision, requestIds, note) =>
    apiRequest("/transfer-requests/bulk-decision", { method: "POST", body: { decision, request_ids: requestIds, note: note || null } }),
  // Home > Analytics: each user's own charts, seen by their Manager and the Admin, and the reports sent up the line
  analyticsOptions: () => apiRequest("/analytics/options"),
  analyticsPeople: () => apiRequest("/analytics/people"),
  analyticsBoard: (userId, filters = "") => apiRequest(`/analytics/boards/${userId}${filters ? `?${filters}` : ""}`),
  previewAnalyticsChart: (chart) => apiRequest("/analytics/charts/preview", { method: "POST", body: chart }),
  saveAnalyticsChart: (chart, id) =>
    apiRequest(id ? `/analytics/charts/${id}` : "/analytics/charts", { method: id ? "PUT" : "POST", body: chart }),
  removeAnalyticsChart: (id) => apiRequest(`/analytics/charts/${id}`, { method: "DELETE" }),
  orderAnalyticsCharts: (ids) => apiRequest("/analytics/charts-order", { method: "PUT", body: { ids } }),
  addSuggestedAnalyticsCharts: () => apiRequest("/analytics/charts/suggested", { method: "POST" }),
  analyticsRecipients: () => apiRequest("/analytics/recipients"),
  sendAnalyticsReport: (body) => apiRequest("/analytics/reports", { method: "POST", body }),
  // Excel: the board (one sheet per chart), one chart of it, or a sent report
  analyticsBoardExcel: (userId, filters = "", chartId = null) =>
    api.downloadFile(`/analytics/boards/${userId}/excel?${[filters, chartId ? `chart_id=${chartId}` : ""].filter(Boolean).join("&")}`, "analytics.xlsx"),
  analyticsReportExcel: (id) => api.downloadFile(`/analytics/reports/${id}/excel`, "analytics-report.xlsx"),
  analyticsReports: (box = "received") => apiRequest(`/analytics/reports?box=${box}`),
  analyticsReport: (id) => apiRequest(`/analytics/reports/${id}`),
  reviewAnalyticsReport: (id, comment) => apiRequest(`/analytics/reports/${id}/review`, { method: "POST", body: { comment } }),
  decideTransferRequest: (id, decision, note) =>
    apiRequest(`/transfer-requests/${id}/${decision}`, { method: "POST", body: { note: note || null } }),
  cancelTransferRequest: (id) => apiRequest(`/transfer-requests/${id}/cancel`, { method: "POST" }),
  // duplicates while typing a new account or contact
  accountDuplicates: (name, website) =>
    apiRequest(`/accounts/duplicates?${new URLSearchParams({ ...(name ? { name } : {}), ...(website ? { website } : {}) })}`),
  contactDuplicates: (params) =>
    apiRequest(`/contacts/duplicates?${new URLSearchParams(Object.entries(params).filter(([, v]) => v))}`),
  cancelDemo: (id, values) =>
    apiRequest(`/leads/${id}/cancel-demo`, { method: "POST", body: values }),
  note: (collection, id, body) =>
    apiRequest("/notes", {
      method: "POST",
      body: {
        body,
        [collection === "leads" ? "lead_id" : "opportunity_id"]: Number(id),
      },
    }),
  readNotification: (id) =>
    apiRequest(`/notifications/${id}/read`, { method: "PUT" }),
  notifications: () => apiRequest("/notifications"),
  readAllNotifications: () => apiRequest("/notifications/read-all", { method: "PUT" }),
  saveAccount: (v) =>
    apiRequest("/accounts", {
      method: "POST",
      body: {
        name: v.name.trim(),
        industry: optional(v.industry),
        website: optional(v.website?.trim()), // optional; New Account has no Phone
        linkedin_url: optional(v.linkedin_url?.trim()), // the company's LinkedIn page, optional
        address: optional(v.address),
        owner_id: numeric(v.owner_id),
        // a similar account exists (TCS / Tata Consultancy Services) and the user said this is a different company
        ...(v.confirm_new_company === "1" ? { confirm_new_company: true } : {}),
      },
    }),
  saveContact: (v) =>
    apiRequest("/contacts", {
      method: "POST",
      body: {
        salutation: optional(v.salutation),
        first_name: optional(v.first_name?.trim()),
        last_name: (v.last_name || "").trim(), // optional
        job_title: optional(v.job_title),
        email: optional(v.email),
        phone: optional(v.phone?.trim()), // optional; checked for its country, saved in international format
        phone_country: v.region || null, // the Region chosen beside the phone (none: the number is checked for India)
        linkedin_url: optional(v.linkedin_url?.trim()), // the person's LinkedIn profile, optional
        account_id: Number(v.account_id),
        owner_id: numeric(v.owner_id),
      },
    }),
  login: (email, password) =>
    apiRequest("/auth/login", {
      method: "POST",
      body: { email: email.trim(), password },
    }),
  // Log Out and the automatic sign-out end the session on the server (backend/app/sessions.py); "idle" or "logout"
  logout: (reason = "logout") => apiRequest("/auth/logout", { method: "POST", body: { reason } }),
  // the person's own activity (never background refreshes), at most once a minute (idleSession.js)
  reportActivity: () => apiRequest("/auth/activity", { method: "POST", body: {} }),
  // Forgot password and the password-link page (no login needed)
  forgotPassword: (email) => apiRequest("/auth/forgot-password", { method: "POST", body: { email: email.trim() } }),
  checkPasswordLink: (token) => apiRequest(`/auth/password-link/${encodeURIComponent(token)}`),
  setPassword: (token, password) => apiRequest("/auth/set-password", { method: "POST", body: { token, password } }),
  search: (q) => apiRequest(`/search?q=${encodeURIComponent(q)}`),
  // AI Assistant (a reply can take several steps; a local Ollama model can take minutes, so it waits up to 5 minutes,
  // like the web server in front of the API: frontend/nginx.conf)
  assistantStatus: () => apiRequest("/assistant/status"),
  // a saved chat: the server keeps its history (conversation_id null = start a new chat)
  assistantChat: (conversationId, message, fileIds = []) =>
    apiRequest("/assistant/chat", {
      method: "POST",
      body: { conversation_id: conversationId, message, file_ids: fileIds },
      signal: AbortSignal.timeout(300000),
    }),
  assistantConfirm: (conversationId, confirmed) =>
    apiRequest("/assistant/confirm", {
      method: "POST",
      body: { conversation_id: conversationId, confirmed },
      signal: AbortSignal.timeout(300000),
    }),
  assistantConversations: () => apiRequest("/assistant/conversations"),
  assistantConversation: (id) => apiRequest(`/assistant/conversations/${id}`),
  renameAssistantConversation: (id, title) =>
    apiRequest(`/assistant/conversations/${id}`, { method: "PATCH", body: { title } }),
  deleteAssistantConversation: (id) => apiRequest(`/assistant/conversations/${id}`, { method: "DELETE" }),
  assistantUpload: (file, conversationId) => {
    const form = new FormData();
    form.append("file", file);
    if (conversationId) form.append("conversation_id", String(conversationId));
    return upload("/assistant/files", form, {
      failed: `"${file.name}" could not be attached.`,
      tooLarge: "Files can be up to 10 MB.",
      timedOut: "The file took too long to upload. Try again.",
      timeout: 120000,
    });
  },
  me: () => apiRequest("/auth/me"),
  // My Profile: name + which notifications also come by email
  updateProfile: (changes) => apiRequest("/auth/me", { method: "PUT", body: changes }),
  changePassword: (current_password, new_password) =>
    apiRequest("/auth/password", { method: "PUT", body: { current_password, new_password } }),
  // Admin: users
  allUsers: () => apiRequest("/users?include_inactive=true"),
  // Manage Access > People: each user's Open Leads (owned, open status), counted on the server
  openLeadCounts: () => apiRequest("/leads/open-counts"),
  createUser: (v) =>
    apiRequest("/users", {
      method: "POST",
      body: {
        full_name: v.full_name.trim(),
        email: v.email.trim(), // no password: the user gets an email with a link to set their own
        role: v.role || "Salesperson",
        ...(v.reports_to_id ? { reports_to_id: Number(v.reports_to_id) } : {}),
      },
    }),
  updateUser: (id, changes) => apiRequest(`/users/${id}`, { method: "PUT", body: changes }),
  // Reset password / Resend setup link: emails the user a one-time link (Admin, or their Manager)
  resetPassword: (id) => apiRequest(`/users/${id}/password-link`, { method: "POST" }),
  transferRecords: (id, toUserId, deactivate) =>
    apiRequest(`/users/${id}/transfer`, { method: "POST", body: { to_user_id: Number(toUserId), deactivate } }),
  emailSettings: () => apiRequest("/emails/settings"),
  emailDraftOptions: (field, id, signal) => apiRequest(`/emails/draft-options?record_field=${encodeURIComponent(field)}&record_id=${encodeURIComponent(id)}`, { signal }),
  draftEmail: (values, signal) => apiRequest("/emails/draft", { method: "POST", body: values, signal }),
  // Roles & Permissions (Admin) and team access (Manager)
  permissions: () => apiRequest("/permissions"),
  activityLog: () => apiRequest("/activity-log"),
  // Activity history with tabs, filters and pages (Admin: everything; Manager: their team)
  activity: (params) => {
    const query = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== "" && v != null)).toString();
    return apiRequest(`/activity${query ? `?${query}` : ""}`);
  },
  transferHistory: (object) => apiRequest(`/leads/transfers?object=${object}`),
  setPermission: (role, permission, allowed) =>
    apiRequest("/permissions", { method: "PUT", body: { role, permission, allowed } }),
  setTeamAccess: (userId, team_access) =>
    apiRequest(`/users/${userId}/team-access`, { method: "PUT", body: { team_access } }),
  // duplicate email check before creating a lead
  leadDuplicates: (email) => apiRequest(`/leads/duplicates?email=${encodeURIComponent(email)}`),
  // the same phone number on other leads or contacts (blocked: the same person; otherwise asked about once)
  leadPhoneMatches: (params) =>
    apiRequest(`/leads/phone-matches?${new URLSearchParams(Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== ""))}`),
  sendEmail: (formData) => upload("/emails", formData),
  deleteLead: (id) => apiRequest(`/leads/${id}`, { method: "DELETE" }),
  // Bulk actions on the leads selected in the Leads list
  bulkTransferLeads: (lead_ids, to_user_id, note) =>
    apiRequest("/leads/bulk-transfer", { method: "POST", body: { lead_ids, to_user_id, note: note || null } }),
  bulkDeleteLeads: (lead_ids) => apiRequest("/leads/bulk-delete", { method: "POST", body: { lead_ids } }),
  // Leads > Deleted Leads (Admin and Managers): restore ticked leads to the Unassigned Pool
  deletedLeads: (params) => apiRequest(`/deleted-leads?${new URLSearchParams(params)}`),
  restoreLeads: (ids) => apiRequest("/deleted-leads/restore", { method: "POST", body: { ids } }),
  // email campaigns (see backend/app/campaigns.py)
  // the account page's Leads: converted into the account, or the same company name / website
  accountLeads: (id) => apiRequest(`/accounts/${id}/leads`),
  campaignSettings: () => apiRequest("/campaigns/settings"),
  campaigns: () => apiRequest("/campaigns"),
  campaignSummary: () => apiRequest("/campaigns/summary"),
  campaignRecipients: (status, offset = 0, limit = 100, q = "") =>
    apiRequest(
      `/campaigns/recipients?status=${encodeURIComponent(status)}&offset=${offset}&limit=${limit}${q ? `&q=${encodeURIComponent(q)}` : ""}`,
    ),
  // Draft with AI in New Campaign
  draftCampaign: (body, signal) => apiRequest("/campaigns/draft", { method: "POST", body, signal }),
  campaign: (id, params = {}, { signal } = {}) =>
    apiRequest(`/campaigns/${id}?${new URLSearchParams(Object.entries(params).filter(([, v]) => v !== "" && v != null))}`, { signal }),
  campaignPreview: (audience) => apiRequest("/campaigns/preview", { method: "POST", body: audience }),
  createCampaign: (values) => apiRequest("/campaigns", { method: "POST", body: values }),
  campaignAction: (id, action) => apiRequest(`/campaigns/${id}/${action}`, { method: "POST", body: {} }),
  // open and click tracking: the Admin's setting (everyone reads it for New Campaign; only the Admin changes it)
  trackingSettings: ({ signal } = {}) => apiRequest("/campaigns/tracking", { signal }),
  setTracking: (enabled) => apiRequest("/campaigns/tracking", { method: "PUT", body: { enabled } }),
  // each user's own saved views (Opportunities and Leads)
  savedViews: (collection) => apiRequest(`/saved-views?collection=${encodeURIComponent(collection)}`),
  createSavedView: (view) => apiRequest("/saved-views", { method: "POST", body: view }),
  // collection: the list the change comes from (the server refuses another list's view)
  renameSavedView: (id, name, collection) => apiRequest(`/saved-views/${id}`, { method: "PATCH", body: { name, collection } }),
  updateSavedView: (id, view) => apiRequest(`/saved-views/${id}`, { method: "PATCH", body: view }),
  deleteSavedView: (id, collection) =>
    apiRequest(`/saved-views/${id}${collection ? `?collection=${encodeURIComponent(collection)}` : ""}`, { method: "DELETE" }),
  setLeadEmailStatus: (id, status, reason) =>
    apiRequest(`/leads/${id}/email-status`, { method: "POST", body: { status, reason: reason || null } }),
  bulkTransferOpportunities: (opportunity_ids, to_user_id, note) =>
    apiRequest("/opportunities/bulk-transfer", { method: "POST", body: { opportunity_ids, to_user_id, note: note || null } }),
  bulkLostOpportunities: (opportunity_ids, lost_reason, lost_notes) =>
    apiRequest("/opportunities/bulk-lost", { method: "POST", body: { opportunity_ids, lost_reason, lost_notes } }),
  companyMatches: (company, excludeId) =>
    apiRequest(`/leads/company-matches?${new URLSearchParams({ company, ...(excludeId ? { exclude_id: excludeId } : {}) })}`),
  // Bulk upload: dryRun=true only checks the file and returns what would happen
  importLeads: (file, options) => api.importData("leads", file, options),
  // ownerId: opportunities' owner. Uploaded leads always go to the Unassigned Pool (no owner is sent for them; the
  // server ignores one if it is)
  importData: (object, file, { ownerId, dryRun, assign, ownerIds, counts }) => {
    const form = new FormData();
    form.append("file", file);
    form.append("dry_run", dryRun ? "true" : "false");
    if (ownerId) form.append("owner_id", ownerId);
    if (assign) form.append("assign", assign);
    for (const id of ownerIds || []) form.append("owner_ids", id);
    for (const item of counts || []) form.append("counts", item); // "user_id:how_many"
    return upload(`/${object}/import`, form, { timeout: 10 * 60 * 1000, failed: "The file could not be uploaded.", tooLarge: "The file is too large." });
  },
  // Admin: add many users from Excel / CSV (dry run first: nothing is saved)
  importUsers: (file, dryRun) => {
    const form = new FormData();
    form.append("file", file);
    form.append("dry_run", dryRun ? "true" : "false");
    return upload("/users/import", form, { timeout: 2 * 60 * 1000, failed: "The file could not be uploaded.", tooLarge: "The file is too large." });
  },
  // Download leads to Excel / CSV; the reason is recorded in the Activity Log
  exportLeads: (params) => api.exportData("leads", params),
  exportData: (object, params) => api.downloadFile(`/${object}/export?${new URLSearchParams(params)}`, `SalesTrack-${object}.xlsx`),
  // A file from the API saved by the browser (its name from Content-Disposition); returns the file's name
  downloadFile: async (path, fallbackName) => {
    let response;
    try {
      response = await fetch(`${BASE}${path}`, {
        headers: authHeaders(),
        signal: AbortSignal.timeout(5 * 60 * 1000),
      });
    } catch {
      throw new Error("Cannot reach the backend. Check that it is running and try again.");
    }
    checkLogin(response);
    if (!response.ok) {
      logFailure("GET", path, response);
      const result = await response.json().catch(() => null);
      const detail = result?.detail;
      throw new Error(typeof detail === "string" ? detail : Array.isArray(detail) ? detail[0]?.msg : "The download failed.");
    }
    const name = /filename="([^"]+)"/.exec(response.headers.get("Content-Disposition") || "")?.[1] || fallbackName;
    const url = URL.createObjectURL(await response.blob());
    const link = Object.assign(document.createElement("a"), { href: url, download: name });
    document.body.append(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    return name;
  },
  resendEmail: (id) => apiRequest(`/emails/${id}/resend`, { method: "POST", signal: AbortSignal.timeout(60000) }),
  emails: (field, id) => apiRequest(`/emails?${field}=${encodeURIComponent(id)}`),
  // An email attachment, downloaded with the login header like every other file (never a token in the address)
  downloadEmailAttachment: (id, filename) => api.downloadFile(`/emails/attachments/${id}`, filename),
  // Opportunity attachments: one file per upload. Files are fetched with the login header (see fileRequest).
  attachments: (opportunityId) => apiRequest(`/opportunities/${opportunityId}/attachments`),
  uploadAttachment: (opportunityId, file) => {
    const form = new FormData();
    form.append("file", file, file.name);
    return upload(`/opportunities/${opportunityId}/attachments`, form, {
      failed: "The file could not be uploaded.",
      tooLarge: "The file is larger than 20 MB.",
      timedOut: "The upload took too long. Try again.",
      timeout: 180000,
    });
  },
  attachmentFile: (opportunityId, id, download = false) =>
    fileRequest(`/opportunities/${opportunityId}/attachments/${id}/file${download ? "?download=true" : ""}`),
  deleteAttachment: (opportunityId, id) =>
    apiRequest(`/opportunities/${opportunityId}/attachments/${id}`, { method: "DELETE" }),
  // LinkedIn autofill on New Lead (Apollo, through the backend only)
  leadEnrichmentStatus: () => apiRequest("/leads/enrichment"),
  enrichLead: (linkedinUrl) => lookupProfile(linkedinUrl),
  // a contact's details only; company: the chosen account, compared with Apollo's employer (never changed)
  enrichContact: (linkedinUrl, company) => lookupProfile(linkedinUrl, "/contacts/enrichment", { company: company || null }),
  // Change Stage popup with files: the stage change and the files are saved together, or nothing is saved
  stageWithFiles: (opportunityId, values, files) =>
    saveWithFiles(`/opportunities/${opportunityId}/stage-with-files`, [["stage", values.stage], ["note", values.note],
      ["task", values.task && JSON.stringify(values.task)],
      ...(values.completed_stages || []).map((stage) => ["completed_stages", stage]),
      ["completed_note", values.completed_note],
      ...["discovery_needs", "discovery_budget", "discovery_decision_maker", "discovery_timeline"].map((f) => [f, values[f]])], files, {
      failed: "The stage could not be changed.",
      what: "the stage changed",
    }),
  // Mark as Won popup with files (labelled Proposal by the server): the files and Won are saved together
  wonWithFiles: (opportunityId, values, files) =>
    saveWithFiles(
      `/opportunities/${opportunityId}/won-with-files`,
      [
        ["final_value", values.final_value],
        ["note", values.note],
        ["task", values.task && JSON.stringify(values.task)], // the New Task as JSON, as the server reads it
        ...(values.completed_stages || []).map((stage) => ["completed_stages", stage]),
        ["completed_note", values.completed_note],
      ],
      files,
      { failed: "The opportunity could not be marked as Won.", what: "it was marked as Won" },
    ),
};

const idText = (value) => (value == null ? "" : String(value));
const day = (value) => value?.slice(0, 10) || "";
export function normalizeTask(record) {
  return {
    ...record,
    id: idText(record.id),
    due: day(record.due_date),
    reminder: record.reminder_at || "",
    completed: record.status !== "Open",
    isOverdue: record.is_overdue,
    relatedType:
      record.lead_id != null
        ? "leads"
        : record.opportunity_id != null
          ? "opportunities"
          : "general",
    relatedId: idText(record.lead_id ?? record.opportunity_id),
    owner: record.owner_name || "",
  };
}
function normalizeRecord(record, collection, contacts) {
  const contact = contacts.find((c) => c.id === record.primary_contact_id);
  return {
    ...record,
    id: idText(record.id),
    leadId: idText(record.lead_id),
    company: record.company ?? record.account_name ?? "",
    email: record.email ?? contact?.email ?? "",
    phone: record.phone ?? contact?.phone ?? "",
    role: record.title ?? contact?.job_title ?? "",
    value: record.stage === "Won" ? record.final_value : record.expected_value,
    closeDate: record.expected_close_date || "",
    created: day(record.created_at),
    // a lead in the Unassigned Pool has no owner yet
    owner: record.owner_name || (collection === "leads" && record.owner_id === null ? "Unassigned" : ""),
    lossReason: record.lost_reason || "",
    source: record.source || "",
    color: "sage",
    notes: record.notes || [],
    activity: (record.history || [])
      .map((event) => ({
        text:
          event.from_stage && event.from_stage === event.to_stage && event.note
            ? event.note
            : `${event.from_stage ? `${event.from_stage} → ` : "Created at "}${event.to_stage}${event.note ? `: ${event.note}` : ""}`,
        date: event.changed_at,
        by: event.changed_by_name,
      }))
      .reverse(),
    collection,
  };
}
export function normalizeWorkspace(raw, detail) {
  const contacts = raw.contacts || [];
  const data = {
    ...raw,
    leads: raw.leads.map((record) =>
      normalizeRecord(record, "leads", contacts),
    ),
    opportunities: raw.opportunities.map((record) =>
      normalizeRecord(record, "opportunities", contacts),
    ),
    tasks: raw.tasks.map(normalizeTask),
  };
  if (detail) {
    const open = normalizeRecord(detail.record, detail.collection, contacts);
    const list = data[detail.collection];
    // an uploaded lead nobody has worked on yet isn't in the list: add the one being viewed
    data[detail.collection] = list.some((record) => record.id === open.id)
      ? list.map((record) => (record.id === open.id ? open : record))
      : [...list, open];
  }
  return data;
}
