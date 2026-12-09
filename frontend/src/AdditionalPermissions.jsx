import React from "react";

export default function AdditionalPermissions({ role, value, onChange, disabled = false }) {
  if (role === "Admin") return <p className="field-hint">Admins already have all permissions.</p>;
  const effective = value.grant_admin ? "Admin" : role === "Manager" || value.grant_manager ? "Manager" : role;
  return (
    <fieldset className="additional-permissions" disabled={disabled}>
      <legend>Additional permissions</legend>
      <p>Only an Admin can change these grants. Every change is recorded in the Activity Log.</p>
      {[...(role !== "Admin" ? [["grant_admin", "Admin", "Manage users and roles, see all records and change settings."]] : []),
        ...(role === "Salesperson" ? [["grant_manager", "Manager", "Manage your direct reports, assign leads and monitor team activity."]] : [])].map(([key, label, hint]) => (
        <label className="permission-switch" key={key}>
          <input type="checkbox" role="switch" checked={!!value[key]} onChange={(e) => onChange({ ...value, [key]: e.target.checked })} />
          <span><b>Grant {label} permissions</b><small>{hint}</small></span>
        </label>
      ))}
      <p className="permission-summary" role="status">Role: {role}. Access: {effective}{effective === role ? " (no additional access)" : " permissions"}.</p>
    </fieldset>
  );
}
