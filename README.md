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
