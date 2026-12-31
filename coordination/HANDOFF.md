# R4 GPT ↔ dot Handoff Protocol

Coordination branch: `coordination/r4-bug-review-hub`
Initial engineering baseline: `53ee62805e8380439241b1a5d31acd5ec929adc2`

## Purpose

Use GitHub as the shared source of truth for engineering handoffs, bug status, review evidence, and decisions. Chat windows do not automatically message one another; participants must read and write to this shared repository record or its linked issues/PRs.

## Roles

- GPT: triage, priority, cross-module technical decisions, independent review synthesis, and final acceptance.
- dot: implementation, focused tests, commits, build artifacts, and engineering integration.
- DA-001: independent market-data review.
- DA-002: independent quantitative/algorithm review.
- DA-003: independent Windows/software QA review.
- User: approves material scope changes, production changes, paid data subscriptions, and release decisions.

## Required handoff packet

Every submission must state:

1. Bug ID(s) and task ID.
2. Exact base branch and full base SHA.
3. Exact resulting commit SHA (or explicitly "not committed").
4. Changed-file list and concise diff summary.
5. Root cause and reproduction steps.
6. Focused test commands and raw logs.
7. Full regression counts, preserving known failures.
8. Artifact names, sizes, and SHA256.
9. Data/database impact and rollback plan.
10. Requested reviewer and precise review questions.

## Workflow

1. GPT records/updates a bug in `coordination/BUG_REGISTER.md`.
2. dot reproduces before fixing and posts the proposed minimal patch on a dedicated branch or PR.
3. The relevant DA specialist reviews the exact commit and evidence, then appends a dated entry to `coordination/REVIEW_LOG.md`.
4. dot addresses review findings in a new commit; never rewrite history or erase original failure evidence.
5. GPT records the final decision and updates the bug status. Only GPT may set `CLOSED`.
6. Production merge, production configuration changes, database migration/promotion, paid subscriptions, or release approval require explicit user/GPT authorization as applicable.

## Communication rules

- Do not rely on chat history as the sole record.
- Do not claim automatic cross-chat messaging. Check this repository record for the latest handoff.
- Use concise six-field status reports: baseline SHA; completed; test result; blockers; reviewer needed; next action.
- P0: notify immediately. Other status updates: every three hours when active.
- If the branch head differs from the stated baseline, stop and reconcile before applying a patch.

## Protected invariants

- No direct merge to `main` without explicit approval.
- No production config edits without approval.
- No deletion or weakening of failing assertions.
- No modification or replacement of original historical databases.
- Keep AUDIT_ONLY databases out of runtime scans.
- Keep all 72 conflicting code candidates isolated.
- Do not promote the 64 unverified A-share securities to production scans.
- Do not treat synthetic tests, CI, or structural validation as real-market validation.
- LWR=14 remains a candidate, not a locked production parameter.
- Do not begin mobile development under the current scope.

## Current handoff snapshot

- Engineering baseline supplied by project owner: `53ee62805e8380439241b1a5d31acd5ec929adc2`.
- Current known blocker: US real daily bars unavailable in the tested Yahoo batch; DA-001 to assess lawful providers and actual entitlements.
- Known algorithm failure: original LWR sensitivity assertion remains failing; DA-002 review required.
- Windows CI/packaging evidence: reported passed for build and CI isolation; DA-003 must separately confirm physical clean-machine behavior.
- Data restrictions: 64 A-share securities remain pending; 72 conflicting code candidates remain isolated.


## Active Windows QA handoff — BUG-R4-005

- GitHub issue: https://github.com/dapeng1127/daxia-ai-stock/issues/2
- Specialist reviewer: DA-003
- Fix/reproduction owner: dot
- Severity/status: P1 / IN_PROGRESS
- Baseline EXE SHA256: `6a4fd7f75c4053c8ba3374ac8fcc4258452f12605f0688d8c39de6757a10b423`
- Required first action: reproduce paired interactive normal-PATH and restricted-PATH launches with the same binary in fresh directories; capture complete process evidence and a newly generated self-test report. Root cause must be established before patching.
- After any minimal fix: submit exact SHA and logs to DA-003 for independent retest. GPT alone may close the bug.


## Active consolidated remediation dispatch — after REVIEW-R4-20261231-901

Engineering baseline remains `integration/v3.6-r4-20261230@53ee62805e8380439241b1a5d31acd5ec929adc2`. Latest DA-001/002/003 review evidence is in `coordination/REVIEW_LOG.md`; source review submission SHA: `6e3f4b4dd4614292254c0823d3a519ff23205daa`.

### dot action queue
1. **P0 BUG-R4-004 / Issue #3 / DA-001 review:** first freeze/hash the 72 conflict list and read-only DB snapshot. Reproduce full production path including persistence, restart, migration, CSV import and scan-pool rebuild. Prove the 72-item intersection with runtime scan pools is empty. Root cause before patch. No remap, merge, release, or database writes.
2. **P1 BUG-R4-005 / Issue #2 / DA-003 review:** reproduce paired same-binary normal-PATH and restricted-PATH launch tests in fresh directories; capture full progress, stdout/stderr, exit code, process/window evidence and newly generated report. Do not stop prematurely.
3. **P1 BUG-R4-003 / DA-001 review:** produce 64-row per-security identity evidence, raw source OHLCV, volume units, adjustment factors, date coverage and gap reconciliation; preserve AUDIT_ONLY.
4. **P1 BUG-R4-001 / DA-001 review:** establish lawful provider/account entitlements and retrieve real daily bars for 20 representative US securities. No paid plan without user approval; no rate-limit bypass.
5. **P1 BUG-R4-002 / DA-002 review:** retain original LWR assertion/log; export per-period intermediate values for 12/14/16, run all distance checks separately, establish formula/root cause, then test on real historical data. LWR=14 remains candidate only.

### Review and closure
- DA-001 reviews 004, 003, 001.
- DA-002 reviews 002.
- DA-003 reviews 005.
- dot supplies exact base/result SHA, changed files, focused/full logs and artifact SHA256.
- GPT adjudicates all specialist reviews and alone closes bugs.
- Work in priority order P0 first; parallel evidence gathering is allowed only where it does not touch the same files/data.
- No production/main merge, production config change, historical DB modification, or formal release without explicit approval.
