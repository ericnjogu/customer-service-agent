# Decision record

## Accepted — WhatsApp coexistence

Keep existing Business App use possible while enabling Cloud API replies.
Existing connections retain their mode. Preserve human intervention per chat.
History and subsequent media archival require explicit opt-in and Drive consent.
See docs/whatsapp-coexistence.md and docs/google-drive-archive.md.

## Accepted — credential separation

Static application configuration goes through SOPS and Kubernetes. New WhatsApp
credentials and Drive refresh tokens belong in OpenBao. Persist references in
PostgreSQL. Never put tokens in task descriptions, worker snapshots or reports.

## Accepted — release control

A human merges. The main branch build publishes immutable image digests on
deploy/production for GitOps. Passing local checks does not establish CI success.
The factory has no authority to deploy a ticket.

## Maintaining this record

When a decision is approved, submit a reviewed documentation change with the
issue, date, scope, rationale, consequences and superseded decision. Distinguish
accepted requirements from deployed behavior. Keep proposals in their issue
until approved. If code and documentation disagree, cite both and flag the gap.
