# Project guidance for Codex agents

## Dependency policy

- Prefer established libraries over custom code.
- Before adding a dependency, check that it has recent releases and no known critical
  vulnerabilities in the package/security sources available at the time of the change.
- Keep validation behavior consistent across backend and frontend whenever both layers
  validate the same user input.

## Database fields policy
prefer explicit fields over fields stored in jsonb fields

## Python docstrings

- Add a concise docstring to every Python class, function and method you create
  or modify, including private helpers, nested functions and tests.
- Explain the purpose and any non-obvious behavior, side effects or constraints.
  For tests, describe the behavior being verified. Avoid restating the signature.
- Update existing docstrings when behavior changes.

## Local validation policy

- After each completed onboarding change, run both browser QA channels with
  `bash scripts/run-browser-qa-all.sh`; a single channel is not sufficient.
- Install the repository pre-push hook with `bash scripts/install-git-hooks.sh`.
  Every push must pass both suites. Do not bypass the hook to push failing tests.
- Run relevant unit/frontend tests during editing as well. Report checks that
  could not run; do not claim that local success confirms GitHub CI success.

## Pull request identity

- Create pull requests as the installed `en-codex` GitHub App. Verify the app
  slug and repository permission before creation and confirm the resulting
  author is `en-codex[bot]`. If unavailable, ask before using a personal account.
- Use a short-lived installation token scoped to this repository. Keep signing
  keys and tokens out of Git, logs and PR text.

## Pull request branch policy

- Check the current branch's pull request status before committing or opening a PR.
- Reuse the current feature branch when it has no PR or its PR is still open;
  update the existing open PR rather than creating a duplicate. Do not ask for
  branch confirmation in these cases.
- If the current branch's PR has been merged, fetch the latest remote main and
  create a new feature branch from that updated main, then create a new PR.
  Preserve pending local changes when switching branches.
- If the PR was closed without merging, ask whether to reopen it or create a new PR.
- If the user explicitly instructs which branch strategy to use, follow that instruction.
- Keep unrelated or untracked local files out of commits unless the user explicitly asks
  to include them.

## Engineering context and decisions

Read docs/engineering/{product,architecture,decisions,testing}.md for project
context. Verify claims against the task revision. For material choices compare
alternatives, recommend one, cite evidence and describe trade-offs. Proceed on
reversible engineering choices. Escalate unresolved business rules, changes to
privilege boundaries and destructive operations with a recommended answer.
Respect prior approvals. Keep new proposals distinct from accepted decisions.

## Creating and updating Jira stories

When an employee uses Codex to create or update a Jira story, use their
authenticated Jira account. Add the `codex-assisted` label once, preserve
existing labels and verify the label after saving. On creation, leave the
employee as reporter. On updates, preserve the existing reporter unless the
user explicitly requests a change.

Write the summary and description so an independent agent can pick up the
story without this chat, local files or a briefing from the author. On every
create or update, check related work and preserve existing requirements and
decisions. Incorporate relevant clarifications from comments into the description.

- Identify the user, problem, desired outcome, current behavior and impact.
  Include reproduction steps or dated, sanitized evidence with the environment,
  time zone and links to relevant issues, code, documentation or dashboards.
- Define scope, exclusions, constraints, dependencies, permissions and existing
  components to reuse. Separate verified facts from hypotheses and proposals.
  Record unresolved decisions, who can resolve them and what they block.
- Give numbered, observable acceptance criteria covering the happy path,
  relevant failures, privacy and regressions. Specify how to validate them,
  including fixtures, commands or queries, expected results, and any rollout,
  monitoring and rollback steps. Never include secrets or customer data.
- Read back the saved story and check that a new agent can locate the work,
  implement it and verify completion from the description and linked sources.
  Keep the combined key, summary and description within the factory's 12,000
  character limit (`factory/launcher.py`). Changing the brief during a run
  can pause it for operator review. Coordinate such edits with the operator.
  Leave selection for execution to the authorized user.

## Capture decisions for independent agents

When a discussion settles a material decision, carry the outcome, rationale,
date and source into the work product. Put feature-specific requirements and
visual acceptance criteria in the Jira description when authorized to edit it.
Record shared rules in docs/engineering/product.md, architecture.md,
authentication.md, data-model.md, infrastructure.md, security.md,
ui-conventions.md or testing.md. Link cross-cutting decisions from decisions.md.
Keep proposals and unresolved questions separate from approved requirements.
Never rely on chat history, private links or attachment access alone. Include a
short written description of relevant visual behavior and what remains unseen.
