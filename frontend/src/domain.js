import { businessNow } from "./businessTime.js";
import { DEFAULT_PHONE_COUNTRY, phoneProblem, regionProblem } from "./phone.js";

// Lead path (same as backend/app/constants.py): New -> Nurturing -> Revisit -> Demo -> Converted. New leads start at
// New. Revisit is optional ("not now": the lead asked to be contacted on a later date), so it can be passed over;
// every other stage must be done or confirmed as done. Closed without converting, from any open stage:
// Unqualified (not eligible, with a reason; can be reopened) or Lost.
// Shown in this order (path and board): Unqualified first, as the requirement lists it. New leads start at New;
// Unqualified is chosen for a lead that isn't eligible (a reason is required).
export const LEAD_STAGES = ["Unqualified", "New", "Nurturing", "Revisit", "Demo", "Converted", "Lost"];
// Leads Kanban: one column per status in that order; Unqualified, Converted and Lost are closed (terminal) columns
export const LEAD_OPEN_STAGES = ["New", "Nurturing", "Revisit", "Demo"];
export const LEAD_FLOW = LEAD_OPEN_STAGES; // then Convert
export const LEAD_OPTIONAL_STAGES = ["Revisit"];
export const LEAD_CLOSED_STAGES = ["Converted", "Unqualified", "Lost"];
// the stages each Leads list view contains (the same rule as LIST_VIEWS in backend/app/routers/lead_files.py)
const LEAD_VIEW_STAGES = {
  all_open: LEAD_OPEN_STAGES,
  my_open: LEAD_OPEN_STAGES,
  converted: ["Converted"],
  lost: ["Lost"],
  unqualified: ["Unqualified"],
  revisit_due: ["Revisit"],
};
// The Unassigned Pool: leads with no owner yet (every bulk upload starts there). The Admin or a Manager assigns each
// one; Salespeople request one. A pooled lead keeps the stage the upload gave it (New) and doesn't move until assigned.
export const UNASSIGNED_COLUMN = "Unassigned"; // the Kanban column, before Unqualified
export const POOL_OWNER = "unassigned"; // the Owner filter's value, and the API's owner=unassigned
export const POOL_LABEL = "Unassigned";
export const isPooledLead = (lead) => !!lead && (lead.in_pool === true || lead.owner_id === null);
const OWNER_VIEWS = ["my_open", "my", "my_uploaded"]; // the user's own leads only: never the pool
// the email-status lists: someone who can't see a pooled lead's email doesn't get the pool there (the List leaves it
// out too: POOL_VIEWS in backend/app/routers/lead_files.py)
const EMAIL_VIEWS = ["invalid_email", "unsubscribed", "email_ok", "no_email"];
// Per board column: whether the current list view, Lead Status filter and Owner filter can contain it ("" = yes, else
// why not). Pooled leads are in the Unassigned column only (its leads are left out of the stage columns), so every
// lead is on the board once and the counts add up. poolContacts: the user sees pooled leads' contact details
// (permissions.js seesPoolContacts).
export function leadBoardColumns(view, stageFilter, ownerFilter, { poolContacts = true } = {}) {
  const viewStages = LEAD_VIEW_STAGES[view] || LEAD_STAGES;
  // Owner may name several people and Unassigned ("2,unassigned"): the pool column shows when Unassigned is one of
  // them, the stage columns when anyone else is
  const owners = ownerFilter ? String(ownerFilter).split(",") : [];
  const poolHidden = owners.length > 0 && !owners.includes(POOL_OWNER);
  const onlyPool = owners.length > 0 && owners.every((o) => o === POOL_OWNER);
  const pool = {
    stage: UNASSIGNED_COLUMN,
    pool: true,
    closed: false,
    excluded:
      OWNER_VIEWS.includes(view) || !viewStages.includes("New") || (!poolContacts && EMAIL_VIEWS.includes(view)) // pooled leads stay at New
        ? "Not in this list view"
        : stageFilter && stageFilter !== "New"
          ? "Hidden by the Lead Status filter"
          : poolHidden
            ? "Hidden by the Owner filter"
            : "",
  };
  // an open-leads view still shows the closed columns (Unqualified, Converted, Lost) with the same owner rule, so a
  // lead dragged there is seen in its new column: their cards come from All Leads / My Leads
  const closedFrom = { all_open: "all", my_open: "my" }[view];
  const stages = LEAD_STAGES.map((stage) => ({
    stage,
    closed: LEAD_CLOSED_STAGES.includes(stage),
    ...(closedFrom && LEAD_CLOSED_STAGES.includes(stage) ? { view: closedFrom } : {}),
    excluded:
      view === "unassigned" || (!viewStages.includes(stage) && !(closedFrom && LEAD_CLOSED_STAGES.includes(stage)))
        ? "Not in this list view"
        : stageFilter && stageFilter !== stage
          ? "Hidden by the Lead Status filter"
          : onlyPool
            ? "Hidden by the Owner filter"
            : "",
  }));
  return [pool, ...stages];
}
// The existing popup a lead card opens for a stage (drop or Change Status menu), or null when that move isn't allowed:
// closed leads don't move, the same stage does nothing, and Convert needs the right to create opportunities. A pooled
// lead never moves (dragging it is not a way to claim it): it is assigned first, or requested.
export function leadStageAction(lead, stage, { canEdit, canConvert }) {
  if (!lead || !canEdit || isPooledLead(lead) || !LEAD_OPEN_STAGES.includes(lead.stage) || lead.stage === stage) return null;
  if (stage === "Converted") return canConvert ? { type: "convert", record: lead } : null;
  if (stage === "Lost") return { type: "lost", collection: "leads", record: lead };
  if (stage === "Unqualified") return { type: "unqualified", record: lead };
  if (LEAD_OPEN_STAGES.includes(stage)) return { type: "stage", collection: "leads", record: lead, stage };
  return null;
}
// A card's initials badge: "Lucas Clark" -> "LC", "acme" -> "A"
export const initials = (name = "") =>
  name
    .trim()
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((w) => w[0].toUpperCase())
    .join("") || "?";

// Sign in: what is missing or wrong, per field, before anything is sent (shown under each field, not the browser's
// generic "Please fill out this field.")
export function signInProblems({ email = "", password = "" }) {
  const problems = {};
  const address = email.trim();
  if (!address) problems.email = "Enter your email address.";
  else if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(address)) problems.email = "Enter a valid email address, like you@company.com.";
  if (!password) problems.password = "Enter your password.";
  return problems;
}
// The password rule, checked by the API wherever a password is set (backend/app/passwords.py, the same words); never
// at sign-in, so existing passwords keep working until they're changed.
export const PASSWORD_RULE = "At least 8 characters, with an uppercase letter, a number and a special character (such as ! @ # ?).";
// what a password still needs, in the rule's order ([] = it meets the rule)
export function passwordMissing(password = "") {
  const needs = [];
  if ([...password].length < 8) needs.push("at least 8 characters");
  if (!/\p{Lu}/u.test(password)) needs.push("an uppercase letter");
  if (!/\p{Nd}/u.test(password)) needs.push("a number");
  if (!/[^\p{L}\p{N}\s]/u.test(password)) needs.push("a special character");
  return needs;
}
const listed = (parts) => (parts.length === 1 ? parts[0] : `${parts.slice(0, -1).join(", ")} and ${parts[parts.length - 1]}`);
// "Your password needs an uppercase letter and a number." ("" when it meets the rule); at most 72 bytes (bcrypt)
export function passwordProblem(password = "") {
  const needs = passwordMissing(password);
  if (needs.length) return `Your password needs ${listed(needs)}.`;
  if (new TextEncoder().encode(password).length > 72) return "Use a shorter password (at most 72 characters).";
  return "";
}
// Set your password (a new user's link), Reset your password (Forgot password) and Change Password: the password rule,
// and both boxes must match.
export function newPasswordProblems({ password = "", confirm = "" }) {
  const problems = {};
  if (!password) problems.password = "Enter a new password.";
  else if (passwordProblem(password)) problems.password = passwordProblem(password);
  if (!confirm) problems.confirm = "Enter the new password again.";
  else if (password && confirm !== password) problems.confirm = "The passwords don't match.";
  return problems;
}
// The token in a password link's address (#/set-password/<token>), or "" for any other page.
export function passwordLinkToken(route = "") {
  const match = /^\/set-password\/([A-Za-z0-9_-]{10,200})\/?$/.exec(route);
  return match ? match[1] : "";
}
// Opportunity path: Opportunity -> Discovery -> Proposal -> Won, or Lost from any open stage
export const OPPORTUNITY_STAGES = ["Opportunity", "Discovery", "Proposal", "Won", "Lost"];
export const OPPORTUNITY_OPEN_STAGES = ["Opportunity", "Discovery", "Proposal"];
export const OPPORTUNITY_FLOW = OPPORTUNITY_OPEN_STAGES; // then Won

// Stages a forward move passes over that must be confirmed as done (as the backend's confirm_skipped):
// everything between the current stage and the target, except optional stages. to = flow.length means
// past the end (Convert / Won). Going back skips nothing.
export function skippedStages(flow, from, to, optional = []) {
  const start = flow.indexOf(from), end = typeof to === "number" ? to : flow.indexOf(to);
  if (start < 0 || end <= start) return [];
  return flow.slice(start + 1, end).filter((stage) => !optional.includes(stage));
}
export const LEAD_SOURCES = [
  "Website",
  "LinkedIn",
  "Referral",
  "Phone",
  "Email",
  "Event",
  "Social Media",
  "Other",
];
// leads created by a bulk upload (not offered on the New Lead form)
export const UPLOAD_SOURCE = "Upload";

// New Lead / Edit Lead rules, as the API checks them (backend/app/schemas.py LeadCreate, routers/leads.py
// check_new_lead_rules): First Name; the LinkedIn Profile URL when Lead Source is LinkedIn; what the source is
// ("Specify lead source") when it is Other. An older lead may lack these values: when editing, a rule applies only
// if the lead already had that value or the edit changes the Lead Source to it, so an unrelated edit still saves.
// Company and Lead Source are always required (the API refuses them empty); Email on every new lead, and when editing a
// lead that has one. Last Name is optional, but a lead always keeps a name (a first or last name: an older lead may have
// only a last name). Phone is optional on New Lead and Edit Lead; a given (new or changed) number must be valid for the
// chosen country (India +91 by default), or carry its own +country code, which must be the Region's when one is chosen.
export const LEAD_FIRST_NAME_REQUIRED = "Enter the lead's first name.";
export const LEAD_NAME_REQUIRED = "Enter a first name or last name."; // the server's schemas.NAME_REQUIRED
export const LEAD_COMPANY_REQUIRED = "Enter the lead's company.";
// A company or account name needs at least one letter or digit in any language ("Société Générale", "3M", "AT&T" are
// fine; "  " and ".." are not), as the server checks (schemas.company_name_problem). An older record's unchanged name
// doesn't block an unrelated edit.
export const COMPANY_NAME_INVALID = "Enter a company name with at least one letter or number.";
export const ACCOUNT_NAME_INVALID = "Enter an account name with at least one letter or number.";
export const hasLetterOrDigit = (value) => /[\p{L}\p{N}]/u.test(String(value ?? ""));
export function companyNameProblem(value, { required = LEAD_COMPANY_REQUIRED, invalid = COMPANY_NAME_INVALID } = {}) {
  const text = String(value ?? "").trim();
  if (!text) return required;
  if (!hasLetterOrDigit(text)) return invalid;
  return companyCharactersProblem(text, invalid === ACCOUNT_NAME_INVALID ? "account name" : "company name");
}
// Which characters each text field accepts, as the server checks them (backend/app/text_rules.py; the messages are
// the same). Person names: letters in any language with spaces, - ' and dots. Company / account names: letters and
// digits with the punctuation company names use, starting with a letter or digit. Other text (Title, Industry,
// Location, Address, "Specify lead source"): no markup or code characters. "" when fine or empty.
const JOINERS = "\u200c\u200d"; // zero-width (non-)joiner, used in some Indic and Persian words
const NAME_PUNCTUATION = " .'’-" + JOINERS;
const COMPANY_PUNCTUATION = " &.,'’-()/+@!#:*_";
const TEXT_FORBIDDEN = "<>{}[]\\|^~`";
export function personNameProblem(value, label) {
  const text = String(value ?? "").trim();
  if (!text) return "";
  if (/\p{L}/u.test(text) && [...text].every((ch) => /[\p{L}\p{M}]/u.test(ch) || NAME_PUNCTUATION.includes(ch))) return "";
  return `Enter a valid ${label}: letters only (spaces, hyphens, apostrophes and dots are fine).`;
}
export function companyCharactersProblem(value, what = "company name") {
  const text = String(value ?? "").trim();
  if (!text) return "";
  const bad = [...new Set([...text].filter((ch) => !/[\p{L}\p{N}\p{M}]/u.test(ch) && !COMPANY_PUNCTUATION.includes(ch)))];
  if (bad.length) return `The ${what} can't contain ${bad.join(" ")}. Use letters, numbers, spaces and & . , ' - ( ) / + @ ! # : * _ only.`;
  if (!/^[\p{L}\p{N}(@'#]/u.test(text)) return `Start the ${what} with a letter or number.`;
  return "";
}
export function textProblem(value, label, { letter = true, multiline = false } = {}) {
  const text = String(value ?? "").trim();
  if (!text) return "";
  const allowed = JOINERS + (multiline ? "\n\r\t" : "");
  if ([...text].some((ch) => TEXT_FORBIDDEN.includes(ch) || (/\p{C}/u.test(ch) && !allowed.includes(ch))))
    return `The ${label} can't contain < > { } [ ] \\ | ^ ~ \` or special characters.`;
  if (letter && !/\p{L}/u.test(text)) return `Enter a ${label} with at least one letter.`;
  if (!letter && !/[\p{L}\p{N}]/u.test(text)) return `Enter a ${label} with at least one letter or number.`;
  return "";
}
// the lead form's fields and their character checks (an edit checks only the fields it changes)
const LEAD_TEXT_CHECKS = [
  ["first_name", (v) => personNameProblem(v, "first name")],
  ["last_name", (v) => personNameProblem(v, "last name")],
  ["title", (v) => textProblem(v, "title")],
  ["industry", (v) => textProblem(v, "industry")],
  ["location", (v) => textProblem(v, "location", { letter: false })],
  ["source_detail", (v) => textProblem(v, "lead source", { letter: false })],
];
// A phone number's last 10 digits, as the server compares numbers (app/phone_matches.py phone_key): "+91 98765 43210",
// "098765 43210" and "9876543210" are the same number; "" for fewer than 7 digits
export function phoneKey(value) {
  const digits = String(value ?? "").replace(/\D/g, "");
  return digits.length >= 7 ? digits.slice(-10) : "";
}
export const LEAD_EMAIL_REQUIRED = "Enter the lead's email address.";
export const LEAD_EMAIL_INVALID = "Enter a valid email address, like name@company.com.";
export const LEAD_SOURCE_REQUIRED = "Choose the lead source.";
export const SOURCE_DETAIL_REQUIRED = "Specify the lead source.";
export const LINKEDIN_PROFILE_REQUIRED = "Enter the lead's LinkedIn Profile URL (required when Lead Source is LinkedIn).";
export const SOURCE_DETAIL_MAX = 100; // leads.source_detail VARCHAR(100)
// New Lead: after a successful LinkedIn lookup (Apollo matched the pasted profile), Lead Source becomes LinkedIn while it
// is still the form's untouched default (Other) or blank. A source the user chose (any change of the list, or a
// description typed for Other) is kept. Returns the source to select, or null to leave it as it is. The source is
// never inferred from an email, employer or website, and saved leads aren't changed.
export const NEW_LEAD_DEFAULT_SOURCE = "Other";
export function sourceAfterLinkedInMatch({ current, chosen = false, detail = "" }) {
  if (current === "LinkedIn") return null;
  if (!current) return "LinkedIn"; // blank
  if (chosen || current !== NEW_LEAD_DEFAULT_SOURCE || filled(detail)) return null;
  return "LinkedIn";
}
const filled = (value) => !!String(value ?? "").trim();
export function leadFieldsRequired(source, record = null) {
  const had = (name) => filled(record?.[name]);
  return {
    first_name: !record || had("first_name"),
    email: !record || had("email"),
    source_detail: source === "Other" && (!record || record.source !== "Other" || had("source_detail")),
    linkedin_url: source === "LinkedIn" && (!record || record.source !== "LinkedIn" || had("linkedin_url")),
  };
}
// A web address as the API accepts it (schemas.clean_url): a dot in the host and no spaces; LinkedIn links on
// linkedin.com. "" when empty or fine.
export function webAddressProblem(value, { linkedin = false } = {}) {
  const text = String(value ?? "").trim();
  if (!text) return "";
  const host = text.replace(/^https?:\/\//i, "").split("/")[0].toLowerCase();
  if (!host.includes(".") || /\s/.test(text)) return "Enter a valid web address";
  if (linkedin && host !== "linkedin.com" && !host.endsWith(".linkedin.com")) return "Enter a LinkedIn address (linkedin.com/...)";
  return "";
}
// { field: message } for the lead form's values (record: the lead being edited, or null for a new lead), shown under
// each field. Company Website and Company LinkedIn URL are optional; when given, they must be valid addresses. The
// email's format is checked when it is new or changed (an older lead's saved email doesn't block an unrelated edit).
export function leadFormProblems(values, record = null) {
  const problems = {};
  const need = leadFieldsRequired(values.source, record);
  if (need.first_name && !filled(values.first_name)) problems.first_name = LEAD_FIRST_NAME_REQUIRED;
  else if (!filled(values.first_name) && !filled(values.last_name)) problems.last_name = LEAD_NAME_REQUIRED; // an older lead
  const company = String(values.company ?? "").trim();
  if (!company) problems.company = LEAD_COMPANY_REQUIRED;
  else if (!record || company !== String(record.company ?? "").trim()) {
    const problem = companyNameProblem(company); // new, or changed: an older lead's unchanged name is left alone
    if (problem) problems.company = problem;
  }
  const changed = (name) => !record || String(values[name] ?? "").trim() !== String(record[name] ?? "").trim();
  for (const [name, check] of LEAD_TEXT_CHECKS) {
    const problem = !problems[name] && changed(name) && check(values[name]);
    if (problem) problems[name] = problem;
  }
  const email = String(values.email ?? "").trim();
  if (!email) {
    if (need.email) problems.email = LEAD_EMAIL_REQUIRED;
  } else if (!EMAIL_FORMAT.test(email) && email.toLowerCase() !== String(record?.email ?? "").trim().toLowerCase())
    problems.email = LEAD_EMAIL_INVALID;
  // optional; a new or changed number is checked for the chosen country, and a +code against the Region when one is
  // chosen (an older lead's unchanged number only when its Region changes, as the server checks it)
  if (filled(values.phone)) {
    const regionChanged = !!values.region && values.region !== (record?.phone_country || "");
    const problem = (changed("phone") ? phoneProblem(values.phone, values.phone_country || DEFAULT_PHONE_COUNTRY) : "") ||
      (values.region && (changed("phone") || regionChanged) ? regionProblem(values.phone, values.region) : "");
    if (problem) problems.phone = problem;
  }
  if (!filled(values.source)) problems.source = LEAD_SOURCE_REQUIRED;
  if (need.source_detail && !filled(values.source_detail)) problems.source_detail = SOURCE_DETAIL_REQUIRED;
  else if (values.source === "Other" && String(values.source_detail ?? "").trim().length > SOURCE_DETAIL_MAX)
    problems.source_detail = `Use at most ${SOURCE_DETAIL_MAX} characters.`;
  if (need.linkedin_url && !filled(values.linkedin_url)) problems.linkedin_url = LINKEDIN_PROFILE_REQUIRED;
  for (const [name, linkedin] of [["linkedin_url", true], ["company_website", false], ["company_linkedin_url", true]]) {
    const problem = !problems[name] && webAddressProblem(values[name], { linkedin });
    if (problem) problems[name] = problem;
  }
  return problems;
}
// A lead save the server refused, put under the field it is about ({ field: message }; {} when it isn't about one
// field, and the message is then shown above the buttons as before). error: what api.js throws (message, and the
// API's field errors as `details` for a 422).
const LEAD_FORM_FIELDS = new Set([
  "linkedin_url", "salutation", "first_name", "last_name", "company", "title", "industry", "email", "phone", "location",
  "phone_country", "region",
  "source", "source_detail", "owner_id", "company_website", "company_linkedin_url", "annual_revenue", "employees", "demo_date",
]);
const LEAD_REQUIRED = {
  first_name: LEAD_FIRST_NAME_REQUIRED,
  company: LEAD_COMPANY_REQUIRED,
  source: LEAD_SOURCE_REQUIRED,
};
function leadMessageField(message) {
  const text = String(message ?? "").replace(/^Value error, /, "");
  if (text.startsWith(LEAD_FIRST_NAME_REQUIRED)) return ["first_name", LEAD_FIRST_NAME_REQUIRED];
  if (text.startsWith(LEAD_NAME_REQUIRED)) return ["last_name", LEAD_NAME_REQUIRED];
  if (text.startsWith("Specify the lead source")) return ["source_detail", SOURCE_DETAIL_REQUIRED];
  if (text.startsWith("Enter the lead's LinkedIn Profile URL")) return ["linkedin_url", LINKEDIN_PROFILE_REQUIRED];
  const empty = /^(company|source) can't be empty/.exec(text);
  if (empty) return [empty[1], LEAD_REQUIRED[empty[1]]];
  if (/^(Personal emails|Please check the email|This email is already in the CRM)/.test(text)) return ["email", text];
  if (text.startsWith(COMPANY_NAME_INVALID)) return ["company", COMPANY_NAME_INVALID];
  if (/^(The company name can't contain|Start the company name)/.test(text)) return ["company", text];
  const named = /^(?:Enter a valid (first name|last name)|The (title|industry|location|lead source) can't contain|Enter an? (title|industry|location|lead source) with)/.exec(text);
  if (named) return [{ "first name": "first_name", "last name": "last_name", "lead source": "source_detail" }[named[1] || named[2] || named[3]] || named[2] || named[3], text];
  if (/^(This phone number is also on|This person is already)/.test(text)) return ["phone", text];
  if (text.startsWith(LEAD_COMPANY_REQUIRED)) return ["company", LEAD_COMPANY_REQUIRED];
  if (/^(Enter a valid phone number|Choose the phone number's country|This number's country code is)/.test(text)) return ["phone", text];
  return null;
}
export function leadServerProblems(error) {
  const problems = {};
  for (const item of Array.isArray(error?.details) ? error.details : []) {
    const loc = (item?.loc || []).filter((part) => part !== "body");
    const message = String(item?.msg ?? "").replace(/^Value error, /, "");
    const [field, text] = loc.length
      ? [["phone_country", "region"].includes(loc[0]) ? "phone" : String(loc[0]), ["missing", "string_too_short"].includes(item?.type) && LEAD_REQUIRED[loc[0]] ? LEAD_REQUIRED[loc[0]] : message]
      : leadMessageField(message) || [];
    if (field && LEAD_FORM_FIELDS.has(field) && text && !problems[field]) problems[field] = text;
  }
  if (!Object.keys(problems).length) {
    const [field, text] = leadMessageField(error?.message) || [];
    if (field) problems[field] = text;
  }
  return problems;
}
export const LOST_REASONS = [
  "Price",
  "Competitor",
  "No response",
  "No budget",
  "Not interested",
  "Other",
];
// Unqualified = not eligible (like Salesforce "Closed - Not Converted"); Not a fit and Bad data are permanent
export const UNQUALIFIED_REASONS = ["Not a fit", "No budget", "No authority", "No current need", "Bad timing", "Bad data", "Other"];
// Revisit = "not now": the lead asked to be contacted on a later date
export const REVISIT_REASONS = ["Bad timing", "Budget next period", "Asked to call back", "No response yet", "Other"];
export const SALUTATIONS = ["Mr.", "Ms.", "Mrs.", "Dr.", "Prof."];

// LinkedIn autofill on New Lead. The backend checks the address again and is the only one that talks to Apollo.
const PROFILE_HINT = "Enter a LinkedIn profile address like https://www.linkedin.com/in/name";
export function linkedInProfileUrl(value) {
  let raw = (value || "").trim();
  if (!raw || raw.length > 300 || /\s/.test(raw)) return { error: PROFILE_HINT };
  if (!raw.includes("://")) {
    if (raw.startsWith("/") || raw.split("/")[0].includes(":")) return { error: PROFILE_HINT };
    raw = `https://${raw}`;
  }
  let parts;
  try {
    parts = new URL(raw);
  } catch {
    return { error: PROFILE_HINT };
  }
  if (!["http:", "https:"].includes(parts.protocol)) return { error: "Only https:// LinkedIn profile addresses can be used" };
  const authority = raw.split("/")[2] || "";
  if (authority.includes("@") || authority.includes(":") || !/^(?:www\.|[a-z]{2}\.)?linkedin\.com$/.test(parts.hostname))
    return { error: "This isn't a linkedin.com profile address" };
  const match = /^\/in\/([^/]+)\/?$/.exec(parts.pathname);
  if (!match) return { error: "Use a person's profile address (linkedin.com/in/...), not a company, school or other page" };
  let name;
  try {
    name = decodeURIComponent(match[1]);
  } catch {
    name = "";
  }
  if (!/^[\p{L}\p{N}_-]{3,100}$/u.test(name)) return { error: "This LinkedIn profile address isn't valid" };
  return { url: `https://linkedin.com/in/${encodeURIComponent(name.toLowerCase())}` };
}
// The lead fields Apollo can fill (in form order). The company ones come from the person's current employer; the
// backend checks the two links with the form's own rules.
export const AUTOFILL_FIELDS = {
  first_name: "First Name",
  last_name: "Last Name",
  company: "Company",
  title: "Title",
  industry: "Industry",
  email: "Email",
  phone: "Phone",
  location: "Location",
  company_website: "Company Website",
  company_linkedin_url: "Company LinkedIn URL",
  employees: "Headcount",
};
// current: the form's values now; previous: values Apollo filled earlier that are still unchanged; incoming: the
// current profile's values ({} removes the earlier profile's values). Fills empty fields, replaces or clears
// unchanged earlier autofill, and never changes what the user typed.
// fields: the form's fields Apollo can fill ({ input name: label }): the lead form's by default, or a contact form's
// (contactAutofillFields).
export function autofillPlan(current, previous, incoming, fields = AUTOFILL_FIELDS) {
  const set = {},
    autofilled = {},
    filled = [],
    kept = [];
  for (const name of Object.keys(fields)) {
    const now = current[name] ?? "";
    const untouched = previous[name] !== undefined && now === previous[name];
    const value = incoming[name];
    if (value && (!now.trim() || untouched)) {
      if (now !== value) set[name] = value;
      autofilled[name] = value;
      filled.push(name);
    } else if (value && now.trim() !== value) kept.push(name); // the user's own value stays
    else if (!value && untouched) set[name] = ""; // the earlier profile's value doesn't belong to this one
  }
  return { set, autofilled, filled, kept };
}
// What the form says after a match. A matching profile URL doesn't prove the details belong to the person, and an
// email's "verified" status is Apollo's own, so neither is described as confirmed by the CRM.
export const AUTOFILL_MATCHED = "Apollo returned a matching profile URL. Review all details before saving.";
export const AUTOFILL_EMAIL_SOURCE =
  "Email verification status is provided by Apollo; ownership has not been independently confirmed by this CRM.";
// filled, kept: from autofillPlan. email: the Apollo note, only when Apollo's email was put in the form.
export function autofillSummary({ filled, kept }, fields = AUTOFILL_FIELDS) {
  const fieldNames = (list) => list.map((name) => fields[name]).join(", ");
  const parts = [
    AUTOFILL_MATCHED,
    filled.length ? `Filled by Apollo: ${fieldNames(filled)}.` : "Nothing was filled: the fields already had your entries.",
  ];
  if (kept.length) parts.push(`Kept your entries for ${fieldNames(kept)}.`);
  return { text: parts.join(" "), email: filled.some((name) => fields[name] === "Email") ? AUTOFILL_EMAIL_SOURCE : "" };
}
export const PRIORITIES = ["Low", "Normal", "High"];
export const dateKey = (date = new Date()) =>
  new Intl.DateTimeFormat("en-CA", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(date);
// The current backend stores amounts without a currency field.
export const money = (value) =>
  value == null
    ? "—"
    : new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 }).format(
        value,
      );
export const localInput = (value) => (value ? value.slice(0, 16) : "");

// Every stage change needs the user's note, saved in the Stage History (the backend refuses a blank one too).
// The popup field that holds it: Note (Change Stage, Convert), Closing Note (Won), Lost Notes (Lost), and the Reason
// when a cancelled demo moves the lead back to Revisit. Rescheduling keeps the stage, so its reason stays optional.
export const STAGE_NOTE_REQUIRED = "Enter a note to change the stage.";
// Convert uses the same note, labelled "Conversion Comment", with its own message (as the backend says)
export const CONVERSION_COMMENT_REQUIRED = "Enter a conversion comment.";
export const stageNoteMessage = (type) => (type === "convert" ? CONVERSION_COMMENT_REQUIRED : STAGE_NOTE_REQUIRED);
export function stageNoteField(type, demoChoice) {
  if (["stage", "won", "convert", "newOpportunity"].includes(type)) return "note";
  if (type === "lost") return "lost_notes";
  if (type === "unqualified") return "notes";
  if (type === "reopen") return "note";
  if (type === "cancelDemo" && demoChoice === "nurturing") return "reason";
  return null;
}
// The note as saved: spaces and line breaks around it are trimmed, the formatting inside is kept ("" = blank)
export const stageNote = (value) => (typeof value === "string" ? value.trim() : "");

// Every stage change except Lost also needs a New Task (the backend refuses one without it): the next follow-up,
// the first task of the new opportunity on Convert, a post-sale task on Won. Fields as on the task form (task_*).
export const TASK_SUBJECT_REQUIRED = "Enter a task subject.";
export const TASK_DUE_REQUIRED = "Choose a due date for the task.";
export const stageTaskNeeded = (type, demoChoice) =>
  ["stage", "convert", "won", "reopen", "newOpportunity"].includes(type) || (type === "cancelDemo" && demoChoice === "nurturing");
export function stageTaskProblems(values) {
  const problems = {};
  if (!stageNote(values.task_title)) problems.task_title = TASK_SUBJECT_REQUIRED;
  if (!stageNote(values.task_due_date)) problems.task_due_date = TASK_DUE_REQUIRED;
  return problems;
}
export function stageTaskPayload(values) {
  const optional = (value) => stageNote(value) || null;
  return {
    title: stageNote(values.task_title),
    due_date: values.task_due_date,
    priority: values.task_priority || "Normal",
    reminder_at: optional(values.task_reminder_at),
    description: optional(values.task_description),
    owner_id: values.task_owner_id ? Number(values.task_owner_id) : null,
  };
}

// An opportunity moves forward (to a later stage, or Won) only when its current stage's tasks are done; going back
// and Mark as Lost are not limited. The backend checks the same rule (services.require_stage_tasks_done) and says which
// tasks are open. Date reminders (the close-date reminder, is_date_reminder from the API) are not stage work.
export const opportunityMovesForward = (from, to) =>
  OPPORTUNITY_FLOW.includes(from) && (to === "Won" || OPPORTUNITY_FLOW.indexOf(to) > OPPORTUNITY_FLOW.indexOf(from));
export const unfinishedStageTasks = (tasks, opportunity) =>
  (tasks || [])
    .filter(
      (t) =>
        t.relatedType === "opportunities" &&
        String(t.relatedId) === String(opportunity?.id) &&
        !t.completed &&
        !t.is_date_reminder,
    )
    .sort((a, b) => String(a.due_date).localeCompare(String(b.due_date)));

// Opportunity attachments. The backend checks the same rules again, and the real file content.
export const ATTACHMENT_MAX_BYTES = 20 * 1024 * 1024; // shown as "20 MB per file"
export const ATTACHMENT_EXTENSIONS = [".pdf", ".docx", ".pptx", ".xlsx", ".jpg", ".jpeg", ".png"];
export const ATTACHMENT_STAGES = OPPORTUNITY_OPEN_STAGES; // files can't be deleted after Won / Lost
// files can be added while the deal is open and once it is Won (e.g. the signed order); never after Lost
export const ATTACHMENT_UPLOAD_STAGES = [...OPPORTUNITY_OPEN_STAGES, "Won"];
export const WON_FILES_STAGE = "Proposal"; // files added in the Mark as Won popup close the Proposal stage
// open in a new tab; Word, PowerPoint and Excel files are downloaded (no preview)
export const PREVIEW_TYPES = ["application/pdf", "image/jpeg", "image/png"];
export const ATTACHMENT_TYPES_TEXT = "PDF, Word (.docx), PowerPoint (.pptx), Excel (.xlsx), JPG or PNG";
export const ATTACHMENT_LEGACY_TEXT = "Older .ppt or .xls files: save them as .pptx or .xlsx first.";
const extension = (name) => {
  const dot = name.lastIndexOf(".");
  return dot > 0 ? name.slice(dot).toLowerCase() : "";
};
// Type of a file chosen on this computer, from its extension (used for its local preview only)
export const attachmentType = (name) =>
  ({
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
  })[extension(name || "")] || "";
// old binary Office formats and what to save them as
const LEGACY_OFFICE = { ".doc": ["Word", ".docx"], ".ppt": ["PowerPoint", ".pptx"], ".xls": ["Excel", ".xlsx"] };
export function attachmentProblem(file) {
  const name = file.name || "";
  const ext = extension(name);
  if (LEGACY_OFFICE[ext])
    return `${name}: old ${LEGACY_OFFICE[ext][0]} files (${ext}) can't be uploaded. Save it as ${LEGACY_OFFICE[ext][1]} first.`;
  if (!ATTACHMENT_EXTENSIONS.includes(ext))
    return `${name}: only PDF, Word (.docx), PowerPoint (.pptx), Excel (.xlsx), JPG and PNG files can be uploaded.`;
  if (!file.size) return `${name} is empty.`;
  if (file.size > ATTACHMENT_MAX_BYTES) return `${name} is larger than 20 MB.`;
  return "";
}
// Files chosen in the Change Stage popup (saved with the stage change). Refused files are explained,
// and the same file chosen twice is added once.
export const STAGE_FILES_MAX = 5;
export function pickStageFiles(current, picked) {
  const files = [...current],
    problems = [];
  const same = (a, b) => a.name === b.name && a.size === b.size && a.lastModified === b.lastModified;
  for (const file of picked) {
    const problem = attachmentProblem(file);
    if (problem) problems.push(problem);
    else if (files.some((f) => same(f, file))) continue;
    else if (files.length >= STAGE_FILES_MAX)
      problems.push(`${file.name}: up to ${STAGE_FILES_MAX} files can be added here. Add more on the Attachments card after saving.`);
    else files.push(file);
  }
  return { files, problems };
}
export function salesOverview(data) {
  const home = data.home;
  const result = (outcome) =>
    home?.won_vs_lost?.find((item) => item.outcome === outcome);
  const wonCount = result("Won")?.deals || 0,
    lostCount = result("Lost")?.deals || 0;
  return {
    totalLeads: home?.summary?.total_leads || 0,
    openOpportunities: home?.summary?.open_opportunities || 0,
    wonCount,
    lostCount,
    wonValue: result("Won")?.value,
    lostValue: result("Lost")?.value,
    stages: (
      home?.pipeline ||
      [...LEAD_OPEN_STAGES, ...OPPORTUNITY_OPEN_STAGES, "Won", "Lost"].map((stage) => ({ stage, total: 0 }))
    ).map((item) => ({ stage: item.stage, count: item.total })),
    activeCount: (home?.pipeline || [])
      .filter((item) => !["Won", "Lost"].includes(item.stage))
      .reduce((sum, item) => sum + item.total, 0),
    todayTasks: (home?.todays_tasks || [])
      .map((task) => data.tasks.find((item) => item.id === String(task.id)))
      .filter(Boolean),
    dueToday: home?.summary?.tasks_due_today || 0,
    winRate:
      wonCount + lostCount
        ? Math.round((wonCount / (wonCount + lostCount)) * 100)
        : 0,
  };
}

// A lead's email is expected on the company's domain, as its Company Website (the same rule as the backend's
// services.email_matches_website): "name@acme.com" for acme.com; a subdomain either way is fine. Another domain is
// asked about once (Save anyway), since some companies email from a different domain than their website;
// a personal mailbox (gmail.com...) is refused.
export const websiteHost = (url) => {
  const host = (url || "").trim().toLowerCase().replace(/^[a-z][a-z0-9+.-]*:\/\//, "").split(/[/?:#]/)[0];
  return host.startsWith("www.") ? host.slice(4) : host;
};
const PERSONAL_EMAIL_DOMAINS = new Set([
  "gmail.com", "googlemail.com", "yahoo.com", "ymail.com", "rocketmail.com", "hotmail.com", "outlook.com",
  "live.com", "msn.com", "aol.com", "icloud.com", "me.com", "mac.com", "proton.me", "protonmail.com",
  "pm.me", "gmx.com", "gmx.net", "mail.com", "yandex.com", "yandex.ru", "zohomail.com", "rediffmail.com",
  "tutanota.com", "hey.com", "fastmail.com", "qq.com", "163.com", "126.com",
]);
const PERSONAL_EMAIL_NAMES = new Set(["gmail", "yahoo", "hotmail", "outlook", "live", "aol", "rediffmail", "ymail"]);
// a personal mailbox (gmail.com, yahoo.co.in...): never a lead's email (same list as the backend)
export function isPersonalEmail(email) {
  const domain = (email || "").trim().toLowerCase().split("@").pop();
  if (!(email || "").includes("@") || !domain) return false;
  const [name, ...rest] = domain.split(".");
  return PERSONAL_EMAIL_DOMAINS.has(domain) || (PERSONAL_EMAIL_NAMES.has(name) && rest.join(".").length <= 6);
}
export function emailWebsiteProblem(email, website) {
  const domain = (email || "").trim().toLowerCase().split("@").pop();
  const host = websiteHost(website);
  if (!(email || "").includes("@") || !domain || !host) return null;
  if (domain === host || domain.endsWith(`.${host}`) || host.endsWith(`.${domain}`)) return null;
  if (isPersonalEmail(email))
    return `Personal emails (@${domain}) aren't allowed for a lead. Use the lead's work email, e.g. name@${host}.`;
  return `Please check the email: @${domain} doesn't match the company website (${host}). If this email is correct, click Save anyway.`;
}

// New Campaign's "To" field: what was typed or pasted, split into recipients. Addresses are separated by new lines,
// commas, semicolons or spaces; "Asha Rao <asha@acme.com>" keeps the name. Validity is checked by the caller.
export function parseRecipients(text) {
  const out = [];
  for (const raw of (text || "").split(/[\n,;]+/)) {
    const part = raw.trim();
    if (!part) continue;
    const named = part.match(/^"?([^"<]*?)"?\s*<([^>]+)>$/);
    if (named) {
      out.push({ email: named[2].trim(), name: named[1].trim() || null });
      continue;
    }
    for (const word of part.split(/\s+/)) out.push({ email: word.replace(/^<|>$/g, "") });
  }
  return out;
}

// {company} for someone typed in without one: from the email's domain ("asha@acme-retail.com" -> "Acme Retail"),
// nothing for personal mailboxes (same as the backend's campaigns.company_from_email)
export function companyFromEmail(email) {
  if (!(email || "").includes("@") || isPersonalEmail(email)) return "";
  const name = email.trim().toLowerCase().split("@").pop().split(".")[0];
  return name
    .split(/[-_]/)
    .filter(Boolean)
    .map((part) => part[0].toUpperCase() + part.slice(1))
    .join(" ");
}

// AI email drafting (New Email). The server decides; these only shape the composer's hints.
const EMAIL_GREETING = /^(?:hi|hello|hey|dear|greetings|good (?:morning|afternoon|evening))(?:[ \t]+[^\s,!.:;]{1,40}){0,4}[ \t]*[,!.:]?$/i;
const EMAIL_CLOSING = /^(?:best regards|kind regards|warm regards|regards|best wishes|sincerely|yours sincerely|respectfully)[ \t]*[,!.:]?$/i;
// The closing of a new email: "Best regards," and the sender's display name only (the server's ai_email.sender_closing).
// No name on the account: the closing alone, never a made-up name.
export function senderClosing(senderName = "") {
  const name = String(senderName ?? "").split(/\s+/).filter(Boolean).join(" ");
  return name ? `Best regards,\n${name}` : "Best regards,";
}
// The user's own words: the draft without its greeting line and the closing + signature ("" for the starter text).
export function draftContent(body, senderName = "", senderEmail = "") {
  const own = new Set([senderName, senderEmail].map((value) => value.trim().toLowerCase()).filter(Boolean));
  const lines = (body || "").replace(/\r\n/g, "\n").split("\n");
  const signature = (line) => !line.trim() || own.has(line.trim().toLowerCase()) || EMAIL_CLOSING.test(line.trim());
  while (lines.length && signature(lines[lines.length - 1])) lines.pop();
  while (lines.length && !lines[0].trim()) lines.shift();
  if (lines.length && EMAIL_GREETING.test(lines[0].trim())) lines.shift();
  return lines.join("\n").trim();
}

// Campaigns use a plain-text textarea, but rich-text clipboard sources (notably Apple Mail) can paste HTML markup into
// it. Convert common email HTML to readable plain text before treating the body as a draft or sending it to AI.
export function emailBodyText(value = "") {
  let text = String(value ?? "");
  if (!/<(?:br|div|p|li|ul|ol|h[1-6])\b/i.test(text)) return text;
  text = text
    .replace(/<br\b[^>]*>/gi, "\n")
    .replace(/<\/(?:div|p|li|ul|ol|h[1-6])\s*>/gi, "\n")
    .replace(/<[^>]*>/g, "")
    .replace(/&nbsp;/gi, " ")
    .replace(/&amp;/gi, "&")
    .replace(/&lt;/gi, "<")
    .replace(/&gt;/gi, ">")
    .replace(/&quot;/gi, '"')
    .replace(/&#39;|&apos;/gi, "'")
    .replace(/\r\n?/g, "\n")
    .replace(/\n[ \t]*\n(?:[ \t]*\n)+/g, "\n\n");
  return text.trim();
}
// Whether To still addresses the record's contact (only then does the AI greet them by name).
export function toRecordContact(to, recordEmail) {
  const list = (to || "").split(/[,;]/).map((address) => address.trim().toLowerCase()).filter(Boolean);
  return !list.length || (!!recordEmail && list.includes(recordEmail.trim().toLowerCase()));
}

// New Account / New Contact: what must be filled in before anything is sent (the server checks the same; leads converted
// into accounts and contacts, and older records, may have these empty).
const EMAIL_FORMAT = /^[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+$/; // the server's email check
export const CONTACT_EMAIL_INVALID = "Enter a valid email address, like name@company.com.";
// New Account: Account Name and Industry (Website and Company LinkedIn URL optional, checked when given; no Phone).
// New Contact: the account, then the contact's own fields (contactProblems).
const NEW_RECORD_REQUIRED = {
  account: [
    ["name", "Enter the account name."],
    ["industry", "Enter the account's industry."],
  ],
  contact: [["account_id", "Choose the account."]],
};
// A new contact's fields, on New Contact and on New Opportunity > New contact (the same rules as the API's
// schemas.ContactCreate and OpportunityCreate): First Name and Email are required; Last Name is optional; Phone is
// optional and checked for its country (a +code against the Region when one is chosen: PhoneField's hidden input
// "region"); the LinkedIn Profile URL is optional and must be a person's profile. form: the input names on that form.
export const CONTACT_FORM = {
  first_name: "first_name",
  last_name: "last_name",
  job_title: "job_title",
  email: "email",
  phone: "phone",
  phone_country: "phone_country",
  region: "region",
  linkedin_url: "linkedin_url",
};
export const OPPORTUNITY_CONTACT_FORM = {
  first_name: "contact_first_name",
  last_name: "contact_last_name",
  job_title: "contact_title",
  email: "contact_email",
  phone: "contact_phone",
  phone_country: "contact_phone_country",
  region: "contact_region",
  linkedin_url: "contact_linkedin_url",
};
export const CONTACT_FIRST_NAME_REQUIRED = "Enter the contact's first name.";
export const CONTACT_EMAIL_REQUIRED = "Enter the contact's email address.";
const CONTACT_AUTOFILL_LABELS = { first_name: "First Name", last_name: "Last Name", job_title: "Title", email: "Email", phone: "Phone" };
// The contact fields Apollo can fill on that form ({ input name: label }), and Apollo's answer in that form's names
export const contactAutofillFields = (form = CONTACT_FORM) =>
  Object.fromEntries(Object.entries(CONTACT_AUTOFILL_LABELS).map(([field, label]) => [form[field], label]));
// A phone from Apollo is used only when it carries its country code and is valid (the server checks it too); anything
// else is left out, so an untouched Phone stays blank.
export const contactAnswerFields = (values, form = CONTACT_FORM) =>
  Object.fromEntries(
    Object.entries(values || {})
      .filter(([field, value]) => form[field] && (field !== "phone" || (String(value).trim().startsWith("+") && !phoneProblem(value))))
      .map(([field, value]) => [form[field], value]),
  );
export function contactProblems(values, form = CONTACT_FORM) {
  const problems = {};
  const text = (field) => String(values[form[field]] ?? "").trim();
  if (!text("first_name")) problems[form.first_name] = CONTACT_FIRST_NAME_REQUIRED;
  else if (personNameProblem(text("first_name"), "first name")) problems[form.first_name] = personNameProblem(text("first_name"), "first name");
  if (personNameProblem(text("last_name"), "last name")) problems[form.last_name] = personNameProblem(text("last_name"), "last name"); // optional
  if (textProblem(text("job_title"), "title")) problems[form.job_title] = textProblem(text("job_title"), "title");
  if (!text("email")) problems[form.email] = CONTACT_EMAIL_REQUIRED;
  else if (!EMAIL_FORMAT.test(text("email"))) problems[form.email] = CONTACT_EMAIL_INVALID;
  const phone = phoneProblem(values[form.phone], values[form.phone_country] || DEFAULT_PHONE_COUNTRY) ||
    (text("region") ? regionProblem(values[form.phone], text("region")) : "");
  if (phone) problems[form.phone] = phone;
  if (text("linkedin_url")) {
    const { error } = linkedInProfileUrl(text("linkedin_url"));
    if (error) problems[form.linkedin_url] = error;
  }
  return problems;
}
// { field name: message } for the fields to fix (empty when the form can be sent)
export function newRecordProblems(type, values) {
  const problems = {};
  for (const [name, message] of NEW_RECORD_REQUIRED[type] || []) if (!String(values[name] ?? "").trim()) problems[name] = message;
  if (type === "contact") Object.assign(problems, contactProblems(values));
  if (type === "account") {
    if (!problems.name) {
      const name = companyNameProblem(values.name, { invalid: ACCOUNT_NAME_INVALID });
      if (name) problems.name = name;
    }
    for (const [field, problem] of [["industry", textProblem(values.industry, "industry")], ["address", textProblem(values.address, "address", { letter: false, multiline: true })]])
      if (!problems[field] && problem) problems[field] = problem;
    const website = webAddressProblem(values.website);
    const page = webAddressProblem(values.linkedin_url, { linkedin: true });
    if (website) problems.website = website;
    if (page) problems.linkedin_url = page;
  }
  return problems;
}
// Leads list > tick a lead > Convert to Opportunity: exactly one open lead the user may convert, by the same rules as the
// lead page and the board (rights(lead) -> { canEdit, canCreateSales }). Returns the existing convert popup to open,
// a note to show when several leads are ticked (nothing is converted or sent), or the reason the action is off.
export const CONVERT_ONE = "Select exactly one lead to convert.";
export const CONVERT_ONE_AT_A_TIME = "Only one lead can be converted at a time. Please select one lead.";
// canCreateSales (permissions.js): the Admin, Managers and Salespeople convert leads; any other role can't
const ROLE_CANT_CONVERT = "Your role can't convert leads. The lead's owner, a Manager or the Admin converts it.";
export const POOL_CANT_CONVERT = "This lead is in the Unassigned Pool. It is assigned to a Salesperson before it can be converted.";
export function leadConvertChoice(leads, rights) {
  if (leads.length > 1) {
    const loaded = leads.find(Boolean);
    if (loaded && !rights(loaded).canCreateSales) return { reason: ROLE_CANT_CONVERT }; // the role rule still applies
    return { explain: CONVERT_ONE_AT_A_TIME };
  }
  if (leads.length !== 1 || !leads[0]) return { reason: CONVERT_ONE };
  const [lead] = leads;
  if (!LEAD_OPEN_STAGES.includes(lead.stage)) return { reason: `This lead is ${lead.stage}. Only open leads can be converted.` };
  if (isPooledLead(lead)) return { reason: POOL_CANT_CONVERT };
  const { canEdit, canCreateSales } = rights(lead);
  if (!canCreateSales) return { reason: ROLE_CANT_CONVERT };
  if (!canEdit) return { reason: "You can convert only your own leads (or others' with the Edit team records permission)." };
  return { action: leadStageAction(lead, "Converted", { canEdit, canConvert: true }) };
}

// The short line under the Home greeting, for this role and view (My Team or Me). The Admin always sees every record.
export function homeDescription(role, team) {
  if (role === "Admin") return "Company-wide sales at a glance.";
  if (team) return "Your team's sales at a glance.";
  return "Your sales and follow-ups for today.";
}

// The earliest demo date and time the pickers accept: now, to the minute, in IST (demo times are IST whatever the
// browser's time zone; the API checks again). Change Stage > Demo and Reschedule Demo always; Edit Lead too, unless
// the demo date it already has is in the past (that lead's other details can still be saved without moving the demo).
export function demoDateMin({ name, type, stage, current = "", now = new Date() }) {
  const earliest = businessNow(now);
  if (name === "reschedule_to") return earliest;
  if (name !== "demo_date") return undefined;
  if (stage === "Demo") return earliest; // Change Stage > Demo (also from the Kanban board)
  if (type === "lead") return current && String(current).slice(0, 16) < earliest ? undefined : earliest; // Edit Lead
  return undefined;
}

// The primary writing action is shared by the button and Enter key.
export function emailWritingAction(instructions, body, senderName = "", senderEmail = "", freshStart = false) {
  if (instructions.trim()) return "custom";
  return !freshStart && draftContent(body, senderName, senderEmail) ? "formalize" : "stage";
}

// AI Assistant attachments: the file types the backend reads (backend/app/assistant_store.py: DOC_TYPES, TEXT_TYPES,
// IMAGE_TYPES) and its limits (MAX_FILES_PER_MESSAGE, MAX_FILE_BYTES, MAX_IMAGE_BYTES), shown under the attach button
export const ASSISTANT_FILE_TYPES = ".pdf,.docx,.xlsx,.pptx,.csv,.tsv,.txt,.md,.json,.html,.htm,.eml,.xml,.log,.png,.jpg,.jpeg,.webp,.gif";
export const ASSISTANT_ATTACH_HELP =
  "PDF, Word, Excel, PowerPoint, CSV, text, HTML, email (.eml) or images (PNG, JPG, WEBP, GIF) · up to 5 files, 10 MB each (images 5 MB)";

// Bulk-email progress pop-up (CampaignsPage.jsx CampaignProgressCard): what the campaign's state means. Finished only
// when the server says so (Completed or Cancelled): a campaign still sending, paused, or waiting to retry some emails
// (they stay Queued) is never called finished. success: every email was sent (nothing failed, bounced, was left out or
// cancelled); only then does the pop-up close by itself, after a short confirmation. Anything else stays until closed.
export function campaignProgress(campaign) {
  const counts = campaign?.counts || {};
  const status = campaign?.status || "";
  const done = status === "Completed" || status === "Cancelled";
  const sent = counts.Sent || 0;
  const unsent = (counts.Failed || 0) + (counts.Invalid || 0) + (counts.Skipped || 0) + (counts.Cancelled || 0);
  const success = status === "Completed" && (counts.total || 0) > 0 && sent === counts.total && unsent === 0;
  const plural = (n) => `${n.toLocaleString()} email${n === 1 ? "" : "s"}`;
  let state;
  if (!campaign) state = "Loading…";
  else if (success) state = `All ${plural(sent)} sent`;
  else if (status === "Cancelled") state = "Cancelled";
  else if (done) state = `Finished: ${plural(sent)} sent, ${plural(unsent)} not sent`;
  else if (status === "Paused") state = "Paused";
  else if (status === "Scheduled") state = "Scheduled";
  else state = "Sending…";
  return { done, success, state, sent, unsent };
}
export const CAMPAIGN_SUCCESS_CLOSE_MS = 2500; // every email sent: "All N emails sent" shows briefly, then the pop-up closes

// New Campaign's "Help me write" (EmailDraftAssistant.jsx CampaignDraftAssistant). Campaign drafting uses the configured
// provider, OpenAI or a local Ollama model (backend/app/ai_email.py generate_campaign_draft): in sample mode it isn't
// available, and it never falls back to another provider. message: what a try to generate then says (nothing is requested); error: an actual error
// loading the settings, shown as it is. settings: GET /api/emails/settings (null while loading).
export const CAMPAIGN_AI_UNAVAILABLE = "AI drafting is currently unavailable. You can still write your email.";
export function campaignDraftAvailability(settings) {
  if (!settings) return { available: false, message: "", error: "" };
  // OpenAI or an open-source model (Ollama or an OpenAI-compatible server); sample mode can't write campaign emails
  if (["openai", "ollama", "openai_compatible"].includes(settings.draft_mode) && settings.ai_drafting_enabled !== false)
    return { available: true, message: "", error: "" };
  return { available: false, message: CAMPAIGN_AI_UNAVAILABLE, error: settings.settings_error || "" };
}
// A campaign message is a draft to refine once it has words besides "Hi {full_name}," and the sign-off with
// {sender_name} (the placeholders stay as they are: they are filled in for each recipient when it is sent).
const CAMPAIGN_STARTER_BODY = "Hi {full_name},\n\nI wanted to share a quick update that may be useful for {company}.\n\n" +
  "Would you be open to a short call next week?\n\nBest regards,\n{sender_name}";
const campaignBodyKey = (body) => emailBodyText(body).replace(/\r\n?/g, "\n").replace(/\s+/g, " ").trim();
export const campaignHasDraft = (body) => campaignBodyKey(body) !== campaignBodyKey(CAMPAIGN_STARTER_BODY) &&
  !!draftContent(emailBodyText(body), "{sender_name}");
// Enter / the arrow: a typed request writes or changes the campaign; with none, Polish refines an existing draft.
export const campaignWritingAction = (instructions, body, freshStart = false) =>
  String(instructions ?? "").trim() ? "custom" : !freshStart && campaignHasDraft(body) ? "formalize" : "custom";
