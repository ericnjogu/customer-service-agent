# Infrastructure conventions

Production is a Kubernetes deployment managed through Helm and GitOps.
Follow the existing application configuration and SOPS-managed Secret
references for static application credentials. OpenBao holds tenant-specific
credentials such as WhatsApp and Drive tokens. Verify the actual chart before
assuming a setting exists. Request configuration names, never secret values.

The factory coordinator owns Jira access, run state and approved source
snapshots. OpenHands and Codex receive evidence through the coordinator.
No agent may deploy or operate production from a story.
