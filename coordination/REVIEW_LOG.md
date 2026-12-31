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
