// Set your password / Forgot password (SetPassword.jsx, Login.jsx)
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { newPasswordProblems, passwordLinkToken } from "./domain.js";

test("New password: same rule as the API, and both boxes must match", () => {
  assert.deepEqual(newPasswordProblems({ password: "Neha2026go", confirm: "Neha2026go" }), {});
  assert.equal(newPasswordProblems({ password: "", confirm: "" }).password, "Enter a new password.");
  assert.match(newPasswordProblems({ password: "short1", confirm: "short1" }).password, /at least 8/);
  assert.match(newPasswordProblems({ password: "lettersonly", confirm: "lettersonly" }).password, /letters and numbers/);
  assert.match(newPasswordProblems({ password: "12345678", confirm: "12345678" }).password, /letters and numbers/);
  assert.equal(newPasswordProblems({ password: "Neha2026go", confirm: "Neha2026gx" }).confirm, "The passwords don't match.");
});

test("Password link: the token comes only from #/set-password/<token>", () => {
  assert.equal(passwordLinkToken("/set-password/o3d3PeBFUoNsalsn5Il3iE4foxeLmRZmlxPOZ_W8d38"),
    "o3d3PeBFUoNsalsn5Il3iE4foxeLmRZmlxPOZ_W8d38");
  assert.equal(passwordLinkToken("/set-password/abc"), ""); // too short to be a real token
  assert.equal(passwordLinkToken("/leads/12"), "");
  assert.equal(passwordLinkToken("/set-password/<script>alert(1)</script>"), "");
});

test("Add User no longer asks for a temporary password; Forgot password asks the API, not the Admin", () => {
  const users = readFileSync(new URL("./UsersPage.jsx", import.meta.url), "utf8");
  const newUser = users.slice(users.indexOf("function NewUser"), users.indexOf("function ResetPassword"));
  assert.doesNotMatch(newUser, /PasswordField/);
  assert.match(newUser, /link to set their own password/);
  // Reset password emails a reset link (no password typed by the Admin); a pending invite gets "Resend setup link"
  const reset = users.slice(users.indexOf("function ResetPassword"), users.indexOf("function Transfer"));
  assert.doesNotMatch(reset, /PasswordField/);
  assert.match(reset, /api\.resetPassword\(target\.id\)/);
  assert.match(users, /"Resend setup link" : "Reset password"/);
  assert.match(users, /Invite pending/);
  const login = readFileSync(new URL("./Login.jsx", import.meta.url), "utf8");
  assert.match(login, /api\.forgotPassword/);
  assert.doesNotMatch(login, /Contact your SalesTrack administrator to reset your password/);
});
