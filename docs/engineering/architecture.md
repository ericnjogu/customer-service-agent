# Architecture and ownership

The React onboarding client in web/src/main.jsx uses same-origin /api routes.
The proxy forwards to FastAPI. Check app/main.py for mounted routers and
app/container.py for provider selection before proposing new infrastructure.
A browser flow can resume from a session ID. The ID alone proves no authority.

PostgreSQL stores onboarding state, tenant configuration, memberships and
messages. app/onboarding_jobs.py calls save_owner_membership. In
app/adapters/postgres.py the membership key is (tenant_id, user_email).
One address can belong to several tenants. The roles owner, admin and agent
are tenant-scoped. The schema alone does not grant platform privileges.
Check actual provisioning paths before treating a row as proof of email verification.

The onboarding browser cookie and Google Drive archive grant serve different
purposes. Neither is a dashboard login. Trace app/api/onboarding_sessions.py,
app/whatsapp_signup.py and app/api/media_archive.py for their boundaries.

For runtime changes follow a request through channel routing, tenant resolution,
answer generation, persistence and delivery. A generated answer can fail delivery.
PgQueuer handles background processing. See docs/issue-processing.md for per-turn
sentiment, delivery provenance and replay semantics.
