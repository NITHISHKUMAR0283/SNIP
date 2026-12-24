# Workspace roles and link sharing

The workspace UI uses the FastAPI backend at `http://127.0.0.1:8000`. Apply the
backend Alembic migrations before using an existing database; the workspace
migration creates a default workspace for each tenant and migrates existing
accounts into it. From the `backend` directory, apply it before launching:

```sh
python -m alembic upgrade head
```

The latest migration adds setup-link replacement tracking and PostgreSQL row
level security for links. It creates a non-login `snip_app` role and grants
that role to the database user running the migration; API database sessions
switch to `snip_app` so link policies apply even when the configured database
login is a superuser. Run the migration before restarting the backend.

Signup rejects Gmail addresses and tells users whose company domain already
has a workspace to ask their company admin for an invitation. The signup API
is available at both `/auth/signup` and the existing `/admin` endpoint.
Password-reset OTPs are invalidated on the sixth wrong attempt. Replaced
setup links report that they were replaced; a successfully used link reports
that it was already used.

The acceptance tests can be run from `backend` with
`python -m unittest discover -s tests`. The PostgreSQL RLS test is skipped by
default; run it only against an isolated, migrated test database by setting
`SNIP_RLS_TEST_DATABASE_URL`.

Each user has a company role and a separate workspace role:

- **Coordinator** manages workspace membership and all workspace links.
- **Member** can view workspace links and manage links they created.
- **Viewer** can view workspace links but cannot create or change them.

Coordinators and link-owning Members can share links with active users who have
Viewer access in another workspace in the same company. Shares can expire after
7 or 30 days, or remain active indefinitely. Shared links appear under **Shared
with me**. Link aliases are limited to 50 letters, numbers, hyphens, or
underscores. Deleted links can be restored from **Trash**.

The links page shows click counts and recent activity to Coordinators and link
owners, and provides CSV export to Coordinators and Members.

Authentication is shared across tabs in the same browser profile. Signing in
as another user or signing out in one tab reloads the other tabs to reflect the
current session.

Opening a link in Link Details provides a downloadable SVG QR code. The QR
code encodes the shortened `/r/{alias}` URL. Set `PUBLIC_BACKEND_URL` or
`BACKEND_BASE_URL` in the backend environment when the public API hostname
differs from `http://127.0.0.1:8000`.

Coordinators can edit workspace names and descriptions. The Analytics view
shows daily visits and top links for 7, 30, or 90 days; Members see only their
own link analytics. Shared-with-me cards identify the source workspace,
sharer, share date, and expiry. The Links view supports text search and
sorting by creation date, title, or clicks.