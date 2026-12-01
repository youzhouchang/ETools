# ETools (EmbeddedTools)

嵌入式工程师工作台：**MCU 烧录**（pyOCD）+ **串口 / 网络 / MQTT /
CAN / SSH 终端**工具，并提供地图和可配置仪表盘。

**源码与发布：** [github.com/youzhouchang/ETools](https://github.com/youzhouchang/ETools)

- 仓库：https://github.com/youzhouchang/ETools  
- Releases：https://github.com/youzhouchang/ETools/releases  
- Issues / PR：https://github.com/youzhouchang/ETools/issues  

欢迎提 Issue 与 Pull Request。

## 功能

### 烧录工具（Program）

- 探针自动发现与连接（ST-Link / J-Link / CMSIS-DAP）
- 固件烧录（ELF / HEX / BIN / SREC），带实时进度条
- 芯片擦除（全片 / 按地址范围，均带二次确认）
- Flash 读取与回读校验
- 目标信息：UID / Flash / RAM / 电压 / Device ID
- 复位 / 挂起目标
- RTT / SWV 调试视图、Hex 预览（空白检查 / 文件比较 / 填充 RAM）
- 增量烧录（只擦写有变化的扇区）
- 选项字节编辑：RDP 读保护 Level 0/1、写保护、BOR、看门狗、启动地址（STM32 F0/F1/F3/F4/G0/G4/L4/H7；不提供 Level 2）
- 量产烧录：一键擦除 / 烧录 / 校验 / 读保护 / 运行，序列号与 UID 写入，CSV 日志
- 镜像工具：合并、重定位、裁剪、填充、改写字节、CRC32 / SHA256，导出 HEX / SREC / BIN
- 外部 Flash：挂载 CMSIS `.FLM` 下载算法（QSPI / SPI Flash 等）
- STM32 串口 Bootloader（AN3155）：无调试器烧录、读取、擦除、解除保护，支持 DTR/RTS 自动进入

### CAN 助手（CAN / CANopen）

- python-can 后端：Virtual / socketcan / PCAN / IXXAT / Kvaser / Vector / SLCAN
- 帧收发（标准/扩展、RTR、CAN FD）、心跳监视、NMT、SDO 读写（expedited）
- DBC 加载与实时信号解码；EDS 加载与 PDO 映射表、轨迹录制（CSV）/ 回放
- Lua：`etools.can.send / nmt / sdo_read / sdo_write / recv / expect_id`

### 串口助手（Serial）

- pyserial 端口枚举与热插拔检测；可选自动重连；连接中仅可改波特率，端口与数据位 / 校验 / 停止位 / 流控需先关闭
- 收发监视（流式追加、HEX/文本、时间戳、暂停、自动滚动、过滤高亮、文本导出、自动日志）
- 收发区右键「文本样式」：自定义字体 / 字号 / 文字色 / 背景色、5 套配色方案、恢复默认、应用到所有收发区；设置自动保存（串口、网口、MQTT、CAN、终端、RTT / SWO 通用）
- 常用波特率/校验配置 + DTR/RTS、行尾、发送格式、编码 UTF-8/GBK/Latin-1（参数本地持久化）
- 发送历史、快捷指令 8 条（`Alt+1…8`）、定时发送、触发应答、发送文件、Modbus RTU 构造器
- 分帧合并、数据解释器（u8/u16/u32/f32）、流量统计
- 帧解析：Serial Studio `/*1,2*/`、数值 JSON、`key=value`、HEX 结构模板；时域 / 频域 / 柱状图

### 网络助手（Ethernet）

- TCP Client / **多客户端 TCP Server** / UDP 收发（对端接入/断开提示、目标选择）
- 快捷指令、发送历史、连通性检测（TCP/UDP 端口）
- 本地端口与对端地址分离；监视器同串口（过滤/统计/文本导出/自动日志）
- Lua 支持连接状态、接收和超时等待应答

### MQTT、地图与仪表盘

- MQTT 3.1.1 客户端：QoS 0 发布/订阅、用户名/密码连接（密码默认不保存，可勾选「记住密码」）
- 地图页：按帧序号或字段名绑定 WGS84 经纬度；底图默认高德路网（GCJ-02），也可选 Esri、OSM 或无底图
- 仪表盘：数值、仪表、条、指示灯、波形，以及固定翼 / 四旋翼 / 方块 / 地平仪；控件可拖到网格上调整位置和大小
- 仪表盘外观与属性：圆弧 / 半圆 / 圆环仪表、水平 / 垂直条、带趋势线的数值卡、带文字的指示灯；可设置小数位、缩放系数与偏移（单位换算）、强调色、警告 / 告警上下限（越限时卡片变色并显示 ▲ / ▼ 徽标，不只靠颜色）、刻度、趋势点数、亮灭文字。选中卡片后属性即时生效；Lua `etools.dash.add` 也可带 `style / decimals / scale / offset / color / warn_low / warn_high / crit_low / crit_high` 等选项
- 字段列表与仪表盘切换，工程保存为 JSON（旧工程可直接打开）；串口、网络和 MQTT 共用数据帧
- Lua 二次处理：`etools.frames.recv / wait / latest / publish` 读取解析后的帧并发布结果（数据源 `lua`）；`etools.dash.*` 读取控件和显示值、增删控件、推送显示；`etools.map.*` 读取/追加轨迹点、切换数据源和经纬度字段

### 终端工具（Terminal）

- SSH 交互式 PTY（xterm-256color）及单次命令；命令历史、常用命令、命令片段库
- **会话收藏**（host/user/port/私钥，密码不落盘）
- 主机密钥：未知主机弹窗确认信任，不匹配直接拒绝
- SFTP 上传 / 下载 / 删除 / 上级目录 / 新建目录（路径持久化）

### MCP 服务（让 AI Agent 接入 ETools）

左侧「MCP」页可在本机启动一个 MCP 服务（Streamable HTTP，默认 `http://127.0.0.1:8765/mcp`），让 Cursor、Claude 等 Agent 直接读取仿真器、串口、网口、CAN、MQTT 的实时状态与收发数据，用来定位和排查问题。

- 使用：在 MCP 页点「启动」，复制页面上生成的客户端配置（Cursor / Claude Desktop / Claude Code / curl），粘贴到 Agent 的 MCP 设置中；Agent 先调用 `get_overview` 获取全局状态和排查提示。
- 只读工具（默认可用）：
  - 总览与排错：`get_overview`、`link_status`、`get_app_log`、`log_search`（文本 / 正则 / 级别 / 时间窗）、`get_errors`（带分类、含义和处理建议的最近错误）、`diagnose_connection`（规则化解释“为什么连不上”）、`get_tasks`、`get_file_roots`、`job_status / job_list / job_cancel`。
  - 数据：`traffic_read`（按 `after_seq` 游标增量读取）、`traffic_wait_for`、`can_heartbeats`、`can_decode`（用 DBC 解成物理量）。
  - 探针读：`probe_list / status / core_state / read_memory`、`probe_read_flash`、`probe_dump_memory`（大块存文件并返回 SHA-256）、`probe_read_uid`、`probe_option_bytes_read`、`probe_verify_image`（只读比对固件，不复位）、`probe_read_peripheral`（SVD 寄存器 + 位域解码）、`probe_read_variable`（按 ELF 符号和 DWARF 类型读全局变量 / 结构体 / 数组）、`probe_symbolize`（地址 → 函数+偏移 / 文件:行）、`probe_rtos_threads`、`probe_diagnose_fault`（故障位解释 + PC/LR 符号化）。
  - 协议：`modbus_read`、`canopen_sdo_read`（含分段上传）、`sftp_list`、`util_checksum`、`util_convert`。
  - Lua：`script_list / read / check`（只编译，不运行）、`script_status`。
- 控制工具（需勾选「允许控制」，默认关闭）：`serial_open / close / send / set_lines / transact`、`net_open / send / close / transact`、`can_send`、`modbus_write`、`canopen_sdo_write`、`canopen_nmt`、`probe_connect / disconnect / reset / halt / resume`、`probe_write_memory`、`probe_write_peripheral`、`rtt_start / stop / write / status`、`swo_start / stop / status`、`script_save`、`script_run`（默认 `etools.flash` 只读）、`script_stop`、`sftp_get`。
- 危险工具（需再勾选「允许危险操作」，**且每次调用都会弹窗由你确认**）：`flash_erase`、`flash_program`、`option_bytes_write`（弹窗列出每个字段的改动，解除读保护会提示“将擦除整片 Flash”，RDP Level 2 一律拒绝）、`serial_file_transfer`、`sftp_put`、`ssh_exec`，以及 `script_run allow_flash=true`。耗时操作以任务方式运行，返回 `job_id` 后用 `job_status` 轮询。
- 安全：
  - 只监听 `127.0.0.1`，校验 Host / Origin（防 DNS 重绑定）并要求 Bearer 令牌；令牌保存在独立的 0600 文件中，不写入 `config.json`。
  - 文件读取白名单：Agent 只能读取 MCP 输出目录（配置目录下的 `mcp_files`）、「烧录」页当前固件所在目录（仅该目录下的文件），以及你在 MCP 页「允许 Agent 读取的文件夹」里添加的目录；并且按用途限制扩展名（固件 / ELF / SVD / DBC / EDS / Lua）。Agent 生成的文件只写入输出目录，文件名会被清理。
  - 写内存策略：只允许写 RAM 和普通外设寄存器；Flash、选项字节、Flash 控制器寄存器（STM32 / GD32 / AT32 / nRF）和 0xE0000000 以上的内核系统区一律拒绝；未识别芯片系列时只允许写 RAM。
  - SSH / SFTP 只使用「终端」页已经连接的会话，Agent 接触不到密码或私钥。
  - 单次返回内容限制在 60k 字符。
- 仅支持 stdio 的客户端可使用 `python -m etools.mcp_stdio --url http://127.0.0.1:8765/mcp`（令牌通过环境变量 `ETOOLS_MCP_TOKEN` 传入）转发。

## 设置记忆

界面里的选项（勾选、下拉、数值、芯片 / 仿真器选择、最后打开的工具页等）会自动保存到配置目录的 `config.json`，重启后恢复，无需重复设置。只有会隐藏数据或弹出文件对话框的临时项（接收过滤、暂停、自动保存日志）以及SSH / MQTT 密码默认不保存。

**记住密码（可选）**：SSH 终端与 MQTT 登录表单有「记住密码」复选框，只有勾选才会保存；取消勾选即删除。密码单独存放在配置目录的 `secrets.json`（权限 0600，明文，与 ssh 私钥同级的保护），不会进入 `config.json`，也不会被项目配置导出或分享。涉及敏感账号的密码请不要勾选。MCP 访问令牌保存在配置目录的 `mcp_token`（0600），重启后保持不变。

MCP 的「允许控制」「允许危险操作」出于安全**不会被记住**，每次启动后需重新开启；关闭「需要访问令牌」时，Agent 只能读取，且该开关同样不被记住。请勿把 MCP 端口经 SSH / 端口映射暴露给他人。

## 项目配置与联调

- **文件 → 项目配置**：保存当前芯片、固件、串口/网络/CAN/SSH 参数、脚本选择和联调参数；可复制、导入、导出项目 JSON。应用项目之前需断开连接并停止任务。固件和脚本仍使用本机路径/名称，分享配置时需另行提供这些文件。
- **文件 → 烧录与联调**：先连接探针和串口，再选择固件，填写可选启动标记、测试命令和预期响应。流程按烧录、复位、启动等待、发送、响应判定执行；报告包含每步结果和时间。停止会等待当前烧录/复位结束。
- **查看 → 显示工具名称**：切换图标导航与带名称导航。工具图标上的绿色/黄色标记表示已连接/正在执行任务。
- 收发监视器 **保存采集 / 回放采集**：JSON 保留原始时间、方向、对端与字节数据；回放按原始间隔显示到监视器，不向设备发送。内存保留最近 5000 条且最多 4 MiB，单条最多 64 KiB；长时间完整记录使用自动日志。
- **暂停显示**继续采集，恢复后显示保留的记录。文本导出包含当前保留的原始记录；普通日志保存当前显示内容。
- Lua 脚本运行在受限环境：无 `os` / `io` / `require` / `debug`，无法调用 Python，`load` 只接受文本代码。脚本仍可烧录、收发数据和操作 SSH，只运行可信来源的脚本。
- 脚本切换、新建、模板替换和退出提供未保存保护；删除脚本移入配置目录的 `scripts/trash`，可从脚本页工具栏 **恢复最近删除** 找回。

## 日志策略

- **Program**：底部全局操作日志 + 进度条（烧录/连接/探针）
- **Serial / Ethernet**：页内收发监视，不占用全局日志
- **Terminal**：页内 SSH 输出 + 下方 SFTP 面板
- 窗口状态栏显示探针连接状态（跨工具共享）

## 环境要求

- Python 3.10+
- pyOCD、PySide6、pyserial、paramiko、python-can（见依赖）
- 对应探针驱动（ST-Link / J-Link / CMSIS-DAP）

## 安装

```powershell
pip install -e ".[dev]"
```

## 运行

需要 Python 3.10 或更新版本。请使用已经安装依赖的 etools 环境；conda 的 base 解释器版本不够，启动时会直接提示切换环境。

```powershell
conda activate etools
python -m etools
```

## 测试

```powershell
pytest
```

`tests/e2e_link_tools.py` 需要真实串口对（COM1↔COM2）、本机网络和内置 SSH 服务，不在 pytest/CI 中运行，手动执行：`python tests/e2e_link_tools.py`。

## 打包

### Windows（`.bat`，无需执行策略）

```bat
cd /d D:\Code\ETools
packaging\package_windows.bat
:: 可选
packaging\package_windows.bat --clean
packaging\package_windows.bat --portable-only
packaging\package_windows.bat --no-installer
```

产物（`dist\release\`）：

| 文件 | 说明 |
|------|------|
| `ETools-portable-<ver>-win64.zip` | 便携包，解压即用 |
| `ETools-setup-<ver>-win64.exe` | 安装包（需 Inno Setup 或 NSIS） |
| `dist\ETools\ETools.exe` | PyInstaller onedir 原始目录 |

安装包依赖任选其一：

- [Inno Setup 6](https://jrsoftware.org/isdl.php)（推荐，脚本 `packaging/etools.iss`）
- [NSIS](https://nsis.sourceforge.io/Download)（脚本 `packaging/etools.nsi`）

未安装编译器时会跳过安装包，便携包仍会生成。

### Ubuntu / Linux

```bash
bash packaging/package_linux.sh
# 可选
bash packaging/package_linux.sh --clean
bash packaging/package_linux.sh --portable-only
bash packaging/package_linux.sh --skip-appimage
```

产物（`dist/release/`）：

| 文件 | 说明 |
|------|------|
| `ETools-portable-<ver>-linux-x86_64.tar.gz` | 便携包（内含 `install_desktop.sh` 可装桌面图标） |
| `ETools-<ver>-amd64.deb` | Debian/Ubuntu 安装包（多尺寸 hicolor 图标；包名 `etools`） |
| `ETools-<ver>-x86_64.AppImage` | AppImage（需 appimagetool；含 `.DirIcon`） |

便携包装桌面集成：

```bash
tar -xzf ETools-portable-*-linux-*.tar.gz
cd ETools
./install_desktop.sh   # 写入 ~/.local/share/{applications,icons}
```

系统依赖（Ubuntu）：

```bash
sudo apt-get install -y libusb-1.0-0 libgl1 libxkbcommon0 libdbus-1-3 libxcb-cursor0
# deb 打包
sudo apt-get install -y dpkg-dev
# AppImage（任选）
# 下载 appimagetool 到 tools/appimagetool 并 chmod +x
```

## 发布

打 Tag 即触发 GitHub Actions（`.github/workflows/release.yml`）：

1. 校验 Tag（`vX.Y.Z`）与 `etools/__init__.py` 中 `__version__` 一致  
2. 跑测试  
3. 在 Windows / Linux 上打包  
4. 创建 GitHub Release 并上传安装包  

```bash
# 1. 改版本号
# etools/__init__.py: __version__ = "0.2.0"

# 2. 提交并打 Tag
git add etools/__init__.py
git commit -m "Release v0.2.0"
git tag v0.2.0
git push origin main --tags
```

应用内：启动后自动检查一次；菜单 **帮助 → 检查更新…** 可手动检查（读取 GitHub Releases API）。发现新版本时，弹窗会以 Markdown 渲染更新说明，并支持**下载更新**（下载后按 Release 公布的 SHA-256 校验，不一致则丢弃）；打包版（安装目录 / 便携包 / AppImage）下载完成后可**自动安装并重启**。源码运行时仅下载安装包，需手动升级。

仓库地址见文首；应用 **帮助 → 关于** 中也有 GitHub 链接入口。

操作流程和帧协议（Studio/JSON、`key=value`、HEX 结构、姿态角、地图坐标、EVM1）写在 [docs/guide.md](docs/guide.md)。应用内打开：**帮助 → 使用教程…**。

## 架构

```
etools/
├── app.py              # 应用入口
├── config.py           # 配置管理（含 tools.* 偏好）
├── logger.py           # 日志
├── i18n.py             # 中英文案
├── core/               # 业务核心（无 UI 依赖）
│   ├── models.py       # 数据模型
│   ├── probe.py        # 探针抽象
│   ├── pyocd_driver.py # pyOCD 后端
│   ├── operations.py   # 烧录/擦除/读取/校验 门面
│   ├── serial_link.py  # 串口链路
│   ├── net_link.py     # TCP/UDP 链路
│   ├── ssh_link.py     # SSH/SFTP 链路
│   └── updater.py      # 应用更新
└── ui/                 # PySide6 界面
    ├── main_window.py  # 窗口编排（业务 + 状态栏）
    ├── shell.py        # 左侧工具 rail + 页栈 + 工具栏
    ├── runtime.py      # OpRunner / Worker（统一后台任务）
    ├── tool_prefs.py   # 工具参数持久化
    ├── styles.py       # QSS 主题
    ├── icons.py        # 主题感知图标
    ├── forms/          # Qt Designer 可编辑面板 .ui
    └── tools/
        ├── base.py         # ToolPage（左上下文 + 右工作区）
        ├── program_page.py # 烧录工作区
        ├── serial_page.py
        ├── ethernet_page.py
        ├── terminal_page.py
        └── sftp_panel.py
packaging/              # PyInstaller 打包
tests/                  # pytest 单元测试
docs/icons/             # 图标设计规范 + 生成脚本
```

所有工具页共用 `ToolPage` 布局语言；后台任务统一走 `etools.ui.runtime.OpRunner`。
工具页通过 `toolbar_actions()` 向 `ToolShell` 暴露公开动作，不再依赖私有 `_on_*`。

## Qt Designer

界面布局在 `etools/ui/forms/*.ui`，可直接用 **Qt Designer** 打开编辑：

```powershell
# Windows（若已安装 Qt）
designer etools\ui\forms\main_window.ui
```

Python 侧通过 `etools.ui.ui_loader.load_form` / `embed_form` 加载，
控件用 `objectName` 查找（如 `probeCombo`、`programBtn`）。
改完 `.ui` 后无需改布局代码，只要 objectName 保持一致即可。

## 探针支持

通过 pyOCD 原生探针插件：

| 探针 | pyOCD 类型 | 说明 |
|------|------------|------|
| ST-Link V2 / V2-1 / V3 | `stlink` | 原生 USB，支持目标电压读取 |
| SEGGER J-Link | `jlink` | 依赖 pylink-square |
| DAP-Link / CMSIS-DAP | `cmsisdap` | 一等公民，最稳 |

## 目标芯片

使用 pyOCD 内置 target 名称（如 `stm32f103rc`、`nrf52840`、`rp2040`），
也可通过 CMSIS-Pack 扩展更多型号。
