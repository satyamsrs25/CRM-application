// Log Out asks "Are you sure you want to log out?" first; the automatic sign-out and an expired session don't ask
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const source = (file) => readFileSync(new URL(file, import.meta.url), "utf8").replace(/\r\n/g, "\n");

test("the menu's Log Out opens the confirmation; only its Log Out button signs out, the usual way", () => {
  const header = source("./Header.jsx");
  const menu = header.slice(header.indexOf("export default function Header("), header.indexOf("// Left navigation panel"));
  assert.match(menu, /<button onClick=\{\(\) => \(setMenu\(null\), setConfirmLogout\(true\)\)\}>\s+<Icon name="logout" size=\{16\} \/> Log Out\s+<\/button>/);
  assert.doesNotMatch(menu, /onClick=\{onLogout\}/, "the menu item no longer signs out at once");
  assert.match(menu, /\{confirmLogout && <LogoutConfirm onCancel=\{cancelLogout\} onConfirm=\{onLogout\} \/>\}/);
  assert.match(menu, /const cancelLogout = React\.useCallback\(\(\) => \{\s+setConfirmLogout\(false\);\s+userButton\.current\?\.focus\(\);/);

  const dialog = header.slice(header.indexOf("function LogoutConfirm("), header.indexOf("export default function Header("));
  assert.match(dialog, /role="alertdialog" aria-modal="true" aria-labelledby="logout-title" aria-describedby="logout-text"/);
  assert.match(dialog, /<p id="logout-text">Are you sure you want to log out\?<\/p>/);
  assert.match(dialog, /ref=\{cancel\} className="sf-button" onClick=\{onCancel\}>\s+Cancel\s+<\/button>/);
  assert.match(dialog, /className="sf-button brand" onClick=\{onConfirm\}>\s+Log Out\s+<\/button>/);
  assert.match(dialog, /if \(e\.key === "Escape"\) \{\s+e\.preventDefault\(\);\s+onCancel\(\);/, "Escape cancels");
  assert.match(dialog, /onMouseDown=\{\(e\) => e\.target === e\.currentTarget && onCancel\(\)\}/, "a click beside it cancels");
  assert.match(dialog, /cancel\.current\?\.focus\(\)/, "Cancel has the focus first");
  assert.match(dialog, /createPortal\(/);
  assert.doesNotMatch(dialog, /api\.|signOut|logout\(/, "Cancel and the dialog itself never touch the session");
});

test("the automatic sign-out and an expired session still sign out without asking", () => {
  const app = source("./App.jsx");
  assert.match(app, /onLogout=\{\(\) => signOut\("logout"\)\}/, "the confirmed Log Out uses the existing sign-out");
  assert.match(app, /<IdleSignOut key=\{session\.token\} policy=\{session\.policy\} onSignOut=\{\(reason\) => signOut\(reason\)\} \/>/);
  assert.match(app, /addEventListener\("crm-logout", onExpired\);/);
  const expired = app.slice(app.indexOf("const onExpired"), app.indexOf('addEventListener("crm-logout"'));
  assert.match(expired, /update\(null\);/);
  assert.doesNotMatch(app, /LogoutConfirm|confirmLogout/);
  const idle = source("./IdleSession.jsx");
  assert.doesNotMatch(idle, /LogoutConfirm|confirmLogout/);
});
