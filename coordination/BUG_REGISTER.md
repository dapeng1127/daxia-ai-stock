# R4 Unified Bug Register

Baseline branch: `integration/v3.6-r4-20261230`
Coordination branch: `coordination/r4-bug-review-hub`
Initial baseline commit: `53ee62805e8380439241b1a5d31acd5ec929adc2`

> This register is a coordination record, not evidence that a defect is reproduced or fixed. Statuses must be supported by linked evidence, test logs, and exact commit SHAs. Do not close a bug on verbal confirmation alone.

## Status vocabulary

- `NEW`: reported, not yet reproduced
- `TRIAGED`: severity, owner, and scope assigned
- `IN_PROGRESS`: fix underway
- `READY_FOR_REVIEW`: patch and evidence submitted
- `CHANGES_REQUESTED`: independent reviewer found issues
- `VERIFIED`: specialist reviewer reproduced the fix and passed the stated tests
- `CLOSED`: GPT final acceptance recorded
- `BLOCKED`: waiting on data, access, vendor, or decision

## Severity

- `P0`: data corruption, financial-ledger integrity, security, or unsafe production behavior
- `P1`: core market data, security identity, strategy calculation, or trading workflow materially incorrect/unavailable
- `P2`: non-core functionality, usability, or recoverable defects
- `P3`: enhancement or low-impact issue

## Bug records

| ID | Summary | Severity | First seen / baseline | Specialist reviewer | Fix owner | Status | Evidence / fix SHA | Final acceptance |
|---|---|---|---|---|---|---|---|---|
| BUG-R4-001 | US market-data source unavailable under Yahoo rate limiting; real US daily bars remain 0 | P1 | 2026-12-31 / `53ee628` | DA-001 | dot | BLOCKED | Need official provider entitlement, real 20-symbol OHLCV sample, request logs, and source/adjustment metadata | Pending |
| BUG-R4-002 | LWR parameter-sensitivity assertion remains failing | P1 | 2026-12-31 / `53ee628` | DA-002 | dot (only if code defect confirmed) | BLOCKED | Preserve original failing assertion; require mathematical review, reproducible fixture, and real-history validation; LWR=14 remains candidate only | Pending |
| BUG-R4-003 | 64 A-share securities remain unverified for identity and real OHLC provenance | P1 | 2026-12-31 / `53ee628` | DA-001 | dot (only for confirmed ingestion defects) | BLOCKED | Require per-security identity evidence, source OHLCV, adjustment basis, and coverage reconciliation | Pending |
| BUG-R4-004 | 72 conflicting short/six-digit code candidates remain isolated | P0 | 2026-12-31 / `53ee628` | DA-001 | dot (only after approved remediation design) | BLOCKED | Do not merge, remap, or release without authoritative security-identity evidence and explicit approval | Pending |

## Additional bug records


| BUG-R4-005 | Windows frozen EXE self-test completion is inconsistent: existing report shows 19/19, but two independent restricted-PATH attempts did not complete or produce a fresh report; root cause unknown | P1 | 2026-12-31 / `53ee62805e8380439241b1a5d31acd5ec929adc2` | DA-003 | dot | IN_PROGRESS | Review `REVIEW-R4-20261231-303`; package SHA `96ded9ac561459f63d987a88c51c0a8af28bde2a4c94233859e4774ff1a8f3b8`; EXE SHA `6a4fd7f75c4053c8ba3374ac8fcc4258452f12605f0688d8c39de6757a10b423`. Reproduce same binary in interactive CMD and restricted PATH; capture full trace and fresh report before patching. | Pending |

## Required fields for every new record

- Unique ID; concise title; severity; affected version and full Git SHA
- Environment and exact reproduction steps
- Expected versus actual result
- Affected files/components
- Specialist reviewer and implementation owner
- Root-cause evidence (or explicitly "not yet established")
- Minimal patch reference and changed-file list
- Focused test command, raw log, pass/fail count
- Full regression result, including unchanged known failures
- Artifact SHA256 where files are delivered
- Reviewer decision and GPT final-closure decision

## Safety invariants

1. Never rewrite or delete original failure assertions to obtain a green build.
2. Never modify production configuration or merge to `main` without explicit approval.
3. Preserve original databases; do not promote AUDIT_ONLY databases into runtime use.
4. Keep the 72 conflicting code candidates isolated until identity is proven.
5. Do not treat synthetic fixtures, schema checks, CI, or a successful EXE build as proof of real-market correctness or physical-device acceptance.
6. Keep data, strategy, and engineering acceptance separate.
7. Every fix must identify its exact base SHA and resulting commit SHA.
