# Software factory

## Execution contract

The factory uses open-source OpenHands with OpenRouter inference. Jira SCRUM is
the task and human-handoff interface. Only issues explicitly moved to **Ready
for agent** are eligible. Several issues can queue at once. The coordinator
processes one delivery at a time. When an issue reaches **Needs input**, it
saves the checkpoint and releases the worker for another issue. A new Jira
comment queues a check for an authorized reply. The coordinator owns Jira
updates and keeps tracker credentials out of model-controlled workers. Human approval and merging remain mandatory. The existing
merge-triggered production pipeline remains authoritative.

The inference key has a provider-enforced USD 5 daily limit. Budget exhaustion
must pause work rather than retry continually. The management key is for key
administration only and must never be mounted in a worker. OpenHands run budgets
are additional estimates, not a replacement for the provider limit.

### Automated review in Kubernetes

The coordinator and reviewer run in separate containers in the same
`codex-reviewer` pod. Once the reviewer is signed in, the workflow can
run with the operator's laptop off and the SSH tunnel closed.

1. The coordinator delegates triage and planning to tool-free OpenHands
   conversations using the configured OpenRouter profiles. The coordinator
   supplies source reads, related Jira evidence and ticket attachment previews.
   A clarification request goes to the headless adviser before human escalation.
2. For architecture review, `factory/launcher.py` sends the proposal,
   previous reports and selected source excerpts to `127.0.0.1:9123/review`.
   Both containers share the pod's loopback interface.
3. `factory/review_worker.py` invokes `factory/codex_review.py` in the
   reviewer container. The headless Codex CLI uses its own ChatGPT login
   and sends the review prompt to OpenAI. The login persists on the
   `codex-home` volume. The CLI receives a restricted environment.
4. The coordinator records the verdict and publishes the result to Jira.
   If authentication expires or the quota is exhausted, review pauses.
   There is no automatic switch to a workstation or another provider.

Neither worker receives a Kubernetes service account token. See
[Headless Codex operations](#headless-codex-operations) for device login
and [Manual development and testing](#manual-development-and-testing)
for optional workstation commands.

## Skills

Vendored skills live in `.agents/skills`. `provenance.json` records upstream
revisions, license and adaptations. Update them through reviewed changes rather
than downloading latest instructions at runtime.

| Stage | Skill |
| --- | --- |
| Triage | `triage` |
| Planning | `planning-and-task-breakdown` |
| Coding | `incremental-implementation` |
| Architecture and code review | `code-review-and-quality` |
| Browser QA | `browser-testing-with-devtools` |

Required questions become a Jira needs-input handoff. Agents must not wait for
interactive terminal input, invent answers, change unrelated tickets or invoke
skills that are not installed. Repository rules override generic skill examples.

Full browser QA runs in GitHub Actions for both Telegram and WhatsApp at the
exact PR head. Workers have no host container socket. No change is ready for
human merge until required CI checks and independent review pass. The local
pre-push hook still applies to developer pushes; no bypass has been introduced.

## Current rollout state

Phase 1 uses signed Jira webhooks. The coordinator reads the affected issue
from Jira on demand. It never schedules project scans. OpenHands WorkflowContext
delegates triage and planning to the existing remote runtime through a task
adapter. The coordinator retains the approval rules and calls Codex separately.
Move a SCRUM issue to **Ready for agent** with the configured approver account.
Only opt in issues suitable for sending to the configured model providers.
The brief includes the summary, description and up to 4,000 trailing characters
of comments from the approver. Selecting the issue includes all its attachments. The code snapshot
is pinned at bundle creation. Editing the brief pauses processing.

Stages run serially through triage, planning and Codex architecture review,
with one automatic plan revision. Reports use the factory Jira identity.
In **Needs input**, use a new plain Jira comment with the exact command from
the latest report. Use `Reply <run-id> <answer>` for clarification or changes
and `Approve <run-id>` for approval. Only the configured account can approve.
Approval is recorded and the issue returns to To Do. No coding, PR, merge or
deployment is triggered. Jira status changes outside the workflow pause work.
Each issue is admitted once. Closed or blocked runs need operator inspection
before another cycle. No automatic retries of interrupted model calls.

### SCRUM-1 supervised pilot (2026-12-14)

Eric selected SCRUM-1 for triage/planning and confirmed that Google Workspace
addresses are supported alongside Gmail. Google-verified email must match the
verified onboarding administrator email; a matching domain is insufficient.

The source-only snapshot was `8ca533c23c72cc4c5e3fd0dd53cd1e383db8177f`.
Qwen triage conversation `699fb3b3-8dd7-4876-afbe-472dd22cfbb1` reached its
12-iteration limit, then finished after a supervised final-report instruction
in the same conversation. Some draft references and assumptions were incorrect;
its output must not be treated as approved implementation guidance.

Independent review conversation `c2d92f4d-eb5d-4bc0-8e9f-9eaa5d39859c` failed
with OpenRouter HTTP 402 (`openrouter_credits`). Account credit exhaustion is
distinct from the inference key's daily spending cap. Do not retry continually
or silently substitute a cheaper reviewer.

On 2026-12-21, after the account was funded, we verified the previous failure
and resumed the same conversation without resending the task. Claude Sonnet 4.6
finished under the configured USD 1.50 stage limit. The proposed membership
lookup omitted the administrator role check. We flagged this in SCRUM-1
comment 10002. A completed review still requires judgment before coding.
No application code was changed by the pilot.

The OpenHands adapter accepts a finish action or final assistant text from the current run. A finished run
without such a report is an error; raw event traces and model reasoning are not
tracker reports. Automated recovery, durable outcome publishing and credit
failure handling still require coordinator implementation.

Canvas 1.60.0 requires Agent Server 1.71.1 or later. The chart pins
1.73.1 by digest, matching the version recommended in Canvas's
`config/defaults.json`. The coordinator SDK and tools use that same server
version. CI compares the built UI's minimum with the deployment chart and
checks the installed SDK and tools. A successful UI page load alone does
not verify backend compatibility.

After a runtime upgrade, restart the runtime port-forward and reconnect
Canvas using the existing backend URL and session key. Verify the backend
appears connected and existing conversations open. The separate automation
service is outside this deployment.

`factory/stages.json` selects Haiku for triage and planning and GPT-6.3
Astra for headless Codex reviews. The Qwen profiles for coding and QA
are reserved for later stages. The automated workflow stops at human approval.

## Runtime operations

The `software-factory` namespace has a resource quota and restricted pod policy.
The runtime has no Kubernetes service-account token, production secrets, host
mounts, or public ingress. Egress permits DNS and public HTTPS while blocking
private IPv4 ranges except for the pilot callback port described below. Validate network isolation after networking changes.

Deploy the encrypted SOPS resource before the chart and wait for its generated
`openhands-runtime` Secret. Its authentication key protects the agent-server API.
Do not pass that key in command arguments or commit it unencrypted.

```bash
export KUBECONFIG="$PWD/local-docs/production-kubeconfig"
kubectl --server=https://127.0.0.1:16443 -n software-factory get pods
kubectl --server=https://127.0.0.1:16443 -n software-factory \
  port-forward service/openhands-automation 18000:8000
```

Keep the gateway forward running. Before the pilot rollout or during rollback,
substitute `service/openhands-runtime` to access the Agent Server alone. Stop any local Canvas container using
port 53000, then start the private UI forward in another terminal:

```bash
KUBECONFIG="$PWD/local-docs/production-kubeconfig" \
  kubectl --server=https://127.0.0.1:16443 -n software-factory \
  port-forward service/openhands-ui 53000:3000
```

Open `http://127.0.0.1:53000`, add backend `http://127.0.0.1:18000`, and supply
the `SESSION_API_KEY` from the namespace's `openhands-runtime` Secret. Keep both
forwards bound to localhost. Do not share the API key or include it in a URL.
The browser stores the backend connection locally, so use a trusted browser
profile. Do not manually launch work in the factory workspace while a
coordinator-managed issue is running.

### Private Automation Server pilot

The production overlay adds Automation Server 2.4.0 alongside Canvas 1.60.0
and Agent Server 1.73.1. The gateway on port 18000 forwards `/api/automation/`
to Automation Server and other requests, including WebSockets, to Agent Server.
Both use the same operator session key. Treat access as full runtime access.
Only the runtime can reach the separate internal callback listener on 8082,
restricted to POST for run completion and phase changes. Leave Jira pointing
at the existing signed coordinator endpoint. No Jira, publisher or subscription
credentials are mounted in the pilot. Keep production automations empty during
validation. Manual automations bypass the coordinator's spending controls.

Before rollout verify the namespace quota update has reconciled. The combined
deployment requests 800m CPU and 1920 MiB memory across four pods. Limits total
4 CPU and 5666 MiB. Keep a single replica with Recreate for the 1 GiB upload
volume. Back up this volume separately and retain it on rollback. PostgreSQL
failover alone cannot recover uploaded files after local node loss.

#### Automation database setup before merge

Use the existing production PostgreSQL cluster. The Jira coordinator keeps its
own database and credentials. Confirm available connections (four pooled plus
two overflow and a migration connection) and verify cluster backup coverage.
Create the following resources once using an administrator connection to
`postgres`. Run each SQL statement separately with auto-commit enabled.

```sql
CREATE ROLE openhands_automation_runner LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE;
CREATE DATABASE openhands_automation OWNER openhands_automation_runner;
REVOKE ALL ON DATABASE openhands_automation FROM PUBLIC;
```

Set the role password with `\password openhands_automation_runner` in psql,
using the raw `AUTOMATION_DB_PASS` stored in the operator-managed
[factory SOPS file](../gitops/production/secrets/README.md). Verify the role
cannot read application or coordinator tables. Provision the
`openhands-automation` Secret in `software-factory` before deploying the chart.
The service connects over TLS and applies upstream Alembic migrations on
startup. It cannot create databases. Preserve `AUTOMATION_KV_SECRET` with
the encrypted backup and restore it alongside the database and upload files.
The pilot starts with an empty database. No SQLite data is imported.

#### Validation

The software-factory CI job creates a disposable database and role alongside
the coordinator test database. To repeat locally use a fresh disposable
PostgreSQL instance with the same SQL above and a throwaway password. Set
`PILOT_TEST_PASSWORD` and `PILOT_TEST_PORT` (defaults to 5432). Use
`PILOT_TEST_SSL=require` for a TLS-enabled test instance. Run
`uv run --locked --project factory/automation python factory/automation/smoke.py`.
This creates a persistent synthetic webhook and checks access, scheduling,
authenticated completion with a simulated agent and restart deduplication
without inference. After deployment verify
`curl -fsS http://127.0.0.1:18000/api/automation/ready`, then open Automate in
Canvas and verify the Dashboard, Events and Templates load with the existing
backend. Verify a synthetic event through completion in an isolated runtime
before enabling Jira routing. Never send raw Jira payloads directly to a prompt.
Roll back by setting `automation.enabled: false` and using the direct runtime forward.
The coordinator and its PostgreSQL checkpoints remain authoritative.

Pause job execution while continuing to accept signed deliveries by setting `coordinator.active: false` in the
production values. To stop the runtime too, set `runtime.replicas: 0` after
work drains. Argo CD self-healing reverts manual scaling.

### Jira workspaces in Canvas

Select the Jira key in the OpenHands workspace picker. On the first run,
the coordinator initializes a separate Git checkout under `/workspace/<key>`
and registers it through `POST /api/workspaces`. Triage, planning, revisions
and advisory retries use that same path. Each run has its own conversation
ID and carries the Jira key, stage, model profile and source revision as tags.
Existing conversations keep their original paths. Headless Codex runs outside
Canvas. Use Jira for reports, clarification replies and approvals.

The 5 GiB workspace PVC holds one copy of the approved source per ticket.
Monitor free space. Retrying preserves working files. An unmanaged directory
or a different pinned revision blocks setup. Inspect and archive the previous
checkout before an operator starts a fresh run. Never reset a waiting run
automatically. Saved workspace settings live on the 1 GiB runtime state PVC.
Separate directories organize work within one trusted server. Users with
terminal access can reach other directories. Keep autonomous execution
limited to the reader profile. Durable workflow state lives in PostgreSQL.

Credential rotation uses `gitops/production/secrets/software-factory.enc.yaml`.
Restart the runtime after rotating its authentication key. Inference and
management keys have separate lifetimes; their expiry monitoring remains part
of the coordinator rollout.


## SCRUM-1 local review on 2026-12-26

Codex returned changes_requested at 8ca533c. A tenant membership row carries
no verification proof. The optional direct Telegram provisioning route in
app/api/onboarding_jobs.py requires its feature flag but does not require the
verified session used by WhatsApp. Define trustworthy evidence for each grant
and test missing evidence, revoked roles and tenant isolation. Review platform
administration separately. This was a source-only architecture review using
the earlier brief. The remote planning stage was unavailable during this run.

## Hybrid pilot on 2026-12-26

After the tunnel reopened, Qwen planning ac34c52f-f862-4ec4-aace-be995f08f76c
returned an assistant message. The operator recovered the plan and verified
that the corrected adapter reproduced the same report. Codex architecture
review df768f78-1276-486a-b251-a63e12ecaf72 requested changes to email matching,
verification evidence and session isolation. See SCRUM-1 comment 10004.
The handoff was supervised. No coding or deployment followed.

## Jira stage reports and identity

An organization admin can create **Ristoh Software Factory** in Atlassian
Administration → Directory → Service accounts. Give it Jira access and a
SCRUM project role with Browse Projects and Add Comments. Check inherited
group permissions. Add Transition Issues only when enabling workflow transitions.
Select Create credentials → OAuth 2.0 and choose read:jira-user for the
identity check, read:jira-work for duplicate checks and write:jira-work for comments.
Limit the account itself to reporting permissions.

Run `sops gitops/production/secrets/software-factory.enc.yaml` and append
this item under spec.secretTemplates, substituting the actual values.

```yaml
- name: factory-jira-reporter
  type: Opaque
  stringData:
    JIRA_OAUTH_CLIENT_ID: "<client ID>"
    JIRA_OAUTH_CLIENT_SECRET: "<client secret>"
    JIRA_CLOUD_ID: "<site UUID>"
    JIRA_FACTORY_ACCOUNT_ID: "<service account ID>"
```

Supply these variables only to the trusted publisher. Each publication uses
[Atlassian client credentials](https://support.atlassian.com/user-management/docs/create-oauth-2-0-credential-for-service-accounts/)
to obtain an hour-long token in memory. Preview requires no credentials.
Keep workflow administration credentials separate.

Prepare one reviewed JSON summary per stage. Never submit raw events or credentials.

```json
{
  "stage": "architecture_review",
  "engine": "codex",
  "model": "gpt-6.3-astra",
  "revision": "8ca533c",
  "run_id": "df768f78-1276-486a-b251-a63e12ecaf72",
  "source_conversation": "ac34c52f-f862-4ec4-aace-be995f08f76c",
  "summary": "Membership alone does not establish verified provisioning.",
  "action": "clarify",
  "decision": "Who grants platform administrator access?"
}
```

Preview with `factory/.venv/bin/python factory/publish_report.py SCRUM-1 report.json`.
Append `--publish` to post. The publisher checks the account ID and skips
existing reports by that account with the same run ID on the issue. Serialize
publication. OpenHands runs use their conversation UUID as run_id. Codex links
only to its supplied OpenHands input. Links require the UI forward on 53000 and
the connected runtime. Actions are none, clarify, approve and revise.

The cluster publisher handles reports automatically for opted-in work.
The earlier supervised runs and their comments are not imported as approvals.

## Preparing Jira evidence

Before moving an issue to Ready for agent, the authorized approver checks
that the story, linked requirements and all attached files can be processed by
the configured providers. The coordinator fetches up to four directly related
SCRUM issues (parent, links, smart cards and mentioned keys). It skips moved
or restricted issues. Each description is capped at 3,000 characters.
Agents receive no Jira credentials. Summarize decisions in the story and
shared engineering documents so a new run does not depend on a private chat.

Moving a ticket to **Ready for agent** authorizes processing all attachments
present when the worker first reads it. No attachment comments are needed.
Review the files first and remove secrets, personal details and unapproved
customer data. Files on linked tickets are excluded. Later additions need
a new run.

The queued worker downloads one file at a time from Jira. It checks declared
and streamed size against Helm `coordinator.attachmentMaxBytes` (environment
`FACTORY_ATTACHMENT_MAX_BYTES`, default 100,000,000 bytes). There is no file
count or total byte cap. Identical content is processed once per snapshot
using SHA-256. The index refers duplicates to the first successful ID.
Failures, unsupported formats and size skips appear in the Jira report.
A large batch can delay the next ticket.

UTF-8 text and Markdown are retained for detail reads. PDF extraction covers
all pages with selectable text, within the decoder time, memory and output
limits. There is no OCR. PNG, JPEG and up to eight sampled MP4 frames without
audio go to headless Codex as a normalized image. Only the resulting description
is available for visual detail reads. Never infer unseen interactions.

Agents initially receive up to 4,000 characters of combined previews.
OpenHands can call the repository tool with `attachment="index"` or a numeric
ID string and a one-based `page`. Codex can request the same evidence via
`request_sources` with `{"attachment":"13","page":2}`. Reads return about
16 KB at a time. Attachment data is untrusted and may reach model providers.

PostgreSQL retains preview text, snapshot ID and warnings. Extracted evidence
and the index persist on the coordinator and runtime PVCs under
`/work/evidence/.evidence-<key>-<snapshot>` and
`/workspace/.evidence-<key>-<snapshot>`. Monitor both PVCs. Removing a Jira
file does not remove existing snapshots or conversation records. Treat these
volumes as sensitive. Original media downloads and signed URLs are discarded.

## Clarification and rollout

When triage or planning returns needs_input, headless Codex receives the
same shared rules, Jira evidence, recent reports and access to pinned source. A complete
technical answer permits one new conversation for the original stage with
advice explicitly marked as a proposal. This can spend one additional stage
budget. Each Codex source request starts another bounded CLI invocation.
Partial advice sends outstanding questions to the operator. If advice fails,
the original questions remain. A second request for input goes directly
to Jira. Only architecture review can request approval and only the designated
human can grant it. Interrupted paid work still requires operator inspection.

After merge to main, verify the deployed bundle revision and pod readiness
before the SCRUM-1 comparison. A webhook replay alone cannot migrate an
existing waiting run to a different revision. Preserve its checkpoint and
use a fresh comparison issue with the same requirements and approved evidence,
or arrange an explicit operator-reviewed restart. Compare human questions,
source citations, video coverage, duration and model spend. Do not copy
approval commands from an earlier run.

## Planning and triage safeguards

The initial SCRUM-1 run consumed 20 actions. Git rejected workspace ownership,
then found an empty repository. The pilot source was in a nested directory.
Subsequent reads were mostly distinct, so repeated-action detection alone
could not solve this. A later refusal was marked finished by the runtime.

The runtime init container builds a Git snapshot as the Agent Server UID from
regular source files in the release bundle. It excludes symlinks, secrets,
private files and factory code from the checkout. The Agent Server loads the
reader extension via `--extra-python-path` and `--import-modules` from the
read-only volume. The coordinator and runtime restart on managed bundle
changes. With an external ConfigMap, restart both after updating the bundle.

The coordinator supplies a file inventory and initial excerpts from up to
ten matching files. The OpenHands `repository` tool uses SDK Grep and File
Editor executors restricted to literal searches and numbered views of the
ticket's immutable base. It returns at most 100 paths or 150 lines, capped at
24,000 characters per call. Draft edits in the writable checkout do not
change evidence. The existing iteration and cost limits apply. The Codex
adviser and architecture reviewer can each request three rounds of up to
six searches and six reads from coordinator Git. Coding and QA remain manual.

### Native Oracle evaluation

The pinned SDK's `AskOracleTool` resolves a saved LLM profile named `oracle`
and sends a question and optional context to its generation API. The offline
contract test covers a successful call and a missing profile. The headless
Codex reviewer uses a ChatGPT-authenticated CLI, structured verdicts and a
loopback endpoint in the coordinator pod. Making it an Oracle profile would
require an authenticated model adapter across pods, explicit evidence
transfer and limits on calls. Keep the existing coordinator handoff so the
runtime receives no reviewer credentials and Jira retains the approval gate.
No additional inference profile is enabled.

## Headless Codex operations

On a fresh installation authenticate the GitOps-managed reviewer once.
The existing codex-home claim retains its login across restarts.

```bash
export KUBECONFIG="$PWD/local-docs/production-kubeconfig"
kubectl --server=https://127.0.0.1:16443 -n software-factory \
  rollout status deployment/codex-reviewer
kubectl --server=https://127.0.0.1:16443 -n software-factory \
  exec -it deployment/codex-reviewer -c reviewer -- codex login --device-auth
```

Complete the device prompt privately. Check with the same exec command and
`codex login status`. Sign out with `codex logout` before retiring this runner.
Keep pod exec, PVC access and workload administration limited to trusted
operators. Anyone with these privileges could act as the signed-in user.
The node-local volume survives pod replacement on the same node. Loss of
that node can require a new login. Only the coordinator's Jira endpoint
has public ingress. The Codex listener binds to pod loopback. Kubernetes
network policies apply to the shared pod, including its access to PostgreSQL.
Only the coordinator container receives the database credentials.

The install step checks the pinned Linux x64 package against its SHA-512
before unpacking. Update the artifact URL and checksum together.

## Cluster launcher operations

The production Argo CD Application loads `values-launcher.yaml` followed by
`values-production.yaml`. The latter enables in-cluster Canvas. The runtime and
the reviewer/coordinator pod operate without the UI, tunnel or laptop.

The deployment workflow generates `factory-bundle-gitops` from the last commit
affecting the allowlisted factory inputs. The repository and delivery branch
are public. Never add private data to these inputs. The bundle contains
selected code, instructions and locked dependencies. It excludes local edits.
Argo CD applies it using server-side apply before the workloads. The old
manually applied `factory-bundle` remains available for rollback.

A bundle change restarts the reviewer/coordinator pod. Check for active work
before merging. An interrupted run or a ticket pinned to an earlier revision
requires operator reconciliation. Do not retry model calls blindly.
Keep the existing claims and leave the old Helm release intact during adoption.
Uninstalling that release can delete resources now managed by Argo CD.

The delivery workflow builds Canvas from factory/ui, publishes it to GHCR
and pins the digest in the delivery branch. Ensure the namespace's ghcr-pull
Secret can read the package. Canvas has no public ingress. It uses 100m of
the original reviewer CPU allowance. Total limits are 3 CPU and 4002 MiB.
For a local-only UI, disable ui.enabled and restore reviewer.cpuLimit to "1".
During initial adoption the reviewer must release 100m before the UI can start.

### Phase 1 webhook cutover

Before merging the delivery change, drain the previous launcher and resolve
waiting runs where possible. Create a dedicated login and database on the
existing production PostgreSQL cluster using an administrator connection.
Use `psql` with a secure interactive password prompt.

```sql
CREATE ROLE factory_runner LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE;
\password factory_runner
CREATE DATABASE software_factory OWNER factory_runner;
REVOKE ALL ON DATABASE software_factory FROM PUBLIC;
```

Check that the role has no access to customer tables or inherited grants.
The coordinator installs its tables and PgQueuer in this database on startup.
Use the primary service directly for PostgreSQL notifications.

Create a private SOPS-managed Secret named `factory-webhook` in
`software-factory` before rollout. Keep it outside the public delivery bundle.
Only the coordinator container needs these keys.

- `FACTORY_DATABASE_URL` — `postgresql://factory_runner:<encoded-password>@production-postgres-rw.customer-service-production.svc:5432/software_factory?sslmode=require`
- `JIRA_WEBHOOK_SECRET` — a dedicated random signing secret, also entered
  in the Jira webhook configuration. Keep the existing Jira OAuth credentials.

Point `coordinator.webhookHost` (proposed default `factory.ristoh.co.ke`) at
the production Traefik ingress. Verify DNS, TLS issuance and an unsigned POST
returning 401. Only the exact webhook path is exposed. Verify that Traefik and
the database pods match the network policy selectors. Canvas stays private.

In [Jira Cloud webhooks](https://developer.atlassian.com/cloud/jira/platform/webhooks/)
register `https://factory.ristoh.co.ke/webhooks/jira` with the signing secret,
JQL `project = SCRUM`, request body enabled and events for issue creation,
issue updates and new comments. Include comments on Needs input issues.
The receiver verifies the raw body signature and deduplicates by
`X-Atlassian-Webhook-Identifier`. It ignores other projects and factory
events. The event and queue job commit together before acknowledgement.
Approval authority comes from Jira's current issue, changelog and comments.

Start with `coordinator.active: false` for a staged rollout. Confirm a signed
test delivery appears once in `jira_events` before enabling processing.
Review any accumulated work first. On restart, legacy /work/runs/SCRUM-*.json
checkpoints are imported only for missing rows. Protect that PVC like Jira
data. PostgreSQL owns subsequent checkpoints. A revision mismatch stops
progress for operator review. The separate codex-home PVC stays private.

### Recovery

PgQueuer wakes on database notifications and checks queued work locally
after a timeout. Transient processing failures get up to five attempts with
exponential backoff. Exhausted jobs are held. An interrupted paid stage
requires investigation to avoid duplicate charges. Check OpenHands and Jira
before taking action. Check for lag and failures in the factory database.

```sql
SELECT issue_key, received_at, attempts, last_error
FROM jira_events WHERE completed_at IS NULL ORDER BY received_at;
SELECT key, stage, phase, updated_at FROM workflow_runs ORDER BY updated_at DESC;
```

If delivery never reached PostgreSQL, there is no scheduled reconciliation.
Check Jira delivery logs and replay the affected key after correcting the
cause. Use the same command for a held job. This creates a fresh event and
preserves the original failure record. Closed runs stay closed. A replay
cannot override an approval, blocked run or stale revision.

```bash
kubectl -n software-factory exec deployment/codex-reviewer -c coordinator -- \
  bash -ec 'cd /tmp/repo
    export PYTHONPATH="/work/$(sha256sum /bundle/requirements.txt | cut -d" " -f1)"
    python factory/jira_events.py --replay SCRUM-1'
```

For local verification set `FACTORY_TEST_DSN` to a disposable PostgreSQL 16
database named `software_factory` and run
`uv run --project factory pytest -c factory/pyproject.toml factory/tests -q`.
The integration test creates and drops its own schema. Jira and model calls
are mocked.

### Canvas model configuration

The launcher overlay in `helm/software-factory/values-launcher.yaml` sets
`coordinator.canvasProfiles`. On coordinator startup, the chart runs
`files/profiles.py` against the agent server. It updates the Factory OpenRouter
provider connection from the existing inference Secret and activates Haiku.
Qwen is available for manual selection. Reserve these profile names for Helm.
A restart reapplies the configured default. Removing a name from the overlay
does not delete it from the server. After rotating the inference Secret,
restart the coordinator to refresh the connection. Profile setup errors are
logged and do not prevent webhook intake.

Canvas uses the active profile for interactive chats. For automation, set
`profile` in `factory/stages.json` to a key in `coordinator.canvasProfiles.models`.
The SDK selects that profile explicitly for each remote launch. An unavailable
profile blocks the run. Changing a model under a stable key requires only
the Helm rollout. Changing stage assignments requires refreshing the bundle.

Helm manages two reserved agent names. `factory-reader` has only the
read-only repository tool for triage and planning. `factory-worker` has terminal, file
editor and task tracker access for explicitly invoked coding and QA.
The Jira loop still stops at approval. Codex review uses its separate login.
The coordinator drops the inference key after profile setup. The supervised
local delegation experiment still needs its own inference key.
Keep the backend session key separate from provider credentials.

## Manual development and testing

### Run a workstation Codex review

The following command uses the Codex CLI and ChatGPT login on the machine
where you launch it. It runs a single review outside the Jira workflow.

```bash
codex login status
factory/.venv/bin/python factory/run_stage.py architecture_review brief.md \
  --conversation-id "$(uuidgen)"
```

Use a trusted checkout. The CLI runs read-only with approvals disabled, without
user config, memory, web search or nested agents. Read-only still permits file
reads. Use a clean checkout without local secrets for untrusted tasks.
The UUID correlates the report. Codex sessions are ephemeral.
Capture stdout as JSON. Exit 0 means the review approved, 3 requires changes
or human input, and 2 pauses on CLI, login, quota or report errors. There is
no automatic paid fallback. Resolve the cause and rerun with a fresh ID.
The stage command does not schedule work, retry, or automatically post to Jira.

### Run one OpenHands planning stage

This command uses the configured remote runtime and the trusted workstation
checkout. Set `OPENHANDS_RUNTIME_URL` and `OPENHANDS_RUNTIME_API_KEY` first.

```bash
export LITELLM_LOCAL_MODEL_COST_MAP=True OPENHANDS_SUPPRESS_BANNER=1
factory/.venv/bin/python factory/run_stage.py planning brief.md \
  --conversation-id "$(uuidgen)" \
  --source app/onboarding_jobs.py:209-244 \
  --source app/adapters/postgres.py:2003-2011 > result.json
```

Check outcome even when execution_status is finished. Only success exits
zero. A valid response can still contain factual errors. Review the evidence
before acting. OpenHands exits 1 on failure and 2 for blocked or needs_input.
Codex exits 2 when paused and 3 for changes or questions. Reconcile existing
runs before using a new ID. SDK stuck detection and per-run limits remain on.

Preview a sanitized blocked or failed OpenHands notice with
`factory/.venv/bin/python factory/publish_report.py SCRUM-1 result.json --failure`.
Add --publish from the trusted reporter environment after checking the preview.
This requires a single JSON object. Raw reports, traces and tool responses are
excluded. Use a reviewed clarification report for needs_input. No automatic
retry, posting, or issue transition occurs.

### SCRUM-1 workflow experiment

`factory/workflow_pilot.py` is a repeatable comparison using a fixed SCRUM-1
brief and source ranges. It lets an operator compare models or SDK delegation
without changing a live ticket. The Phase 1 coordinator uses `jira_events.py`
and `launcher.py` and never invokes the pilot.

The opt-in probe uses the pinned SDK's WorkflowContext and TaskManager to
run a named child from a fixed workflow script. The operator owns the script.
A tool-free local parent delegates without a parent LLM call. This is separate
from the deployed OpenHands UI and has no Jira write or coding path.

Provide `OPENROUTER_API_KEY` for the OpenHands steps. Without a model
override, the pilot also needs `OPENHANDS_RUNTIME_URL` and
`OPENHANDS_RUNTIME_API_KEY` to resolve the configured profile. Create the
private checkpoint directory once and repeat only the Python command to
advance one step at a time.

```bash
export LITELLM_LOCAL_MODEL_COST_MAP=True OPENHANDS_SUPPRESS_BANNER=1
pilot_dir=$(mktemp -d)
factory/.venv/bin/python factory/workflow_pilot.py "$pilot_dir"
```

Inspect the saved result after each step. Only proceed on success or an
explicit request for one revision. Codex stages use the existing ChatGPT CLI
login. A failed stage or request for input stops the probe. Do not retry
against a fresh directory without reconciling prior work. An orphaned
.started file requires operator investigation. Keep directories private,
never accept checkpoints from an agent and remove them after investigation.

SDK 1.67.0 lets registered child definitions set distinct models, iteration
limits and budgets. The dynamic workflow starts fresh tasks and does not
expose task resumption. It is not a durable Jira subscription. The local
files demonstrate a handoff across process restarts only. They are not
replicated or intended for production. The reviewed revision, one-cycle
revision limit and final human approval stop are pilot code. The probe stops at the approval boundary and cannot consume Jira replies.

Live delegation worked. Qwen returned malformed output or requests for input
even with a specified React picker. Independent ChatGPT-authenticated Codex
review of the earlier proposal requested explicit tenant-bound verification
and denial pending reverification for missing evidence. The test suite
exercises the revision and approval boundaries with fixtures. No live
end-to-end approval or restart of a Kubernetes pod was attempted.

- https://developers.openai.com/codex/auth
- https://developers.openai.com/codex/noninteractive
- https://docs.openhands.dev/sdk/guides/agent-dynamic-workflow.md

### Compare models with the cluster reviewer

For a fresh comparison use a separate directory per model. Keep the same
directory and override across steps. Use the existing factory environment
with the OpenRouter inference key for the OpenHands steps only.

```bash
export LITELLM_LOCAL_MODEL_COST_MAP=True OPENHANDS_SUPPRESS_BANNER=1
pilot_dir=$(mktemp -d)
factory/.venv/bin/python factory/workflow_pilot.py "$pilot_dir" \
  --model openrouter/anthropic/claude-haiku-4.5 --cluster-review
```

Each invocation runs one step. The cluster option uses the existing Codex
review schema and a serialized, tool-disabled review of source excerpts.
It sends the proposal over stdin and never copies a laptop login to the pod.
With `--cluster-review`, only the Codex step uses the cluster. The pilot
still runs OpenHands and stores its files on the operator machine. It uses
`kubectl exec` through the operator tunnel. Keep the tunnel open during
manual cluster reviews and avoid concurrent use of the automated reviewer.
