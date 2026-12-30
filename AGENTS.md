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
