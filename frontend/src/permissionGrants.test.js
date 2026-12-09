import test from "node:test";
import assert from "node:assert/strict";
import { accessUser, canManageAccess, canAssignPool } from "./permissions.js";
import { canSeeActivityLog } from "./activityLog.js";

test("full Admin grants enable Admin screens while preserving the selected role", () => {
  const original = { id: 9, role: "Salesperson", effective_role: "Admin", grant_admin: true,
    permissions: ["manage_users", "manage_permissions", "reassign_owner"] };
  const user = accessUser(original);
  assert.equal(user.base_role, "Salesperson");
  assert.equal(user.role, "Admin");
  assert.equal(original.role, "Salesperson");
  assert.ok(canManageAccess(user));
  assert.ok(canAssignPool(user));
  assert.ok(canSeeActivityLog(user));
});

test("Manager grants and revocation follow the server's effective access", () => {
  const user = accessUser({ role: "Salesperson", effective_role: "Manager", grant_manager: true,
    permissions: ["manage_team", "reassign_owner"] });
  assert.equal(user.base_role, "Salesperson");
  assert.ok(canSeeActivityLog(user));
  assert.ok(canAssignPool(user));
  const revoked = accessUser({ role: "Salesperson", effective_role: "Salesperson", permissions: [] });
  assert.equal(canManageAccess(revoked), false);
  assert.equal(canSeeActivityLog(revoked), false);
  assert.equal(canAssignPool(revoked), false);
});
