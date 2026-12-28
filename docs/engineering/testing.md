# Engineering checks and pilot lessons

Use repository paths and symbols verified in the supplied revision. Record the
revision, checks actually run and gaps. Prefer existing dependencies and explicit
database columns. Keep UI and API validation consistent.

Test the failure path alongside success. For authorization, test missing identity,
wrong role, wrong tenant, revoked role and stale sessions directly against the API.
For asynchronous work, test retries, duplicates and process restart against real
disposable storage. Use mocked providers for routine CI. Keep paid tests opt-in.

Run targeted Python and frontend checks during changes. Follow AGENTS.md for
both browser QA channels. A worker without containers reports that limitation.
Full CI must cover the proposed commit before human merge.

SCRUM-1 showed why line references need checking. A composite key can allow
multiple memberships. A successful membership lookup can still admit the wrong
role. Inspect negative examples for each proposed authorization rule. Reserve
time for the final report. An interrupted investigation is incomplete.
