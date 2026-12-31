# Dashboard authentication

SCRUM-1 requires Google OIDC for Gmail and Workspace. Verify the complete
normalized email, a successful provisioning job and current membership
together. Never infer identity from the hosted domain. The existing Google
Drive consent flow authorizes file access and is not dashboard authentication.
Do not assume its client configuration applies to login.

A separate revocable server-side session with an opaque cookie is a proposed
default. Recheck access for each protected operation. Missing proof denies
access. Recovery for accounts without proof needs a product decision.
SCRUM-9 requires an explicit platform grant even for an authenticated owner.
