"""UI strings for the MCP server tool."""

ZH = {
    "mcp.profile_serial": "串口 · 收发",
    "mcp.profile_probe": "探针 · 只读",
    "mcp.profile_analysis": "协议与回放 · 只读",
    "mcp.profile_monitor": "监视 · 只读",
    "mcp.agent_port": "独占 MCP 串口收发",
    "mcp.agent_no_port": "请先打开并核对串口",
    "mcp.agent_profile": "选择工具组。诊断数据共享，临时令牌退出后失效。",
    "mcp.agent_name": "Agent 名称（字母、数字、短横线、下划线）",
    "mcp.agent_revoke": "撤销",
    "mcp.agent_add": "新建 Agent",
    "mcp.agent_main": "主令牌 · 全部工具",
    "tool.mcp": "MCP 服务",
    "tool.mcp_tip": "让 AI Agent 通过 MCP 访问探针 / 串口 / 网口 / CAN / MQTT",
    "mcp.title": "MCP 服务器",
    "mcp.port": "监听端口",
    "mcp.autostart": "启动软件时自动开启",
    "mcp.allow_control": "允许 Agent 控制设备",
    "mcp.allow_control_tip": (
        "关闭时 Agent 只能读取：状态、日志、已捕获的数据、内存。\n"
        "开启后还可连接 / 断开探针、复位、打开关闭串口和网口、发送数据。\n"
        "出于安全，此开关不会被记住，每次启动软件后都需要重新开启。"
    ),
    "mcp.require_token": "需要访问令牌",
    "mcp.require_token_tip": (
        "只有带正确令牌的请求才会被接受。建议保持开启；"
        "关闭后 Agent 只能读取，不能执行任何控制操作，且此开关不会被记住。"
        "请勿把 MCP 端口通过 SSH 转发 / 端口映射给他人，令牌是唯一的防线。"
    ),
    "mcp.start": "启动服务",
    "mcp.stop": "停止服务",
    "mcp.status_on": "运行中 · {url}",
    "mcp.status_off": "未启动",
    "mcp.status_err": "启动失败：{err}",
    "mcp.control_on_warn": (
        "已允许 Agent 控制设备：它可以复位目标、打开串口并发送数据。只在你信任该 Agent 时开启。"
    ),
    "mcp.local_only": "仅监听本机 127.0.0.1，不会暴露到网络。",
    "mcp.tab.connect": "接入",
    "mcp.tab.tools": "工具",
    "mcp.tab.activity": "调用记录",
    "mcp.url": "服务地址",
    "mcp.token": "访问令牌",
    "mcp.token_show": "显示",
    "mcp.token_hide": "隐藏",
    "mcp.token_copy": "复制令牌",
    "mcp.token_new": "重新生成",
    "mcp.token_new_confirm": "重新生成后，已配置的 Agent 需要更新令牌，服务会重启。继续吗？",
    "mcp.token_none": "（未启用令牌）",
    "mcp.client": "客户端",
    "mcp.snippet": "配置内容",
    "mcp.copy": "复制配置",
    "mcp.copied": "已复制到剪贴板",
    "mcp.connect_hint": (
        "1. 点“启动服务”。2. 把下面的配置粘贴到 Agent 的 MCP 设置里。"
        "3. 让 Agent 先调用 get_overview。"
    ),
    "mcp.stdio_note": "内置转发脚本需要 Python 3.10+，请保持 ETools 服务运行。",
    "mcp.codex_note": "请在启动 Codex 的环境中设置 ETOOLS_MCP_TOKEN，命令中不包含令牌。",
    "mcp.copy_note": "点击复制配置会包含完整令牌，请勿分享。",
    "mcp.col.name": "工具",
    "mcp.col.access": "权限",
    "mcp.col.desc": "说明",
    "mcp.access.read": "只读",
    "mcp.access.control": "需控制权限",
    "mcp.col.time": "时间",
    "mcp.col.tool": "工具",
    "mcp.col.result": "结果",
    "mcp.col.ms": "耗时 ms",
    "mcp.col.args": "参数",
    "mcp.col.summary": "返回",
    "mcp.result.ok": "成功",
    "mcp.result.fail": "失败",
    "mcp.activity_clear": "清空记录",
    "mcp.activity_empty": "还没有 Agent 调用。",
    "mcp.allow_dangerous": "允许危险操作（擦除 / 烧录 / 选项字节）",
    "mcp.allow_dangerous_tip": (
        "需要先开启“允许 Agent 控制设备”。\n"
        "开启后 Agent 才能请求擦除、烧录、修改选项字节、串口文件传输、SFTP 上传和 SSH 命令；\n"
        "每一次调用仍会弹窗，由你确认后才会执行。"
    ),
    "mcp.dangerous_on_warn": (
        "已允许危险操作：Agent 可以请求擦除、烧录、改写选项字节，以及在远端执行命令。"
        "每次都会弹窗让你确认，请仔细核对内容。"
    ),
    "mcp.extra_dirs": "允许 Agent 读取的文件夹",
    "mcp.extra_dirs_hint": (
        "Agent 读取固件 / ELF / SVD / DBC / 脚本只限于：输出目录、“烧录”页当前固件所在目录，"
        "以及下面列出的文件夹（每行一个）。"
    ),
    "mcp.extra_dirs_add": "添加文件夹…",
    "mcp.access.dangerous": "危险（需确认）",
    "mcp.confirm.head": "Agent 请求执行下面的操作，是否允许？",
    "mcp.confirm.allow": "允许",
    "mcp.confirm.deny": "拒绝",
    "mcp.confirm.erase": "Agent 请求：擦除 Flash",
    "mcp.confirm.program": "Agent 请求：烧录固件",
    "mcp.confirm.option_bytes": "Agent 请求：修改选项字节",
    "mcp.confirm.transfer": "Agent 请求：通过串口发送文件",
    "mcp.confirm.sftp_put": "Agent 请求：上传文件到远端设备",
    "mcp.confirm.ssh_exec": "Agent 请求：在远端设备执行命令",
    "mcp.confirm.script_flash": "Agent 请求：运行可烧录的 Lua 脚本",
}

EN = {
    "mcp.profile_serial": "Serial · Send and receive",
    "mcp.profile_probe": "Probe · Read only",
    "mcp.profile_analysis": "Protocols and replay · Read only",
    "mcp.profile_monitor": "Monitor · Read only",
    "mcp.agent_port": "Exclusive MCP serial access",
    "mcp.agent_no_port": "Open and verify a serial port first",
    "mcp.agent_profile": "Shared diagnostics. Tokens expire on exit. Select tool group.",
    "mcp.agent_name": "Agent name (letters, digits, - or _)",
    "mcp.agent_revoke": "Revoke",
    "mcp.agent_add": "Add agent",
    "mcp.agent_main": "Main token · All tools",
    "tool.mcp": "MCP Server",
    "tool.mcp_tip": "Let AI agents reach the probe / serial / network / CAN / MQTT through MCP",
    "mcp.title": "MCP server",
    "mcp.port": "Port",
    "mcp.autostart": "Start with ETools",
    "mcp.allow_control": "Allow agents to control devices",
    "mcp.allow_control_tip": (
        "Off: agents can only read status, logs, captured data and memory.\n"
        "On: they can also connect / disconnect the probe, reset, open and close "
        "serial and network links, and send data.\n"
        "For safety this switch is not remembered: turn it on again after each start."
    ),
    "mcp.require_token": "Require access token",
    "mcp.require_token_tip": (
        "Only requests carrying the right token are accepted. Keep this on; with it off "
        "agents are limited to reading and cannot run any control tool, and the switch is not "
        "remembered. Never forward the MCP port over SSH or a port mapping: the token is the "
        "only protection."
    ),
    "mcp.start": "Start server",
    "mcp.stop": "Stop server",
    "mcp.status_on": "Running · {url}",
    "mcp.status_off": "Stopped",
    "mcp.status_err": "Could not start: {err}",
    "mcp.control_on_warn": (
        "Agents may control devices: reset the target, open serial ports and send data. "
        "Enable only for an agent you trust."
    ),
    "mcp.local_only": "Listens on 127.0.0.1 only; nothing is exposed to the network.",
    "mcp.tab.connect": "Connect",
    "mcp.tab.tools": "Tools",
    "mcp.tab.activity": "Activity",
    "mcp.url": "Server URL",
    "mcp.token": "Access token",
    "mcp.token_show": "Show",
    "mcp.token_hide": "Hide",
    "mcp.token_copy": "Copy token",
    "mcp.token_new": "Regenerate",
    "mcp.token_new_confirm": (
        "Agents already configured will need the new token, and the server restarts. Continue?"
    ),
    "mcp.token_none": "(token disabled)",
    "mcp.client": "Client",
    "mcp.snippet": "Configuration",
    "mcp.copy": "Copy config",
    "mcp.copied": "Copied to clipboard",
    "mcp.connect_hint": (
        "1. Press Start server. 2. Paste the config below into the agent's MCP settings. "
        "3. Ask the agent to call get_overview first."
    ),
    "mcp.stdio_note": "The bundled relay requires Python 3.10+. Keep the ETools service running.",
    "mcp.codex_note": "Set ETOOLS_MCP_TOKEN before launching Codex. The command omits it.",
    "mcp.copy_note": "Copy configuration includes the full token. Keep it private.",
    "mcp.col.name": "Tool",
    "mcp.col.access": "Access",
    "mcp.col.desc": "Description",
    "mcp.access.read": "Read-only",
    "mcp.access.control": "Needs control",
    "mcp.col.time": "Time",
    "mcp.col.tool": "Tool",
    "mcp.col.result": "Result",
    "mcp.col.ms": "ms",
    "mcp.col.args": "Arguments",
    "mcp.col.summary": "Returned",
    "mcp.result.ok": "OK",
    "mcp.result.fail": "Failed",
    "mcp.activity_clear": "Clear",
    "mcp.activity_empty": "No agent calls yet.",
    "mcp.allow_dangerous": "Allow dangerous operations (erase / program / option bytes)",
    "mcp.allow_dangerous_tip": (
        "Needs 'Allow agents to control devices' first.\n"
        "Lets agents request erase, program, option byte changes, serial file transfer, "
        "SFTP upload and SSH commands.\nEvery single call still opens a dialog that you "
        "must approve."
    ),
    "mcp.dangerous_on_warn": (
        "Dangerous operations are allowed: agents may request erase, program, option byte "
        "changes and remote commands. Each call asks you in a dialog; read it carefully."
    ),
    "mcp.extra_dirs": "Folders agents may read",
    "mcp.extra_dirs_hint": (
        "Agents may read firmware / ELF / SVD / DBC / scripts only from the output folder, the "
        "folder of the firmware chosen in the Program tool, and the folders below (one per line)."
    ),
    "mcp.extra_dirs_add": "Add folder…",
    "mcp.access.dangerous": "Dangerous (confirmed)",
    "mcp.confirm.head": "An agent asks to do the following. Allow it?",
    "mcp.confirm.allow": "Allow",
    "mcp.confirm.deny": "Deny",
    "mcp.confirm.erase": "Agent request: erase flash",
    "mcp.confirm.program": "Agent request: program firmware",
    "mcp.confirm.option_bytes": "Agent request: change option bytes",
    "mcp.confirm.transfer": "Agent request: send a file over serial",
    "mcp.confirm.sftp_put": "Agent request: upload a file to the remote device",
    "mcp.confirm.ssh_exec": "Agent request: run a command on the remote device",
    "mcp.confirm.script_flash": "Agent request: run a Lua script that may flash",
}
