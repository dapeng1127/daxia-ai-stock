# 大侠AI全球选股系统 V3.3 — Windows一键安装包发布工程

## 目标交付
最终面向普通使用者的文件是 `DaxiaAI_Setup.exe`。它会包含Python运行时及应用依赖，使用者无需另装Python、pip、pandas、numpy或Inno Setup。

## 本次新增
- GitHub Actions Windows云端构建流程：`.github/workflows/windows-installer.yml`
- 可在云端Windows runner生成PyInstaller独立程序，再由Inno Setup生成Setup.exe。
- 桌面端新增“导入基本面CSV”入口。
- 修正行情库、提醒库、观察池和基本面文件写入 `%LOCALAPPDATA%\\DaxiaAI`，避免安装到Program Files后权限不足。
- 提供行情及基本面CSV模板。

## 必须诚实说明
当前交付仍是“安装包发布工程ZIP”，不是已编译、已签名、已在Windows上验收的Setup.exe。本开发运行环境不能直接生成原生Windows安装包。
将本工程放入GitHub仓库后，Actions工作流会在Windows云端构建并产出 `DaxiaAI_Setup.exe`。普通最终用户只需下载该exe并双击安装，不需要Python或其他开发工具。

## 生成最终安装包
1. 创建一个GitHub仓库。
2. 上传本工程全部文件（包括隐藏目录`.github`）。
3. 打开仓库的Actions。
4. 选择“Build Windows installer”，点击Run workflow；或推送形如`v3.3.0`的tag触发构建。
5. 构建成功后打开该次运行，在Artifacts下载`DaxiaAI-Windows-Installer`。
6. 解压获得`DaxiaAI_Setup.exe`。

## 本地构建（备用）
Windows构建电脑需要Python 3.11和Inno Setup 6，运行`installer/build_windows.bat`。
普通安装用户不需要安装这些工具。

## 当前产品边界
- 首次安装后行情库为空，需导入标准化行情CSV。
- 基本面数据需从可靠来源取得，并保留真实财报披露日期。
- 目前没有内置行情供应商账号、实时行情订阅、微信通知、后台自动定时扫描或券商自动交易。
- 需要在真实Windows机器上做安装、启动、导入、扫描、升级和卸载验收。
- 本软件输出仅用于研究观察，不构成投资建议。

## V3.5 免费行情增量更新（试运行）

- 桌面端新增“更新免费行情”入口。
- 美股、港股通过 Yahoo Finance（yfinance）获取日线；A股通过 AKShare 东方财富接口获取前复权日线。
- 更新范围仅限本地行情库中已登记的股票代码（symbol_master），不会自动发现全球全部上市股票。
- 更新采用最近交易日回看窗口并按市场/代码/日期主键写入，允许修正近期数据。
- Yahoo Finance 不提供本模块所需的可靠成交额字段，因此美股、港股的成交额过滤仍按现有保守配置处理；不得把估算成交额冒充供应商实测值。
- 免费数据源可能限流、延迟或临时不可用；更新结果应检查异常清单与最后交易日期。该功能不代表实时行情。
- 当前版本仅提供手动触发增量更新；自动定时任务、完整股票池自动发现和基本面自动抓取尚未实现。


## V3.5 free market data updater (incremental)

- Adds a desktop action to update symbols already present in the local symbol master.
- US/HK daily bars are fetched through yfinance (Yahoo Finance); A-share daily bars through AKShare's Eastmoney endpoint.
- Uses the latest stored date with a short overlap window, then upserts by market/symbol/date to avoid duplicate bars.
- Records provider/source and adjustment convention in imported rows.
- This is not full-universe discovery: users must first establish the symbol list by importing data.
- Provider availability, rate limits, ticker formatting, and regional coverage can vary. A failed provider request is reported per symbol and is not represented as valid data.
- US/HK turnover is not supplied by this path; with the current strict liquidity setting, those symbols may remain ineligible until verified turnover data is available. No estimated turnover is fabricated.
- This feature is an initial incremental updater, not a background scheduler or real-time feed. The Windows build must pass the Actions validation and be installed/tested before release.


## V3.5 免费行情更新模块（开发中）
- 桌面端提供“更新免费行情”入口，针对已导入到本地股票名单的标的进行增量更新。
- 美股/港股通过 Yahoo Finance（yfinance）获取复权日线；A股通过 AKShare 东方财富接口获取前复权日线。
- 本功能不代表实时行情，也不自动发现全市场证券名单；数据源不可用或标的缺失时会记录异常，不以估算成交额冒充供应商真实成交额。
- 自动更新功能仍需在 Windows 安装包及真实市场数据环境完成验收。


## V3.5.0-beta.2 快速试用版（技术面优先）

- 暂停把A股/美股/港股基本面自动采集作为本次交付前置条件；扫描不再要求 fundamentals.csv。
- 基本面相关页面、CSV导入及美股SEC采集代码暂时保留为可选功能，但不会参与本版评分和筛选门槛。
- 三个市场使用行情、成交量和周线技术条件建立观察池；扫描前需要先发现股票名单并更新行情，首次全市场更新耗时较长。
- A股优先使用数据源提供的成交额；美股/港股缺少供应商成交额时，可用收盘价×成交量作为估算成交额，结果标记为 estimated_close_times_volume，不等同于真实成交额，使用者应谨慎复核。
- 本版将符合条件的周线形态标记为“技术信号”，不称为基本面确认的买入信号。它是研究观察提示，不是买卖指令。
- 本次验收重点：无基本面文件也能扫描、三个市场过滤正常、行情导入/更新可用、观察池状态可保存、Windows安装包可启动。


## V3.5.0-beta.3 稳定性修订

- 行情更新增加瞬时网络错误重试，最多重试两次，并在更新汇总中显示重试次数。
- 美股点号类别股代码转换为 Yahoo Finance 使用的连字符格式（如 BRK.B → BRK-B）。
- 周线技术信号仅使用已结束的 W-FRI 周K线，避免把尚未收盘的本周K线当成确认信号。
- 新增上述回归测试；本版仍为技术面研究辅助工具，不执行自动交易。


## V3.5.0-beta.4 双市场快速版（A股 + 美股）
- 本版本产品范围收敛为A股与美股两个板块，桌面端不再展示港股页面、港股总览卡片或港股入口。
- 港股行情采集不纳入本轮发布验收；相关底层兼容代码暂时保留，避免破坏旧数据库和未来恢复能力。
- A股行情使用AKShare/Eastmoney公开日线接口；美股行情使用Yahoo Finance日线接口。均为非实时数据，需检查更新时间、缺失数据及数据源异常。
- 本轮优先验收A股/美股股票名单发现、行情增量更新、技术面扫描、观察池及信号记录。
- 本版不开发基本面自动采集，不将基本面作为筛选前置条件。


### Beta 4 构建修复记录
- 双市场界面回归测试中的换行转义问题已修正；该问题发生在测试脚本语法阶段，不涉及选股算法或行情逻辑。
- 重新运行完整Windows构建前，必须通过源代码与数据导入验证；验证成功后才继续打包安装程序。


## V3.5.0-beta.5 启动热修复
- 修复Windows启动时 UnboundLocalError：美股页面按钮曾在回调函数定义前引用本地函数 fetch_us_fundamentals，导致Tkinter界面初始化失败。
- 基本面自动采集目前不属于快速试用版范围，因此从市场页面隐藏该按钮；底层可选采集代码保留，不参与启动和技术面扫描。
- 增加发布回归断言，确保桌面界面不再提前绑定该回调。


## V3.5.0-beta.6 数据源DLL打包修复
- A股股票名单发现报错提示 `DLL load failed while importing _wrapper`，属于Python原生扩展或其依赖DLL无法加载；仅凭弹窗尚不能断言具体缺失文件。
- PyInstaller打包配置显式收集 curl_cffi 的数据、二进制依赖和隐藏导入，并在Windows发布流水线增加 curl_cffi、yfinance、akshare 原生导入冒烟测试。
- 只有导入冒烟测试、完整回归测试和Windows打包全部通过，才交付beta.6。


## V3.5.0-beta.7 双市场完整链路与原生DLL修复
- 新增 frozen executable self-test：安装包内置程序在打包后、生成安装程序前，实际运行并导入 pandas、numpy、curl_cffi、yfinance、akshare 及业务数据模块；失败则阻止发布。
- 新增 Windows DLL runtime hook，使用 os.add_dll_directory 将 PyInstaller one-file 解压目录加入原生DLL搜索路径。
- 关闭 UPX 压缩，避免压缩原生扩展或供应商DLL引发加载兼容问题。
- A股/美股更新和扫描增加前置条件检查：未发现股票名单时提示先发现；没有足够日线时提示先更新，不再让依赖缺失表现为模糊失败。
- Beta.7 只有源代码测试、冻结程序自检、安装包构建均成功才可交付。


## V3.5.0-beta.8 构建解释器一致性修复
- Windows CI 固定使用 setup-python 提供的 python 解释器执行 pip 与 PyInstaller，不再使用 `py -3` 启动器选择机器上其他 Python 版本。
- 打包后自检失败时输出 JSON 模块级报告，便于定位冻结环境缺失项。
- 修复本轮 CI 发现的 Python 解释器错配：安装依赖的 Python 与实际执行 PyInstaller 的 Python 必须一致。


## V3.5.0-beta.9 数据覆盖透明度
- 行情更新完成后展示本地股票名单数、已有行情数、达到100个交易日历史数据的股票数、无行情数、日线总数及最新行情日期。
- 增加数据覆盖统计函数及离线回归测试，明确区分“发现了股票代码”和“已成功获取历史行情”。
- 扫描失败时保存完整错误堆栈至本地日志目录。


## V3.5.0-beta.10 Windows GUI stream compatibility
- GUI-frozen Windows executables can have sys.stdout/sys.stderr set to None. Some provider/library code writes diagnostic output to these streams and may raise `'NoneType' object has no attribute 'write'`.
- Initialize missing stdout/stderr to a writable null stream before importing the desktop UI or market-data providers.
- This is a defensive compatibility fix for the observed discovery exception; the next packaged build must still be verified on the user's Windows machine and the discovery traceback retained if it persists.


## V3.5.0-beta.11 首次历史行情窗口优化
- 修正首次下载历史行情从2010年开始导致每只股票拉取数据过大、首轮100只股票耗时过长的问题。
- 首次建库默认抓取最近550个自然日，目标是覆盖约一年半交易历史，通常足够满足100交易日技术扫描；实际覆盖仍以交易所交易日和数据源返回为准。
- 已有行情的增量更新仍向前重叠7个自然日，避免最新交易日修正遗漏。
- 空股票池提示改为引导用户先点击“发现股票”，不再误导用户导入CSV。
- 新增首轮与增量起始日期单元测试。


## V3.5.0-beta.12 批量链路集成验收
- 新增离线端到端集成测试：模拟A股100只、美股100只，各写入160个交易日行情。
- 验证两个市场批量更新统计、100日覆盖率、技术扫描、观察池持久化和CSV导出。
- 此测试使用可控模拟行情，不代表真实供应商可稳定批量返回200只股票；真实批量数据仍需在受控环境中另行实测。


## V3.5.0-beta.13 离线扫描入口
- 增加独立“离线扫描（仅本地数据）”入口。
- 离线扫描只读取本机SQLite行情库，执行技术扫描并更新本地观察池，不调用股票发现或行情供应商。
- 增加离线扫描完成提示，明确结果来自本机缓存；联网发现/更新仍通过各市场页面按钮完成。
- 该功能仍需通过Windows断网实机测试，确认打包环境与本地数据库路径均正常。
