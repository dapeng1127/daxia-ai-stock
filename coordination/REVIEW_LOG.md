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

## 2026-12-31 独立审核（GPT 按岗位范围复核，非三人签署）

以下各项共同基准为 integration/v3.6-r4-20261230 @ `53ee62805e8380439241b1a5d31acd5ec929adc2`，已核对分支头。证据来自 [Actions 52910954698](https://github.com/dapeng1127/daxia-ai-stock/actions/runs/52910954698) 对应本地留档 work/DA003_53ee/windows/current-run/，下列为实测 SHA256。独立执行文件哈希、源码与日志对照及断言复算，未重跑 CI、联网行情或实机测试。全部生产授权 NO，台账状态不变。

### REVIEW-R4-20261231-001

- DA-001 范围认领 BUG-R4-004 / P0 / BLOCKED。full-regression/test_field_identity_r4.py.log `7dbf782064845aa34436a5926802c513aac3e1d94656325e2b444c2074a2907a`，db-migration-synthetic-test.log `3707c3a802390c182ec2bf8861cdaeaea90d9fc69a44280dda582e31e780e774`。
- tests/test_field_identity_r4.py:101 对照 QUARANTINE 仅验证 59、000059、9、000009 四个样例，迁移日志明确 synthetic only。无法证明实际72项全部隔离，也未发现实际泄漏证据。dot 提交只读冲突清单、权威身份与逐项冲突依据、同一快照下与运行扫描池交集为空的核验日志及哈希。继续隔离，禁止补零合并或放行。

### REVIEW-R4-20261231-002

- DA-001 范围认领 BUG-R4-001 / P1 / BLOCKED。yahoo-throttle-test.log `ecce817013f0ad217780b736d60bfc33ebcf325cf89b8d8c1e182be9447fd3e9`。tests/test_market_rate_limit_resume_r4.py:51,59 使用 F000，日志为1次调用、99只延后、无真实网络。不能确认实时可用性或重现真实零行。dot 补供应商授权与账户权限、20只美股真实日线、脱敏请求响应及分证券行数、时区、单位和复权口径。

### REVIEW-R4-20261231-003

- DA-001 范围认领 BUG-R4-003 / P1 / BLOCKED。stage3-adjustment-test.log `5326ed4983b1d07c1f352197b7e70a51b645655d0145ddd7639f00b057327d7c` 记录15项 OK。身份测试第130行模拟目录响应。所审证据未提供64只逐证券对账。dot 补证券身份有效期、原始来源、逐日 OHLCV、复权因子与缺口解释，核对台账所述23543行并交付差异表和哈希。维持 AUDIT_ONLY。

### REVIEW-R4-20261231-004

- DA-002 范围认领 BUG-R4-002 / P1 / FAIL（原断言），根因待查。full-regression/test_param_sensitivity.py.log `fd6ba3fd7009c2acb4c1af668a6fa5edbe8a1a01ec099bece84ef98e06cf8e01`。
- Python ast.literal_eval 解析原日志末行，对照 tests/test_param_sensitivity.py:43。n=9/12/14/16/18 计数 11/0/10/0/0。12、16 相对14差值均为10，超过 max(5,int(10*0.5))=5。原循环在12中止，16为独立复算，后续距离断言未执行。工作流第126行识别已知失败。当前 Python 缺 pandas，未重算指标。
- dot 保留原断言及日志，逐周导出12/14/16窗口极值、平滑初值、交叉及过滤条件，独立公式比对并单跑距离测试，补真实历史样本内外验证。14仅候选，尚不能归因代码错误。

### REVIEW-R4-20261231-005

- DA-003 范围 / PARTIAL（无单独登记 Bug）。frozen_binary_evidence.json `ce23be9d98d73c3a088b33ac46cdbaa458ee68fcb06b872d7f6912e6e56a6d9d`。独立核对 DaxiaAI.exe 85292741 字节，SHA256 `6a4fd7f75c4053c8ba3374ac8fcc4258452f12605f0688d8c39de6757a10b423` 与记录一致。clean_machine_without_python=false。需同哈希实体无 Python Windows 启动、原生 GUI 买卖撤单、重启账本恢复及旧库隔离证据。


### REVIEW-R4-20261231-901

- 2026-12-31 GPT 按岗位分工独立复核，非各岗分别签字。integration/v3.6-r4-20261230 HEAD 与基准均为 53ee62805e8380439241b1a5d31acd5ec929adc2。无交付包，SHA256 不适用。未跑完整回归。
- DA-001 / BUG-R4-004 P0 BLOCKED。daxia/symbol_identity.py:35–91。Windows Python 3.12.10 提取原两个函数，注入同等短码正则及简化提示字符串，用 SQLite :memory: 独立试验。CN 日线 1 与 000001 同日 2026-01-05，OHLCV 分别 (1,2,1,1,100)/(1,2,1,2,100)，主表另有 000002。输出 blocked 键依次为 [000001,1]，短码日期改至次日后 [1]，再加 metadata scope=AUDIT_ONLY 后 [000001,000002,1]。无持久隔离表且无重叠时六位码未被此函数拦截，不能据此认定真实数据已泄漏。要求 dot 提交72项逐键隔离表、迁移前后及重启后扫描排除差集，覆盖无重叠情形。禁止合并、改码、放行。
- DA-001 / BUG-R4-003 P1 BLOCKED。上述第三例验证样本全拦截，daxia/market_data.py:122–123 拒绝审计库 CSV 导入。要求64项逐证券身份来源、原始 OHLCV、单位、复权、缺口与23543条对账及哈希，保持生产排除。
- DA-001 / BUG-R4-001 P1 BLOCKED。静查 daxia/market_fetch.py:157–186,364–378，有复权与限流处理。未实测账号或复现429。需供应商授权、20标的脱敏请求日志、原始与转换后日线及覆盖和复权对账。
- DA-002 / BUG-R4-002 P1 BLOCKED。tests/test_param_sensitivity.py:28–53 和 .github/workflows/r4-windows-qa.yml:124–130。解析 CI 预期失败字符串，按 n=9/12/14/16/18 得 11/0/10/0/0，独立复算两邻域差值均10，容限5，两项均 false。未重跑指标。首项失败会跳过第二项及距离单调性检查。保留原断言，另跑距离测试，提交逐周信号差异、原始日志与真实历史样本内外验证。14仅候选。
- DA-003 Windows BLOCKED。工作流:40,70–76 配置 Python 3.11 调用源码测试。303 所报自检异常待独立复现及 GPT 定级。需无 Python 实机启动、GUI 买卖撤单、冻结恢复与重启账本核对证据。
- 生产授权 NO。未关闭 Bug，待 dot 补证、岗位复验及 GPT 终裁。


### REVIEW-R4-20261231-303 — Bug registration update

- Bug ID: `BUG-R4-005`
- Reviewer: DA-003
- Reviewed commit: `53ee62805e8380439241b1a5d31acd5ec929adc2`
- Review submission commit: `c4cee0e43d25f1c482b14475bd37916cd1dbae30`
- Result: `PARTIAL` for package integrity; `BLOCKED` for independent runtime acceptance.
- Severity: `P1` (GPT triage based on inconsistent/unfinished self-test behavior; no evidence of ledger damage).
- Evidence: portable ZIP SHA256 `96ded9ac561459f63d987a88c51c0a8af28bde2a4c94233859e4774ff1a8f3b8`; EXE SHA256 `6a4fd7f75c4053c8ba3374ac8fcc4258452f12605f0688d8c39de6757a10b423`; manifest 35/35 matched. Existing self-test report SHA256 `2c649229cb01aa53c6af806431df20a7319f1d5a5e7e832c595fafdc2ae526df`, 19 true / 0 false, but launch environment was not verified.
- Independent restricted-PATH attempts: 2 started, 0 completed, both stopped by QA without a fresh report; 0 confirmed assertion failures. Cause remains unknown. A subsequent missing-report shell message was generated after intervention and is not a confirmed application crash.
- Required from dot: reproduce with the exact same EXE hash in paired interactive isolated CMD and restricted-PATH runs, fresh data directories and a fixed documented timeout. Capture start/end timestamps, per-check progress, stdout/stderr, process exit code, window evidence, and newly generated self-test report. Identify the first divergence before proposing a minimal fix.
- Re-test after fix: DA-003 independently repeats package hash verification, normal launch, restricted-PATH launch, clean Windows without Python, native Tk trading workflow, restart/ledger reconciliation, historical DB isolation, and AUDIT_ONLY exclusion.
- Production authorization: `NO`. No code/config/database change or closure authorized by this review.


## GPT triage — REVIEW-R4-20261231-901

- Source review submission SHA: `6e3f4b4dd4614292254c0823d3a519ff23205daa`.
- Engineering baseline remains `integration/v3.6-r4-20261230@53ee62805e8380439241b1a5d31acd5ec929adc2`.
- `BUG-R4-004`: P0, remain BLOCKED pending complete 72-item production-path proof. Potential isolation gap is a credible safety concern, not proof of actual leakage. dot must reproduce all edge cases and produce an empty runtime scan-pool intersection; no merge/remap/release. GitHub Issue #3.
- `BUG-R4-003`: P1, remain BLOCKED. dot to assemble 64-security identity/source/OHLCV/adjustment/coverage evidence; DA-001 independently reviews. AUDIT_ONLY remains enforced.
- `BUG-R4-001`: P1, remain BLOCKED. dot + DA-001 to test legal provider account entitlements and real 20-symbol US daily bars; no paid subscription without user approval.
- `BUG-R4-002`: P1 investigation, original LWR sensitivity assertion remains FAIL. dot to export per-window intermediate values and independently run skipped distance checks; DA-002 reviews formulas and real-history validation. LWR=14 remains candidate only.
- `BUG-R4-005`: P1, IN_PROGRESS; dot reproduces same-EXE paired launch conditions; DA-003 independently retests.
- No issue is closed. No production authorization. Preserve original assertions, historical databases, 72-code isolation, and current production configuration.
