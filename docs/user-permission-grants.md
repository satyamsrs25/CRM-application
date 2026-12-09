# Additional permissions for individual users

The selected role is retained. An Admin can add full Admin access to a Manager or Salesperson, or full Manager access
to a Salesperson. Grants start off. If both are on, Admin access takes precedence; removing it leaves Manager access.
Manager access includes the configured Manager permissions in addition to the user's existing permissions.

Use **Add User → Additional permissions**, or an existing user's **Actions → Grant permissions**, below Transfer leads.
When uploading users, check the file and select **Review permissions**. Every ready user has separate choices, including
users beyond the first preview page. No choice applies to other users. Saving creates users with those choices in one
transaction. Invalid or stale choices are refused before any user is created.

Full Admin access includes managing permissions and granting access to other users. Possessing the legacy Manage users
permission alone does not authorize changing these new grants. Regular Managers cannot reset or deactivate a direct
report with elevated Admin access. Their Admin activity is excluded from the regular Manager's Activity Log scope.

Every grant or removal writes **User permissions changed** to the Activity Log, with who changed it and which access
was granted or removed. Unchanged saves write no extra entry. Changing a base role clears grants made redundant by it.

The API rechecks effective access on every request, including existing sessions. The open app refreshes access every
30 seconds while visible and on returning to the tab, without extending its inactivity timer. A changed access scope
remounts the workspace so it reloads data under the new permissions. Unsaved work in that workspace may be lost.

Deployment adds `users.grant_admin` and `users.grant_manager` as non-null booleans, initially false. Startup adds them
with `IF NOT EXISTS`; existing users receive no new access. Rebuild the API and frontend together.
