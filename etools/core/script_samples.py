"""Bundled example Lua scripts (tutorials), seeded into the user scripts folder.

Samples are teaching material: each one documents the API it uses and a
realistic flow a user can copy.  Missing files are written on first open;
existing files are never overwritten unless ``force=True``.
"""

from __future__ import annotations

from etools.core import script_store

#: name -> source
SAMPLES: dict[str, str] = {
    "DeteXLight_读取状态": """-- 先在 Protobuf 页选择 DeteXLight.proto，串口页连接 115200 8N1。
-- 仅读取一次状态。脚本运行时请暂停其他轮询，确保只有一条请求在途。
local pb, serial = etools.protobuf, etools.serial
assert(serial.opened(), "Open the DeteXLight serial port first")
local prefix = "detex.light.v1."
local request = pb.encode(prefix.."Request", "seq: 1 get { target: GET_TARGET_STATUS }")
local wire = pb.detex_wrap(request)
local u = etools.util
serial.recv(65536) -- 清理本脚本的历史收包缓存，不清除时间轴
assert(serial.write(u.unhex(wire)), "Serial queue busy")
local buf = ""
for i=1,100 do
    etools.app.sleep(15)
    buf = buf .. u.hex(serial.recv()):gsub(" ", "")
    while #buf >= 10 do
        local start = buf:find("A55A01", 1, true)
        if not start then buf = buf:sub(-5); break end
        buf = buf:sub(start)
        if #buf < 10 then break end
        local n = tonumber(buf:sub(9,10)..buf:sub(7,8),16)
        if n < 1 or n > 512 then
            buf = buf:sub(3)
        elseif #buf < (n+9)*2 then break
        else
            local payload = pb.detex_unwrap(buf:sub(1,(n+9)*2))
            buf = buf:sub((n+9)*2+1)
            local msg = prefix.."DeviceMessage"
            local values = pb.fields(msg,payload)
            if values["response.seq"] == 1 then
                print(pb.decode(msg,payload))
                assert(not values["response.error"], "Device reported an error")
                return
            end
        end
    end
end
error("GET STATUS timeout")
""",
    "DeteXLight_batch": """-- 在 Protobuf 页选 DeteXLight.proto，启用 DeteXLight 预设并连接主串口。
-- 每次只有一个 GET STATUS 在途。失败即停止，避免继续向异常设备发请求。
local pb, serial = etools.protobuf, etools.serial
assert(serial.opened(), "Open the DeteXLight serial port first")
local prefix = "detex.light.v1."
local function check_status(seq)
    local request = pb.encode(prefix.."Request", "seq: "..seq.." get { target: GET_TARGET_STATUS }")
    local wire = pb.detex_wrap(request)
    local u = etools.util
    serial.recv(65536) -- 清理本脚本的历史收包缓存，不清除时间轴
    assert(serial.write(u.unhex(wire)), "Serial queue busy")
    local buf = ""
    for i=1,100 do
        etools.app.sleep(15)
        buf = buf .. u.hex(serial.recv()):gsub(" ", "")
        while #buf >= 10 do
            local start = buf:find("A55A01", 1, true)
            if not start then buf = buf:sub(-5); break end
            buf = buf:sub(start)
            if #buf < 10 then break end
            local n = tonumber(buf:sub(9,10)..buf:sub(7,8),16)
            if n < 1 or n > 512 then
                buf = buf:sub(3)
            elseif #buf < (n+9)*2 then break
            else
                local payload = pb.detex_unwrap(buf:sub(1,(n+9)*2))
                buf = buf:sub((n+9)*2+1)
                local msg = prefix.."DeviceMessage"
                local values = pb.fields(msg,payload)
                if values["response.seq"] == seq then
                    assert(not values["response.error"], "Device reported an error")
                    assert(values["response.status.run_mode"],"Missing status")
                    return "seq="..seq.." supply_mv="..tostring(values["response.status.supply_mv"])
                end
            end
        end
    end
    error("GET STATUS timeout")
end
for seq=1,20 do
    local ok = etools.test.case("GET STATUS #"..seq, function() return check_status(seq) end)
    if not ok then break end
    etools.app.sleep(50)
end
assert(etools.test.summary().failed==0, "GET STATUS failed")
""",
    "0_入门教程": (
        "-- ETools Lua 入门\n"
        "-- 本脚本演示最常用的 API。先在串口/烧录等页连接设备，再点「运行」。\n"
        "--\n"
        "-- 模块一览：\n"
        "--   etools.app     log / sleep / stopped / version\n"
        "--   etools.util    hex / unhex / checksum / append_checksum / verify_checksum\n"
        "--   etools.serial  opened / send / send_hex / write / recv / expect / plot\n"
        "--   etools.net     opened / send / recv / expect / plot\n"
        "--   etools.term    opened / send / recv\n"
        "--   etools.can     send / nmt / sdo_read / sdo_write / recv / expect_id / opened\n"
        "--   etools.flash   connected / erase_all / erase_range / program / read_mem / reset\n"
        "--   etools.frames  recv / wait / latest / publish / clear（解析后的数据帧）\n"
        "--   etools.dash    widgets / values / source / push / add / remove（仪表盘）\n"
        "--   etools.map     points / last / add / clear / source / bind（地图）\n"
        "\n"
        "etools.app.log('hello from Lua')\n"
        "\n"
        "-- 编码示例：十六进制字符串 <-> 字节\n"
        "local raw = etools.util.unhex('48 65 6C 6C 6F')\n"
        "etools.app.log('bytes as hex: ' .. etools.util.hex(raw))\n"
        "\n"
        "-- 长循环里应检查 app.stopped()，方便用户随时中断\n"
        "for i = 1, 3 do\n"
        "  if etools.app.stopped() then\n"
        "    etools.app.log('stopped by user')\n"
        "    return\n"
        "  end\n"
        "  etools.app.log('tick ' .. i)\n"
        "  etools.app.sleep(200)\n"
        "end\n"
        "\n"
        "etools.app.log('tutorial done')\n"
    ),
    "1_定时发送": (
        "-- 定时发送教程\n"
        "-- 场景：设备每隔一段时间需要 AT 心跳。\n"
        "-- 前置：串口页已打开串口。\n"
        "--\n"
        "--   serial.opened()    串口是否已打开\n"
        "--   serial.send(text)  按当前发送格式/行尾/校验发送\n"
        "--   app.sleep(ms)      等待毫秒（不卡界面）\n"
        "\n"
        "if not etools.serial.opened() then\n"
        "  etools.app.log('请先打开串口')\n"
        "  return\n"
        "end\n"
        "\n"
        "local interval = 200\n"
        "local count = 5\n"
        "for i = 1, count do\n"
        "  etools.serial.send('AT')\n"
        "  etools.app.log('heartbeat #' .. i)\n"
        "  etools.app.sleep(interval)\n"
        "end\n"
        "etools.app.log('heartbeat finished')\n"
    ),
    "2_CRC校验": (
        "-- CRC / 校验教程\n"
        "-- 场景：给 Modbus 等二进制帧自动补校验，或核对帧尾。\n"
        "--\n"
        "--   util.unhex('01 03')            -> 字节\n"
        "--   util.hex(bytes)                -> '01 03'\n"
        "--   util.append_checksum(data, algo)\n"
        "--   util.verify_checksum(frame, algo)\n"
        "--   algo: xor sum8 sum16 crc8 crc16_modbus crc16_ccitt crc32\n"
        "\n"
        "local body = etools.util.unhex('01 03 00 00 00 01')\n"
        "local frame = etools.util.append_checksum(body, 'crc16_modbus')\n"
        "etools.app.log('body  ' .. etools.util.hex(body))\n"
        "etools.app.log('frame ' .. etools.util.hex(frame))\n"
        "assert(etools.util.verify_checksum(frame, 'crc16_modbus'))\n"
        "etools.app.log('verify OK')\n"
        "\n"
        "-- 串口已打开时发出整帧（发送格式选 HEX、行尾选「无」更干净）\n"
        "etools.serial.send_hex(etools.util.hex(frame))\n"
    ),
    "3_ASCII与HEX转换": (
        "-- ASCII / HEX 转换教程\n"
        "-- 场景：十六进制日志转可读文本，或把指令变成 HEX 发出。\n"
        "--\n"
        "--   util.unhex(str) -> 字节\n"
        "--   util.hex(bytes) -> 'AA BB CC'\n"
        "--   serial.recv(n)  -> 最多取 n 字节（不阻塞）\n"
        "\n"
        "local text_bytes = etools.util.unhex('48 65 6C 6C 6F 20 57 6F 72 6C 64')\n"
        "etools.app.log('hex dump: ' .. etools.util.hex(text_bytes))\n"
        "\n"
        "local chunk = etools.serial.recv(512)\n"
        "if chunk == '' then\n"
        "  etools.app.log('no data in buffer (open serial first)')\n"
        "else\n"
        "  etools.app.log('RX hex: ' .. etools.util.hex(chunk))\n"
        "end\n"
        "\n"
        "etools.serial.send_hex('AA 55 01 02')\n"
    ),
    "4_自动烧录流程": (
        "-- 自定义烧录流程教程\n"
        "-- 场景：固定「擦除 -> 烧录 -> 校验读回 -> 复位」产线步骤。\n"
        "-- 前置：烧录页已连接探针。\n"
        "--\n"
        "--   flash.connected()\n"
        "--   flash.erase_all() / flash.erase_range(addr, size)\n"
        "--   flash.program(path, verify)\n"
        "--   flash.read_mem(addr, size) -> hex 字符串\n"
        "--   flash.reset()\n"
        "\n"
        "if not etools.flash.connected() then\n"
        "  etools.app.log('请先在烧录页连接探针')\n"
        "  return\n"
        "end\n"
        "\n"
        "etools.app.log('step 1: erase')\n"
        "-- etools.flash.erase_all()\n"
        "etools.app.log('step 2: program')\n"
        "-- etools.flash.program('C:/work/app.elf', true)\n"
        "etools.app.log('step 3: read-back sample')\n"
        "-- etools.app.log(etools.flash.read_mem(0x08000000, 16))\n"
        "etools.app.log('step 4: reset')\n"
        "-- etools.flash.reset()\n"
        "etools.app.log('flash flow done (steps commented for safety)')\n"
    ),
    "5_串口问答": (
        "-- 串口问答教程（send + expect）\n"
        "-- 场景：AT 设备初始化，发命令并等待关键字。\n"
        "--\n"
        "--   serial.send(text)\n"
        "--   serial.expect(needle, timeout_ms) -> true/false\n"
        "\n"
        "etools.serial.send('AT+GMR')\n"
        "if etools.serial.expect('OK', 2000) then\n"
        "  etools.app.log('device ready')\n"
        "else\n"
        "  etools.app.log('timeout — check baud / wiring')\n"
        "end\n"
        "\n"
        "local cmds = { 'ATE0', 'AT+CMEE=2', 'AT+CGMR' }\n"
        "for _, c in ipairs(cmds) do\n"
        "  etools.serial.send(c)\n"
        "  etools.app.sleep(100)\n"
        "end\n"
    ),
    "6_网络与终端": (
        "-- 网络 / SSH 终端教程\n"
        "-- 场景：TCP 调试或远程执行命令（先在对应页建立连接）。\n"
        "--\n"
        "--   net.opened() / net.send(text) / net.expect(needle, timeout_ms)\n"
        "--   term.opened() / term.send(cmd) / term.recv(n)\n"
        "\n"
        "if not etools.net.opened() then\n"
        "  etools.app.log('请先连接网络')\n"
        "else\n"
        "  etools.net.send('ping')\n"
        "  if etools.net.expect('pong', 1000) then\n"
        "    etools.app.log('net reply')\n"
        "  else\n"
        "    etools.app.log('no net reply in 1s')\n"
        "  end\n"
        "end\n"
        "\n"
        "-- 交互终端已连接时，send 写入会话，recv 取回显\n"
        "-- if etools.term.opened() then\n"
        "--   etools.term.send('uname -a')\n"
        "--   etools.app.sleep(300)\n"
        "--   etools.app.log(etools.term.recv(512))\n"
        "-- end\n"
    ),
    "7_完整联调流水线": (
        "-- 完整联调流水线（串口）\n"
        "-- 综合：连通性检查 -> 配置 -> 循环上报（带 CRC）。\n"
        "-- 前置：串口已打开。\n"
        "\n"
        "etools.serial.send('AT')\n"
        "if not etools.serial.expect('OK', 1500) then\n"
        "  etools.app.log('device not responding')\n"
        "  return\n"
        "end\n"
        "\n"
        "etools.serial.send('AT+UART=115200,8,1,NONE')\n"
        "etools.app.sleep(200)\n"
        "\n"
        "for i = 1, 5 do\n"
        "  etools.serial.send('AT+READ?')\n"
        "  etools.app.sleep(300)\n"
        "  local body = etools.util.unhex(string.format('01 04 00 %02X', i))\n"
        "  local frame = etools.util.append_checksum(body, 'crc16_modbus')\n"
        "  etools.serial.send_hex(etools.util.hex(frame))\n"
        "  etools.app.log('frame ' .. i .. ' sent')\n"
        "end\n"
        "\n"
        "etools.app.log('pipeline done')\n"
    ),
    "8_Modbus读寄存器": (
        "-- Modbus RTU 读保持寄存器教程\n"
        "-- 场景：01 从站读 0x0000 起 2 个寄存器（CRC-16/MODBUS）。\n"
        "-- 也可直接用串口工具栏「Modbus RTU 构造器」图形化生成。\n"
        "\n"
        "local body = etools.util.unhex('01 03 00 00 00 02')\n"
        "local frame = etools.util.append_checksum(body, 'crc16_modbus')\n"
        "etools.app.log('request ' .. etools.util.hex(frame))\n"
        "etools.serial.send_hex(etools.util.hex(frame))\n"
        "etools.app.sleep(200)\n"
        "local resp = etools.serial.recv(64)\n"
        "if resp ~= '' then\n"
        "  etools.app.log('response ' .. etools.util.hex(resp))\n"
        "  if etools.util.verify_checksum(resp, 'crc16_modbus') then\n"
        "    etools.app.log('CRC OK')\n"
        "  else\n"
        "    etools.app.log('CRC FAIL')\n"
        "  end\n"
        "end\n"
    ),
    "9_仪表盘与地图二次处理": (
        "-- 仪表盘 / 地图二次处理教程\n"
        "-- 数据流：串口/网络/MQTT 解析出的帧 -> etools.frames -> 脚本计算\n"
        '--        -> etools.frames.publish{...}（来源 "lua"）-> 仪表盘 / 地图再次显示\n'
        "-- 前置：串口或网络页已打开，绘图解析能得到 speed、lat、lon 字段。\n"
        "--\n"
        "--   frames.recv(max, source)       取出排队的帧 { {source=, fields={...}, time=}, ... }\n"
        "--   frames.wait(timeout_ms, src)   等待一帧，超时返回 nil\n"
        "--   frames.latest(source)          各字段的最新值\n"
        '--   frames.publish(fields)         发布处理结果，来源为 "lua"（不会回流到 recv）\n'
        "--   dash.widgets() / dash.values() 控件列表 / 控件当前显示值\n"
        "--   dash.source(name)              切换仪表盘数据源：any/serial/ethernet/mqtt/lua\n"
        "--   dash.push(fields)              只推给仪表盘显示（地图不接收）\n"
        "--   dash.add{type=, title=, bind=, unit=, min=, max=} / dash.remove(index)\n"
        "--   map.points(n) / map.last() / map.add(lat, lon) / map.clear()\n"
        "--   map.source(name) / map.bind(lat_field, lon_field)\n"
        "\n"
        "etools.dash.source('lua')\n"
        "etools.map.source('lua')\n"
        "etools.map.bind('lat', 'lon')\n"
        "if #etools.dash.widgets() == 0 then\n"
        "  etools.dash.add{type = 'value', title = '平均速度', bind = 'speed_avg', unit = 'm/s'}\n"
        "  etools.dash.add{type = 'plot', title = '累计里程', bind = 'dist_m', unit = 'm'}\n"
        "end\n"
        "\n"
        "local function haversine(lat1, lon1, lat2, lon2)\n"
        "  local p1, p2 = math.rad(lat1), math.rad(lat2)\n"
        "  local dp, dl = p2 - p1, math.rad(lon2 - lon1)\n"
        "  local a = math.sin(dp / 2) ^ 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ^ 2\n"
        "  return 2 * 6371000 * math.asin(math.sqrt(a))\n"
        "end\n"
        "\n"
        "local window, sum, dist = {}, 0, 0\n"
        "local last_lat, last_lon\n"
        "while not etools.app.stopped() do\n"
        "  local f = etools.frames.wait(500)\n"
        "  if f then\n"
        "    local v, out = f.fields, {}\n"
        "    if v.speed then\n"
        "      -- 10 点滑动平均\n"
        "      table.insert(window, v.speed)\n"
        "      sum = sum + v.speed\n"
        "      if #window > 10 then sum = sum - table.remove(window, 1) end\n"
        "      out.speed_avg = sum / #window\n"
        "    end\n"
        "    if v.lat and v.lon then\n"
        "      if last_lat then dist = dist + haversine(last_lat, last_lon, v.lat, v.lon) end\n"
        "      last_lat, last_lon = v.lat, v.lon\n"
        "      out.lat, out.lon, out.dist_m = v.lat, v.lon, dist\n"
        "    end\n"
        "    if next(out) then etools.frames.publish(out) end\n"
        "  end\n"
        "end\n"
    ),
    "绘图帧": (
        "-- 把串口收到的 internal,a,b,c 实时画成曲线\n"
        "-- 先打开串口。脚本会一直读数据，直到在「运行脚本」菜单里点停止。\n"
        "-- 监视区会显示「脚本运行中」以及每一帧。\n"
        "--\n"
        "--   serial.plot({a=5, b=4, c=16})   字段表，直接绘图\n"
        "--   serial.plot({5, 4, 16})         按字段名输入框命名\n"
        "--   serial.plot('/*5,4,16*/')       字符串按当前解析模式\n"
        "\n"
        "if not etools.serial.opened() then\n"
        "  etools.app.log('请先打开串口，再运行绘图帧')\n"
        "  return\n"
        "end\n"
        "etools.app.log('正在监听 internal,a,b,c')\n"
        "local pending = ''\n"
        "while not etools.app.stopped() do\n"
        "  local chunk = etools.serial.recv(512)\n"
        "  if chunk == '' then\n"
        "    etools.app.sleep(40)\n"
        "  else\n"
        "    pending = pending .. chunk\n"
        "    while true do\n"
        "      local line, rest = pending:match('([^\\r\\n]*)[\\r\\n]+(.*)')\n"
        "      if not line then break end\n"
        "      pending = rest\n"
        "      local a, b, c = line:match('internal,([%d%.%-]+),([%d%.%-]+),([%d%.%-]+)')\n"
        "      if a then\n"
        "        etools.serial.plot({a = tonumber(a), b = tonumber(b), c = tonumber(c)})\n"
        "        etools.app.log('plot ' .. a .. ',' .. b .. ',' .. c)\n"
        "      end\n"
        "    end\n"
        "  end\n"
        "end\n"
    ),
    "CANopen心跳与SDO": (
        "-- CANopen 基础教程\n"
        "-- 前置：CAN 页已打开总线（可先用 Virtual bus 自测）。\n"
        "--\n"
        "--   can.opened()                    总线是否打开\n"
        "--   can.send(id, hex, ext, rtr)     发送原始帧\n"
        "--   can.nmt('start'|'stop'|'preop'|'reset', node)\n"
        "--   can.sdo_read(node, index, sub)\n"
        "--   can.sdo_write(node, index, sub, '0x..' | 'DE AD')\n"
        "--   can.recv(max) / can.expect_id(id, timeout_ms)\n"
        "\n"
        "if not etools.can.opened() then\n"
        "  etools.app.log('请先在 CAN 页打开总线')\n"
        "  return\n"
        "end\n"
        "\n"
        "local node = 1\n"
        "etools.can.nmt('start', node)\n"
        "etools.app.log('NMT start → node ' .. node)\n"
        "\n"
        "-- 读设备类型 0x1000\n"
        "etools.can.sdo_read(node, 0x1000, 0)\n"
        "etools.app.sleep(100)\n"
        "local frames = etools.can.recv(8)\n"
        "for i, f in ipairs(frames or {}) do\n"
        "  etools.app.log(string.format('frame id=0x%X data=%s', f.id or 0, f.data or ''))\n"
        "end\n"
        "\n"
        "-- 等待心跳 0x700+node\n"
        "local hb = etools.can.expect_id(0x700 + node, 2000)\n"
        "if hb then\n"
        "  etools.app.log('heartbeat from node ' .. node)\n"
        "else\n"
        "  etools.app.log('no heartbeat in 2s')\n"
        "end\n"
    ),
}


def ensure_samples(force: bool = False) -> list[str]:
    """Write bundled tutorials into the user folder.

    Built-in samples are refreshed on open so tutorial text stays current;
    user-authored scripts with other names are left untouched.  Pass
    ``force=False`` and name a custom file to avoid overwriting that file.
    """
    written: list[str] = []
    for name, source in SAMPLES.items():
        try:
            current = script_store.load_script(name)
        except OSError:
            current = None
        if force or current is None or current != source:
            script_store.save_script(name, source)
            written.append(name)
    return written
