// Set your password / Forgot password (SetPassword.jsx, Login.jsx)
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { newPasswordProblems, PASSWORD_RULE, passwordLinkToken, passwordMissing, passwordProblem } from "./domain.js";

test("New password: the API's rule and words (8+ characters, an uppercase letter, a number, a special character)", () => {
  assert.deepEqual(newPasswordProblems({ password: "Neha2026go!", confirm: "Neha2026go!" }), {});
  assert.equal(newPasswordProblems({ password: "", confirm: "" }).password, "Enter a new password.");
  // each missing requirement on its own, named as the API names it (backend/app/passwords.py)
  const missing = { "Sh0rt!x": "at least 8 characters", "lower#case1": "an uppercase letter", "NoNumber#s": "a number",
    "NoSpecial123": "a special character" };
  for (const [password, need] of Object.entries(missing)) {
    assert.deepEqual(passwordMissing(password), [need], password);
    assert.equal(newPasswordProblems({ password, confirm: password }).password, `Your password needs ${need}.`);
  }
  assert.equal(passwordProblem("a"), "Your password needs at least 8 characters, an uppercase letter, a number and a special character.");
  assert.equal(passwordProblem("lettersonly"), "Your password needs an uppercase letter, a number and a special character.");
  for (const good of ["Valid#Pass1", "Ünïcode-Pass9", "With Space 1!A", "12345678aB?"]) assert.equal(passwordProblem(good), "", good);
  assert.equal(passwordProblem("Aa1!" + "x".repeat(69)), "Use a shorter password (at most 72 characters)."); // bcrypt's limit
  assert.equal(passwordProblem("Aa1!" + "x".repeat(68)), "");
  assert.equal(newPasswordProblems({ password: "Neha2026go!", confirm: "Neha2026go?" }).confirm, "The passwords don't match.");
  assert.equal(PASSWORD_RULE, "At least 8 characters, with an uppercase letter, a number and a special character (such as ! @ # ?).");
});

test("The password rule is shown and checked on every page that sets a password; sign-in never checks it", () => {
  const read = (file) => readFileSync(new URL(file, import.meta.url), "utf8");
  const setPage = read("./SetPassword.jsx");
  assert.match(setPage, /<p id="new-password-rule" className="signin-rule">\{PASSWORD_RULE\}<\/p>/);
  assert.match(setPage, /newPasswordProblems\(values\)/);
  const users = read("./UsersPage.jsx");
  const change = users.slice(users.indexOf("export function ChangePassword"), users.indexOf("// Which notifications"));
  assert.match(change, /newPasswordProblems\(\{ password: form\.get\("new"\), confirm: form\.get\("confirm"\) \}\)/);
  assert.match(change, /\{PASSWORD_RULE\}/);
  assert.doesNotMatch(change, /minLength=\{8\}|letters and numbers/);
  const login = read("./Login.jsx");
  assert.doesNotMatch(login, /passwordProblem|newPasswordProblems/); // existing passwords keep signing in
  // a wrong password: the friendly words plus the API's warning before a pause; a pause says when to try again
  assert.match(login, /const wrong = \/\^wrong email or password/);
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
