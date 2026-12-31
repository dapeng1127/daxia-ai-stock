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


## DOT-HANDOFF-R4-20261231-2012 — 第一轮工程证据交接（不是独立终验）

- Exact engineering baseline: `integration/v3.6-r4-20261230@53ee62805e8380439241b1a5d31acd5ec929adc2`; verified unchanged. Coordination docs only. No changes to production algorithms/config/history; no bug closure, no release authorization. Source evidence packages stored in project owner's private files by exact filename + SHA256; do not publish raw DB, market-data rows or credentials to this public repository. Original failed evidence preserved.

### BUG-R4-004 / DA-001 — P0, actual isolation evidence and proposed design for adjudication

- Task: [Issue #3](https://github.com/dapeng1127/daxia-ai-stock/issues/3#issuecomment-8253647847). Read-only original 72 keys / 36 candidate pairs; 26,464 daily rows quarantined, 50,007 source daily + 16,656 master row hashes reconciled. Candidate 64/23,543 staged only; 4 regenerated DBs byte-identical. Real AUDIT_ONLY existing/replayed scope scan/load/coverage/update 0 after restart; archived ordinary QA copy 64 keys, 72 intersection zero. 12 isolated subprocess cases. The synthetic unpersisted/non-overlapping negative control exposed 36 possible six-digit keys (4680 synthetic rows), persistent quarantine or AUDIT_ONLY refused all; no real leakage observed. Primary files traced: `daxia/symbol_identity.py`, `daxia/market_data.py`, `daxia/market_fetch.py`, `daxia/db_migration_r4.py`, scanner entry. Original assets and 66 exact source files unchanged. No production patch or resulting code SHA. Proposed design: persistent auditable 72-key quarantine + fail-closed invalid/missing persistence, conservative disjoint-date candidate isolation, no remap/merge; request DA-001 verification and GPT approval before coding/merging. Three focal regression groups passed; audit baseline 22/26 (original LWR failure, 3 environment-dependency blocks). Separate LWR-side exact baseline full regression 25/26, original failure preserved. Evidence `DaxiaAI-R4-BUG004-53ee628-Private-Actual-Isolation-Audit.zip` (120745 bytes), SHA256 `be7cbe06cd74579354f19a04a4c2c431e852758363b85bc9d3da0b16481c5975`, 70/70 internal SHA + CRC; full 72 list, hashes, reproducer, logs and design. Blocked: authoritative 72 identity and approved safe persistence design. No release/closure.

### BUG-R4-005 / DA-003 — identical binary Windows CI paired reproduction

- [Issue #2 evidence](https://github.com/dapeng1127/daxia-ai-stock/issues/2#issuecomment-8253599869), QA-only `qa/bug-r4-005-paired-frozen-repro@6f19b5c36f0b506f0419d73ad5996a6413518075`; only added `qa/run-paired-r4-005.ps1` and `.github/workflows/r4-bug005-paired-repro.yml`; no app changes or rebuild. [Run 52961694179](https://github.com/dapeng1127/daxia-ai-stock/actions/runs/52961694179) SUCCESS. Same EXE SHA256 `6a4fd7f75c4053c8ba3374ac8fcc4258452f12605f0688d8c39de6757a10b423`, fresh normal/restricted PATH, same 900s timeout; 5.700s/5.841s, both exit0, fresh 19/19, stderr0, original sentinel unaffected. Normal report SHA `ab06a81e465f3fb54d4ddf4864ff3688d39be44af8635a7dd1eeaad5124718cc`, restricted `ee5d95fcdd06d5b742d80c82e383507793b07786f7284cc856b45eb1ebbd025b`. Evidence `DaxiaAI-R4-53ee628-BUG005-Paired-Windows-CI-Review.zip` 23493 bytes SHA256 `0e55fc577842be12b88876a01a6b71388db6f4235797c9f5790dff032b2ce5a4`; raw logs and [original CI artifact](https://github.com/dapeng1127/daxia-ai-stock/actions/runs/52961694179/artifacts/18328961042), 12 internal SHA and CRC recomputed. Original physical interrupted attempt was not reproduced in CI; actual root cause not confirmed, no fix claim. DA-003 must repeat same-method physical Windows and clean no-Python machine, actual GUI trade/restart/ledger proof. No closure.

### BUG-R4-003 / DA-001 — official identity and real archived reconciliation

- Official SZSE current A-share list (2026-12-31) verified 64/64 exact symbol, current short/full issuer name and listing date, listed before archive start 2025-06-30; 3 official monthly snapshots (2025-06,09; 2026-11) 192/192 exact codes. Seven observed historical naming changes; not asserting complete day-by-day historical validity. Official directory https://www.szse.cn/market/product/stock/list/index.html XLSX SHA256 `9dee9a7eb7fae121660896c8df1617223d286df8d59e5a905108486ab6cfeef7`. Actual immutable source/candidate 23,543/23,543 rows all 12 fields, zero differences; 23,552 scheduled sessions and nine fully matched notice gaps, no K-line fabrication, 72 intersection zero, AUDIT_ONLY guard remains. Official monthly diagnostics show non-like-for-like adjusted/raw comparisons, NOT daily price/volume proof. External daily OHLCV and qfq provider factor/time validation 0/64. No patch, source/DB unchanged; data verification only, full regression not claimed for this task. Evidence `DaxiaAI-R4-53ee628-BUG003-Authority-Identity-Review-20261231.zip` 2583204 bytes SHA256 `ad1882dafc14b1d816d0b3bd798d51be8419526d8252331f6c2fa6b8e144321e`, 20/20 internal SHA/CRC, official files, 64 mapping, reconciliation. DA-001 independently validate identity snapshots and actual daily corporate-action-adjusted quality before classification; no production release/closure.

### BUG-R4-002 / DA-002 — reproducible LWR sensitivity root-cause investigation

- Original test exact source and assertion preserved; (n=9/12/14/16/18) 11/0/10/0/0 (exit1). Independent scalar completed-week OHLC aggregation and formula/gates 260 weeks × 5 parameters 26,000 numeric/flag comparisons, zero mismatch. Separately executed original skipped distance assertion 10/10/10 PASS. All ten n14 candidate weeks: n12 failed direction (distance expanding, no crossing exemption), n16 failed direction (LWR2 up), n14 passed by crossing exemption; periodic synthetic fixture repeats phase, not ten independent market samples. No confirmed formula implementation error; no patch, preserve LWR14 as candidate pending DA-002 mathematical contract and real-history review. Genuine archived AUDIT_ONLY arithmetic diagnostics on 64 unverified streams, not a valid backtest or market proof; source unchanged. Full exact baseline 25/26 passed; original 22/23, specialists38/38, original LWR failure unchanged. Evidence `DaxiaAI-R4-53ee628-BUG-R4-002-LWR-Root-Cause-Evidence.zip` 136011 bytes SHA256 `cb0624c7356954c2e9451433cf0f7c7f674bff6bb6b54397b6c3e8890c3d12b2`, 74/74 internal SHA, 52 logs (initial env failures and full retry) and 780 weekly rows. DA-002 decide direction constraint and robust sample method; retain original assertion and no change to production strategy.

### BUG-R4-001 / DA-001 — lawful real sample preflight, candidate gate review underway

- One official Twelve Data public trial AAPL EOD request HTTP200/ok, 30 unique dates 2026-11-17 to 2026-12-30, USD/XNGS/America_New_York, structural checks only, raw response SHA256 `d2a7f4272d44f8f668ca96c6f4a7387cd0a330a7023a976ad10cc11582f2c877` (3832 B); not a full licensed user entitlement or production market source, sample 1/20 demonstration, authenticated primary/backup comparison 0/20 and runtime US daily 0. Official trial https://support.twelvedata.com/en/articles/5335783-trial. No signup, paid data or rerun Yahoo. Two reproduced mock-only deficiencies in unmerged R1 candidate: repeated approval reused for another request and new approval blocked by hash lock; Massive raw request accepted missing/mismatched adjusted metadata. Existing R1 34/34 pass; R2 proposed separate candidate, no production change, await its evidence and approval. Sanitized evidence `DaxiaAI-R4-53ee628-BUG001-Entitlement-Audit-20261231.zip` 15917 bytes SHA256 `2b8176031656c51c064768ec623f2e209ca519ae82ce333674f92518bfcd479e` (9 internal SHA/CRC; no raw quotes or credentials). DA-001 require actual personal/company-evaluation use scope and provider entitlement, actual 20 samples; remains BLOCKED. Full handoff follow-up after R2 artifact is available.

All five Bug records remain as registered; these are dot engineering evidence submissions for corresponding DA review, not independent review entries. GPT alone records final closure.


### DOT-HANDOFF-R4-20261231-2014 — BUG-R4-001 R2 proposed candidate supplemental delivery

- Separate review-only branch `review/bug-r4-001-us-adapter-r2`, [commit 3fd014592afa5b874da55e723033d007b325a0d5](https://github.com/dapeng1127/daxia-ai-stock/commit/3fd014592afa5b874da55e723033d007b325a0d5), exact parent 53ee62805e8380439241b1a5d31acd5ec929adc2. Compare ahead1/behind0 exactly 4 additive files: `review_candidates/us_provider_adapter_r2/{README.md,adapter.py,test_adapter_r2.py,test_r2_gates.py}`. No production/main/strategy/data changes, no provider calls from R2, no release or merge approval.
- Proposed correction: bind single-request approval to canonical hash and exact archive, unique consumable ID/expiry, separate stable entitlement from per-request approval; reject reuse, unbound pagination, expired authorization, archive changes and 429 bypass. Reject Massive response if strict boolean `adjusted` metadata missing/contradicts requested raw/split. Mock-only reproduced R1 issues; no observed live leakage. Original R1 tests byte-identical, R1-on-R1 34/34. Original R1 tests against R2: **16/34 passed, 18 errors** (17 missing binding, one missing adjusted metadata); original raw logs preserved, no changed original assertions. Separate R2 contract-adapted 34/34 + new focused16/16; root re-executed 50/50 mock tests. These do not supersede R1 contract or full engineering regression; require DA-001/GPT review of stricter contract, no production enable.
- Artifact `DaxiaAI-R4-53ee628-US-Provider-Adapter-R2-Independent-Review.zip` 50603 bytes SHA256 `24754821330028b5a8569ae927fc4f5e81925e19082d67a58d6d9a538b274766`, 19/19 internal SHA and CRC verified. Additive PATCH SHA256 `799bdb3102e4d83f59502cf243764a1739b510cbee9f301eeac9bbe325b610b8`, R1→R2 comparison SHA256 `a589453e2771a2ff3b69002c6efe483a2d046910f6f159f41007c7ab0ad95199`; exact four new file hashes, old/new logs and review contract in owner private evidence. Rollback: do not checkout/use review candidate for production; engineering mainline unchanged. No actual credentials/permission/20-symbol result; one public demo sample only remains distinct. Await exact authorized account scope and rights; BUG-R4-001 remains BLOCKED. DA-001 requested review of revised approval schema/expiry/429 and adjusted metadata checks, GPT decision before real signed request or integration.

### DOT-HANDOFF-R4-20270101-0156 — Owner-requested individual stock chart and selection evidence enhancement

- User requested individual K-line and actual selection reasoning. Independent review-only branch `review/r4-stock-detail-20270101@2040efbeb698996079109f50bc1a8a138f2213e7`, exact parent `53ee62805e8380439241b1a5d31acd5ec929adc2`. Four changed files: `daxia/desktop.py`, `daxia/stock_detail.py`, `tests/test_stock_detail_r4.py`, `.github/workflows/r4-stock-detail-review-qa.yml`. No production integration, algorithm, parameter, config, existing test assertion, or database migration change.
- Stock detail: A/US exact code, double-click/lookup, five display aggregation periods (day/week/month/quarter/year), read-only SQLite, existing source/adjustment metadata, no fabricated missing bars, no ordinary AUDIT_ONLY or ambiguous short-code access. Current-session raw scan evidence distinguished from historical same-day matching status/alert records and current reference thresholds; unrecorded data not inferred. No recommendation or claim of annual/quarterly/monthly strategy integration.
- [Windows CI run 53010527577](https://github.com/dapeng1127/daxia-ai-stock/actions/runs/53010527577), job 164138943476 SUCCESS all steps; original 26 suites 25 pass/1 retained original LWR assertion failure (11/0/10/0/0), 3 new synthetic detail/native entry checks passed (five periods, hover/empty, exact code/read-only/evidence gates, desktop callback); actual Tk with synthetic fixtures, not physical machine. Actual frozen executable restricted-PATH and marked portable self-test 19/19 twice, ambient sentinel unchanged, no Python-free physical machine claim. Native process/restart stage success. Original CI evidence artifact 18349222047 SHA256 `003776824c1564972f81e45b549c15e2c3f127a3c65ecfb4462d22b7926a5e56`.
- Exact portable CI artifact 18349111473, 84,470,703 bytes, SHA256 `8071ce5780fe6c0e97bf68de40db53d7a7af5f9476703afd4b11cff3197af40f`; EXE 85,335,374 bytes SHA256 `3d866aaa6236dee2c189a9ec4fbd9e604c09de57ddc70c22c8c8b86cedb9757e`. Root independently verified CRC, 6/6 manifest, BUILD_SHA, binary marker, config/VERSION semantic parity and both 19/19 reports. Split delivery to owner reconstructs exact CI archive SHA; physical user test pending. Full source-review package SHA256 `fac5d8ae9ff76e121273af89ff258233c9d214fe8dbdbc1190fb8161c1b8b43a`; PATCH SHA256 `bf30f2f4ebeb2c03be49da0a46190a136a11e7a3c32e561cc2ac02a255a6cce9`. Owner private evidence contains no real market-data rows or credentials.
- Independent review request: DA-003 confirm physical Windows UI, existing test-data copy isolated, valid stock double-click/manual code, empty/blocked cases; DA-001 confirm source/adjustment labels and archival gating; DA-002 confirm actual condition explanation matches exact scanner at scan timestamp and never conflates historical/reference data with observed matches. GPT determines acceptance and any subsequent integration. Original five registered bugs unchanged and unclosed. Rollback: continue 53ee628, without replacing old databases or enabling provider/trading operations.
