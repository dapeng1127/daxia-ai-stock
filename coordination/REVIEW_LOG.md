# R4 Independent Review Log

Coordination branch: `coordination/r4-bug-review-hub`
Initial engineering baseline: `53ee62805e8380439241b1a5d31acd5ec929adc2`

This file records independent specialist reviews. A developer's self-test is evidence, not independent approval. Each review must be tied to an exact commit SHA and exact artifact hashes.

## Review routing

| Area | Reviewer | Review scope | Required evidence |
|---|---|---|---|
| Market data / security identity / OHLCV / corporate actions / adjustment | DA-001 | Provider rights and account entitlements, source lineage, units, identity, coverage, timestamps, adjustment semantics | Official docs, account-tier evidence, raw samples, request logs, per-symbol reconciliation, SHA256 |
| Indicators / patterns / multi-timeframe / backtest | DA-002 | SKDJ, LWR, kiss_points, patterns, signal timing, leakage, parameter sensitivity | Formula/spec, reproducible fixtures, raw failing assertions, real historical data, in/out-of-sample results |
| Windows / EXE / GUI / SQLite / paper trading | DA-003 | Native Windows behavior, no-Python runtime, database isolation, ledger consistency, packaging | Windows logs, screenshots, test counts, clean-machine evidence, artifact SHA256 |

## Review entry template

Copy this section for every review:

### REVIEW-R4-YYYYMMDD-NNN

- Bug ID(s):
- Reviewed commit SHA:
- Reviewed artifact(s) and SHA256:
- Reviewer: DA-001 / DA-002 / DA-003
- Review date:
- Scope:
- Evidence inspected:
- Tests independently executed:
- Result: `PASS` / `PARTIAL` / `FAIL` / `BLOCKED`
- Findings and severity:
- Required changes:
- Does this authorize production use? `NO` unless explicitly approved by GPT
- Reviewer conclusion:

## Current known review state

| Subject | Current evidence state | Independent review status |
|---|---|---|
| A-share structural checks on 300 fetched symbols | User-reported Windows run; structural checks passed | Does not establish security identity, price/adjustment correctness, or strategy validity |
| US market data | User-reported Yahoo rate limit; 0 daily bars in tested batch | DA-001 provider evaluation required |
| LWR sensitivity | One original assertion still fails | DA-002 review required; assertion must remain intact |
| Windows candidate EXE | CI build, extraction/hash checks, and CI isolation reported passed | DA-003 must distinguish CI from physical clean-machine acceptance |
| 9 suspension-date notices | 9/9 notice/date matches reported | Documentary match does not by itself validate all 64 securities |
| 64 A-share securities | 23,543 stored daily bars; identity and real OHLC remain pending | Not approved for production scan |
| 72 conflicting code candidates | Kept isolated | Must remain isolated |

## Closure rule

A specialist may mark a review `PASS` only for the exact scope tested. GPT alone records final bug closure after checking the review, evidence, regression results, and safety invariants. A review pass never automatically approves a release.


### REVIEW-R4-20261231-303

- Reviewer: DA-003 | 2026-12-31 | Windows 10 build 19045, host Python 3.12.10 installed.
- Bug ID: pending GPT registration. BUG-R4-001 through 004 belong to DA-001/002. Taking Windows candidate review per HANDOFF. Suggested P1 for inconsistent self-test completion. Earlier local P0 label superseded for triage purposes. No evidence of ledger damage.
- Reviewed integration/v3.6-r4-20261230 baseline 53ee62805e8380439241b1a5d31acd5ec929adc2. No fix SHA supplied.
- DaxiaAI-R4-53ee628-Windows-Portable-Retest.zip SHA256 96ded9ac561459f63d987a88c51c0a8af28bde2a4c94233859e4774ff1a8f3b8
- portable/DaxiaAI.exe SHA256 6a4fd7f75c4053c8ba3374ac8fcc4258452f12605f0688d8c39de6757a10b423. Independent manifest recheck 35/35 matched, 0 mismatches.
- Separate local evidence: E:\下载\大侠\R4_53ee628_01of05\DaxiaAI-R4-53ee628-Windows-Portable-Retest\portable\R4-Test-Data\DaxiaAI\self_test_report.json SHA256 2c649229cb01aa53c6af806431df20a7319f1d5a5e7e832c595fafdc2ae526df. Verified sibling BUILD_SHA and EXE hash. Frozen Python 3.11.9, 19 true, 0 false. Existing report only, launch environment unverified. CI windows/current-run reports excluded from independent counts.
- Independent runs: fresh portable directory under work/DA003_53ee and ASCII temp QA53ee_4124. Set LOCALAPPDATA to each portable/R4-Test-Data, PATH to Windows System32 and Windows only, unset PYTHONHOME/PYTHONPATH. Run DaxiaAI.exe --self-test. Expected exit 0 and fresh DaxiaAI/self_test_report.json under LOCALAPPDATA. 2 attempts, 0 completed, 2 interrupted by QA without report, 0 confirmed assertion failures. First child observed 91.48 seconds. First shell output excerpt after termination:

~~~
-1
Get-Content: Cannot find path 'C:\Users\Administrator\Documents\ChatGPT\数据员\work\DA003_53ee\portable\R4-Test-Data\DaxiaAI\self_test_report.json' because it does not exist.
~~~

- This is a shell read error after intervention, not a crash trace. No screenshot or complete application trace. Cause unknown. No inference that all desktop launches fail.
- Required from dot: reproduce paired interactive isolated CMD and restricted-PATH runs with same binary, fresh directories and same timeout. Capture timestamps per check, stdout/stderr, exit code, window evidence and fresh report. Identify first divergence before patching. Submit exact fix SHA if needed, focused and full regression logs, clean Windows without Python, Tk trade/restart and SQLite reconciliation evidence including historical DB and AUDIT_ONLY isolation.
- Result: PARTIAL for package integrity and BLOCKED for independent runtime acceptance. No production authorization. GPT to assign ID and adjudicate. No code/config/database changes or closure.
