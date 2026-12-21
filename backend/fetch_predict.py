# -*- coding: utf-8 -*-
"""预测站采集器：Edge CDP → 导航 → 递归 iframe 提取渲染文本 → 解析下一期字段 → 落库 multi_group_summary2。

三家站（中特/金算/聚宝）都是「0149 导航」系统，能直接访问（无验证码）。
采集目标 = 下一期（最新开奖期 + 1）的预测值；占位符字段跳过。
哪吒/米老有滑块验证码，暂不支持（待后续）。
"""
import json, time, re, sqlite3, os, subprocess, urllib.request, urllib.parse
import websocket
from datetime import date, timedelta

BASE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE, "data", "number_warning.db")
CDP_HTTP = "http://172.23.128.1:9224"
RESTART_PS1 = r"C:\Temp\restart_cdp_nw.ps1"
FORCE_RESTART_PS1 = r"C:\Temp\force_restart_cdp_nw.ps1"
# 后端后台启动时 PATH 丢失 Windows system32，powershell.exe 不在 PATH 会 FileNotFoundError，
# 统一用绝对路径调用，避免「9224 不通」假失败。
PS_EXE = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"


def ensure_cdp(timeout=60):
    """确保 CDP Edge 实例存活：调用 Windows 侧 PowerShell 脚本检查/启动（直连 127.0.0.1:9222）。

    注意：Edge 新版本（≥111）强制 remote-debugging 只监听 127.0.0.1（忽略
    --remote-debugging-address=0.0.0.0），从 WSL 跨网络访问 172.23.128.1:9224 会
    超时（portproxy 转发后 Host/源 IP 校验挂起）。所以统一走 PowerShell 脚本在
    Windows 本机访问 127.0.0.1:9222，稳定可靠。返回 True/False。
    """
    try:
        r = subprocess.run(
            [PS_EXE, "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", RESTART_PS1],
            capture_output=True, timeout=timeout,
        )
        out = (r.stdout or b"").decode(errors="replace") + (r.stderr or b"").decode(errors="replace")
        return "CDP_OK" in out or "CDP_ALREADY_RUNNING" in out
    except Exception:
        return False


def force_restart_cdp(timeout=60):
    """强制重启 CDP Edge 实例（无条件 kill edge_nw profile 再启动，清理卡死的 tab/状态）。
    区别于 ensure_cdp：后者 9222 活着就跳过，这里即使活着也强制重启。"""
    try:
        r = subprocess.run(
            [PS_EXE, "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", FORCE_RESTART_PS1],
            capture_output=True, timeout=timeout,
        )
        out = (r.stdout or b"").decode(errors="replace") + (r.stderr or b"").decode(errors="replace")
        return "CDP_OK" in out
    except Exception:
        return False


def close_cdp():
    """Browser.close 优雅关闭 CDP 实例（只关独立实例，不影响用户其它 Edge 窗口）。"""
    try:
        req = urllib.request.Request(CDP_HTTP + "/json/version", method="GET")
        info = json.loads(urllib.request.urlopen(req, timeout=5).read())
        ws_url = info.get("webSocketDebuggerUrl")
        if not ws_url:
            return False
        ws = websocket.create_connection(ws_url, timeout=10, suppress_origin=True)
        ws.send(json.dumps({"id": 1, "method": "Browser.close"}))
        # Browser.close 后连接会断开，recv/close 抛异常属正常，send 成功即视为已关闭
        try:
            ws.recv()
        except Exception:
            pass
        try:
            ws.close()
        except Exception:
            pass
        return True
    except Exception:
        return False

ZODIACS = "鼠牛虎兔龙蛇马羊猴鸡狗猪"
WAVES = {"红波": "红", "蓝波": "蓝", "绿波": "绿"}


# ── CDP 工具 ──────────────────────────────────────────────
def new_tab(url):
    req = urllib.request.Request(CDP_HTTP + f"/json/new?{urllib.parse.quote(url)}", method="PUT")
    return json.loads(urllib.request.urlopen(req, timeout=10).read())["webSocketDebuggerUrl"]


def cdp_call(ws, method, params=None, msg_id=1, timeout=30):
    ws.send(json.dumps({"id": msg_id, "method": method, "params": params or {}}))
    try:
        ws.settimeout(5)  # 单次 recv 超时，防止连接半开时永久阻塞
    except Exception:
        pass
    start = time.time()
    while True:
        if time.time() - start > timeout:
            raise TimeoutError(f"CDP {method} 无响应（>{timeout}s）")
        msg = json.loads(ws.recv())
        if msg.get("id") == msg_id:
            return msg


def eval_js(ws, expression, msg_id=100):
    r = cdp_call(ws, "Runtime.evaluate", {"expression": expression, "returnByValue": True}, msg_id)
    return r.get("result", {}).get("result", {}).get("value")


COLLECT_JS = """
(() => {
  function collect(doc) {
    let out = [doc.body ? doc.body.innerText : ''];
    doc.querySelectorAll('iframe').forEach(f => {
      try { if (f.contentDocument) out = out.concat(collect(f.contentDocument)); } catch(e) {}
    });
    return out;
  }
  return JSON.stringify(collect(document).join('\\n'));
})()
"""


def fetch_text(url, wait=10):
    """CDP 导航到 url，等待渲染，返回页面全部表格文本（递归 iframe）。"""
    ws_url = new_tab(url)
    ws = websocket.create_connection(ws_url, timeout=15, suppress_origin=True)
    try:
        time.sleep(wait)
        raw = eval_js(ws, COLLECT_JS)
    finally:
        try:
            # 关闭采集 tab，防止 tab 堆积导致 CDP 实例卡死/崩溃（Connection to remote host was lost）
            ws.send(json.dumps({"id": 999, "method": "Page.close"}))
        except Exception:
            pass
        try:
            ws.close()
        except Exception:
            pass
    if not raw:
        return ""
    # COLLECT_JS 返回 JSON.stringify 的结果，这里反序列化一次，换行符才还原成真换行
    try:
        return json.loads(raw)
    except Exception:
        return raw


# ── 字段解析工具 ───────────────────────────────────────────
def extract_codes(s):
    """'47 34 17 11 46 23' → '47.34.17.11.46.23'（占位符/非数字返回空）"""
    nums = [int(n) for n in re.findall(r'\d+', s or '') if 1 <= int(n) <= 49]
    return '.'.join(f"{n:02d}" for n in nums) if nums else ''


def extract_zodiacs(s):
    return ''.join(c for c in (s or '') if c in ZODIACS)


def is_placeholder(s):
    if not s:
        return True
    for kw in ('宝', '赌', '？', '待', '更新', '公开', '见证', '收', '发', '财', '暴富', '跟上',
               '实力', '关注', '惊喜', '迷路', '赚钱', '早晚', '只要', '常来', '敢', '来料',
               '必中', '把握', 'APP', '下载', '资料', '不迷路', '开路', '真', '准'):
        if kw in s:
            return True
    return False


def target_period(text):
    """识别下一期期号：'澳门第X期' 最大值（页面预告的下一期）。"""
    nums = [int(n) for n in re.findall(r'澳门第(\d+)期', text)]
    return max(nums) if nums else 0


def milao_target_period(text):
    """米老站目标期：'第X期' 最大值（开奖播报区标题，避开栏目期号/占位符）。"""
    nums = [int(n) for n in re.findall(r'第(\d+)期', text)]
    return max(nums) if nums else 0


def fengyun_target_period(text):
    """风云站目标期：'X期;①码' 最大值（一肖一码系列只有真实值期才有①码，占位期无）。"""
    nums = [int(n) for n in re.findall(r'(\d+)期;①码', text)]
    return max(nums) if nums else 0


# ── 各站解析器（t = 目标期号）──────────────────────────────
def parse_zhongte(text, t):
    f = {}
    # 波色：259期牛逼双波【蓝波红波】（259期有真实值）
    m = re.search(rf'{t}期牛逼双波【(红波|蓝波|绿波)\s*(红波|蓝波|绿波)】', text)
    if m:
        f['zhongte_wave1'] = WAVES.get(m.group(1), '')
        f['zhongte_wave2'] = WAVES.get(m.group(2), '')
    # 六肖/四肖/二肖/6码/4码/2码：免费大公开块（期号行"X期:记住赚钱的网站不难..."，
    #     值在后续 3 行：六肖:值\t6码:值 / 四肖:值\t4码:值 / 二肖:值\t2码:值）
    blk = re.search(rf'{t}期:记住[^\n]*\n([^\n]*?六肖[:：][^\n]*)\n([^\n]*?四肖[:：][^\n]*)\n([^\n]*?二肖[:：][^\n]*)', text)
    if blk:
        seg6, seg4, seg2 = blk.group(1), blk.group(2), blk.group(3)
        m = re.search(r'六肖[:：]([鼠牛虎兔龙蛇马羊猴鸡狗猪]+)', seg6)
        if m and not is_placeholder(m.group(1)):
            f['zhongte_zodiac6'] = m.group(1)
        m = re.search(r'6码[:：]([0-9\s.]+)', seg6)
        if m:
            c = extract_codes(m.group(1))
            if c:
                f['zhongte_codes6'] = c
        m = re.search(r'四肖[:：]([鼠牛虎兔龙蛇马羊猴鸡狗猪]+)', seg4)
        if m and not is_placeholder(m.group(1)):
            f['zhongte_zodiac4'] = m.group(1)
        m = re.search(r'4码[:：]([0-9\s.]+)', seg4)
        if m:
            c = extract_codes(m.group(1))
            if c:
                f['zhongte_codes4'] = c
        m = re.search(r'二肖[:：]([鼠牛虎兔龙蛇马羊猴鸡狗猪]+)', seg2)
        if m and not is_placeholder(m.group(1)):
            f['zhongte_zodiac2'] = m.group(1)
        m = re.search(r'2码[:：]([0-9\s.]+)', seg2)
        if m:
            c = extract_codes(m.group(1))
            if c:
                f['zhongte_codes2'] = c
    # 八码：260期:⑧码 28 21 35 16
    m = re.search(rf'{t}期[:：]⑧码\s*([0-9\s.]+)', text)
    if m:
        c = extract_codes(m.group(1))
        if c:
            f['zhongte_codes8'] = c
    # 12码：260期  04 09 10 16 17 19 20 26 28 40 45 46（期号后 tab，12 个两位号码）
    m = re.search(rf'{t}期\s+((?:\d{{2}}\s+){{11}}\d{{2}})', text)
    if m:
        c = extract_codes(m.group(1))
        if len(c.split('.')) == 12:
            f['zhongte_codes12'] = c
    # 五尾：260期【1尾4尾5尾6尾8尾】
    m = re.search(rf'{t}期【((?:\d尾)+)】', text)
    if m:
        tails = re.findall(r'\d', m.group(1))
        if tails:
            f['zhongte_tail5'] = '.'.join(tails)
    # 单双/大小：第259期: 单数单数单数
    m = re.search(rf'第{t}期[:：]\s*(单数|双数)', text)
    if m:
        f['zhongte_oddeven'] = '单' if m.group(1) == '单数' else '双'
    m = re.search(rf'第{t}期[:：]\s*(大数|小数)', text)
    if m:
        f['zhongte_size'] = '大' if m.group(1) == '大数' else '小'
    # 六码改源「本周必开六码」：257-263期(17 20 22 29 30 35)（管7期，覆盖免费大公开6码）
    m = re.search(r'本周必开六码[^\n]*\n(\d+)-(\d+)期\(([0-9\s.]+)\)', text)
    if m:
        x, y = int(m.group(1)), int(m.group(2))
        if x <= t <= y:
            c = extract_codes(m.group(3))
            if c:
                f['zhongte_codes6'] = c
    # 十三码「七期必出特码数字」：255-261期 12 15 16 ...（管7期）
    _p = text.find('七期必出特码数字')
    if _p >= 0:
        for m in re.finditer(r'(\d+)-(\d+)期\s*([0-9 \t.]+)', text[_p:_p + 3000]):
            x, y = int(m.group(1)), int(m.group(2))
            if x <= t <= y:
                c = extract_codes(m.group(3))
                if len(c.split('.')) == 13:
                    f['zhongte_codes13'] = c
                    break
    # 三期四肖「三期必出生肖」：260期 261期 262期 三期必中（虎羊猴龙）（管3期）
    m = re.search(rf'三期必出生肖[^\n]*\n{t}期\s*\n\d+期\s*\n\d+期\s*三期必中（([鼠牛虎兔龙蛇马羊猴鸡狗猪]+)）', text)
    if m and not is_placeholder(m.group(1)):
        f['zhongte_zodiac4_3q'] = m.group(1)
    return f


def parse_jinsuan(text, t):
    f = {}
    # 六肖王：259期:六肖王<兔鸡狗羊龙虎>
    m = re.search(rf'{t}期[:：]六肖王<([鼠牛虎兔龙蛇马羊猴鸡狗猪]+)>', text)
    if m and not is_placeholder(m.group(1)):
        f['jinsuan_zodiac6'] = m.group(1)
    # 澳门六肖⑥码：提供【澳门六肖⑥码】助您灭庄\n260期\t马01.兔16.牛42.虎17.龙03.鼠19
    # （生肖+号码配对，拆成 zodiac6 + zodiac6_codes，覆盖六肖王）
    m = re.search(rf'{t}期\s*((?:[鼠牛虎兔龙蛇马羊猴鸡狗猪]\d{{2}}\.){{5}}[鼠牛虎兔龙蛇马羊猴鸡狗猪]\d{{2}})', text)
    if m:
        pairs = re.findall(r'([鼠牛虎兔龙蛇马羊猴鸡狗猪])(\d{2})', m.group(1))
        if len(pairs) == 6:
            f['jinsuan_zodiac6'] = ''.join(z for z, _ in pairs)
            f['jinsuan_zodiac6_codes'] = '.'.join(f'{int(n):02d}' for _, n in pairs)
    # 六码：259期:六码 16 22 33 36 15 17
    m = re.search(rf'{t}期[:：]六码\s*([0-9\s.]+)', text)
    if m:
        c = extract_codes(m.group(1))
        if c:
            f['jinsuan_codes6'] = c
    # 五尾：259期原创⑤尾{3.4.5.6.7}（[})]] 字符类写错多一个]，已修）
    m = re.search(rf'{t}期原创⑤?尾[{{(]([0-9.,，\s]+)[}})]', text)
    if m:
        tails = re.findall(r'\d+', m.group(1))
        f['jinsuan_tail5'] = '.'.join(tails) if tails else ''
    # 三码：260期:三码 25 28 30
    m = re.search(rf'{t}期[:：]三码\s*([0-9\s.]+)', text)
    if m:
        c = extract_codes(m.group(1))
        if c:
            f['jinsuan_codes3'] = c
    # 十码（精选）：精选:25 28 30 29 27 31 24 32 22 37√\n260期:六码 ...（靠紧跟的"X期:六码"定位期号）
    m = re.search(rf'精选[:：]\s*([0-9\s.]+)[^\n]*\n{t}期[:：]六码', text)
    if m:
        c = extract_codes(m.group(1))
        if len(c.split('.')) >= 10:
            f['jinsuan_codes10'] = c
    # ㈤肖/⑥码（259期推荐1肖1码 系列，第一个=最新期）
    m = re.search(r'㈤肖([鼠牛虎兔龙蛇马羊猴鸡狗猪]+)', text)
    if m and not is_placeholder(m.group(1)):
        f['jinsuan_zodiac5'] = m.group(1)
    m = re.search(r'⑥码\s*([0-9\s.]+)', text)
    if m:
        c = extract_codes(m.group(1))
        if c:
            f['jinsuan_codes6'] = f.get('jinsuan_codes6') or c
    m = re.search(r'㈢肖([鼠牛虎兔龙蛇马羊猴鸡狗猪]+)', text)
    if m and not is_placeholder(m.group(1)):
        f['jinsuan_zodiac3'] = m.group(1)
    m = re.search(r'④码\s*([0-9\s.]+)', text)
    if m:
        c = extract_codes(m.group(1))
        if c:
            f['jinsuan_codes4'] = c
    m = re.search(r'㈠肖([鼠牛虎兔龙蛇马羊猴鸡狗猪])', text)
    if m and not is_placeholder(m.group(1)):
        f['jinsuan_zodiac1'] = m.group(1)
    m = re.search(r'②码\s*([0-9\s.]+)', text)
    if m:
        c = extract_codes(m.group(1))
        if c:
            f['jinsuan_codes2'] = c
    # 平特一肖：259期平特一肖〖羊羊羊羊〗
    m = re.search(rf'{t}期平特一肖〖([鼠牛虎兔龙蛇马羊猴鸡狗猪])', text)
    if m:
        f['jinsuan_zodiac1'] = f.get('jinsuan_zodiac1') or m.group(1)
    # 五期规律③码：'290期-295期三码【02 15 28】'（多组，展开填入 X~Y 每一期）
    wuqi = []
    for m in re.finditer(r'(\d+)期\s*-\s*(\d+)期\s*三码\s*【([\d\s.]+)】', text):
        codes = extract_codes(m.group(3))
        if codes:
            wuqi.append((int(m.group(1)), int(m.group(2)), codes))
    if wuqi:
        f['_wuqi_ranges'] = wuqi
    return f


def parse_jubao(text, t):
    f = {}
    # 七肖/⑦码（第一个=最新期）
    m = re.search(r'七肖[:：]([鼠牛虎兔龙蛇马羊猴鸡狗猪]+)', text)
    if m and not is_placeholder(m.group(1)):
        f['jubao_zodiac7'] = m.group(1)
    m = re.search(r'⑦码[:：]([0-9\s.]+)', text)
    if m:
        c = extract_codes(m.group(1))
        if c:
            f['jubao_codes7'] = c
    m = re.search(r'四肖[:：]([鼠牛虎兔龙蛇马羊猴鸡狗猪]+)', text)
    if m and not is_placeholder(m.group(1)):
        f['jubao_zodiac4'] = m.group(1)
    m = re.search(r'⑤码[:：]([0-9\s.]+)', text)
    if m:
        c = extract_codes(m.group(1))
        if c:
            f['jubao_codes5'] = c
    m = re.search(r'二肖[:：]([鼠牛虎兔龙蛇马羊猴鸡狗猪]+)', text)
    if m and not is_placeholder(m.group(1)):
        f['jubao_zodiac2'] = m.group(1)
    m = re.search(r'③码[:：]([0-9\s.]+)', text)
    if m:
        c = extract_codes(m.group(1))
        if c:
            f['jubao_codes3'] = c
    # 八肖：取自「0149开挂资料【九肖十码】」栏目⑨肖的前8肖（320期:⑨肖 牛鼠马猴蛇虎龙猪鸡 → 前8牛鼠马猴蛇虎龙猪）
    m = re.search(rf'{t}期[:：]⑨肖\s*([鼠牛虎兔龙蛇马羊猴鸡狗猪]+)', text)
    if m and not is_placeholder(m.group(1)):
        f['jubao_zodiac8'] = m.group(1)[:8]
    if 'jubao_zodiac8' not in f:
        # 旧「无错八肖」栏目⑧肖 fallback（已停更）
        m = re.search(rf'{t}期[:：]⑧肖\s*([鼠牛虎兔龙蛇马羊猴鸡狗猪]+)', text)
        if m and not is_placeholder(m.group(1)):
            f['jubao_zodiac8'] = m.group(1)
    # 六肖六码（澳彩）：260期澳彩⑥肖⑥码 开？00\n【狗21.蛇14.牛42.猪20.兔28.猴35】
    m = re.search(rf'{t}期澳彩⑥肖⑥码[^\n]*\n[^\n]*【(.*?)】', text)
    if m:
        pairs = re.findall(r'([鼠牛虎兔龙蛇马羊猴鸡狗猪])\s*[.。,，、\-\s]*(\d+)', m.group(1))
        zodiacs = ''.join(z for z, _ in pairs)
        codes = [int(n) for _, n in pairs if 1 <= int(n) <= 49]
        if zodiacs and len(codes) == 6:
            f['jubao_zodiac6'] = zodiacs
            f['jubao_zodiac6_codes'] = '.'.join(f'{n:02d}' for n in codes)
    # 双波：260期:双波中特 【红波+蓝波】
    m = re.search(rf'{t}期[:：]双波中特\s*【(红波|蓝波|绿波)\+(红波|蓝波|绿波)】', text)
    if m:
        f['jubao_wave1'] = WAVES.get(m.group(1), '')
        f['jubao_wave2'] = WAVES.get(m.group(2), '')
    # 六尾：260期:六尾中特 【0.2.4.5.6.7】
    m = re.search(rf'{t}期[:：]六尾中特\s*【([0-9.]+)】', text)
    if m:
        tails = re.findall(r'\d', m.group(1))
        if tails:
            f['jubao_tail6'] = '.'.join(tails)
    # 家野：260期家肖 【猪牛狗】野肖 【龙虎蛇】（家3+野3=6肖）
    m = re.search(rf'{t}期家肖\s*【([鼠牛虎兔龙蛇马羊猴鸡狗猪]+)】\s*野肖\s*【([鼠牛虎兔龙蛇马羊猴鸡狗猪]+)】', text)
    if m:
        f['jubao_jaye'] = m.group(1) + m.group(2)
    # 波段：260期-261期〖极限一波〗...\n（蓝波）二期必出
    m = re.search(rf'{t}期-\d+期〖极限一波〗[^\n]*\n[^\n]*（(红波|蓝波|绿波)）', text)
    if m:
        f['jubao_boduan'] = WAVES.get(m.group(1), '')
    # 单双：260期:单双中特【单单单】
    m = re.search(rf'{t}期[:：]单双中特【(单|双)', text)
    if m:
        f['jubao_danshuang'] = m.group(1)
    # 三期十二码：258期 259期 260期 8个号码\n8个号码（16码）
    m = re.search(rf'\d+期\s*\n\d+期\s*\n{t}期\s*([0-9\s.]+)\n([0-9\s.]+)', text)
    if m:
        c = extract_codes(m.group(1) + ' ' + m.group(2))
        if len(c.split('.')) == 16:
            f['jubao_sanqi12'] = c
    # 合数：260期:合数大小【合数大】
    m = re.search(rf'{t}期[:：]合数大小【(合数大|合数小)】', text)
    if m:
        f['jubao_heshu'] = '大' if m.group(1) == '合数大' else '小'
    # 三期四肖：258期 259期 260期 兔蛇鸡鼠
    m = re.search(rf'\d+期\s*\n\d+期\s*\n{t}期\s*([鼠牛虎兔龙蛇马羊猴鸡狗猪]+)', text)
    if m and not is_placeholder(m.group(1)):
        f['jubao_sixiao3q'] = m.group(1)
    # 12码：260期 澳彩12码中特 开？00\n(05 17 29 41 08 20 32 44 12 24 36 48)
    m = re.search(rf'{t}期\s+澳彩12码中特[^\n]*\n[^\n]*\(([0-9\s.]+)\)', text)
    if m:
        c = extract_codes(m.group(1))
        if len(c.split('.')) == 12:
            f['jubao_codes12'] = c
    # 三头：260期:三头中特 <2头.3头.4头>
    m = re.search(rf'{t}期[:：]三头中特\s*<([0-9]头\.[0-9]头\.[0-9]头)>', text)
    if m:
        heads = re.findall(r'\d', m.group(1))
        if heads:
            f['jubao_santou'] = '.'.join(heads)
    # 16码：260期:精选16码---开:？00准\n荣耀⑧码:02...青铜⑧码:22...
    m = re.search(rf'{t}期[:：]精选16码[^\n]*\n荣耀⑧码[:：]([0-9.]+)\n青铜⑧码[:：]([0-9.]+)', text)
    if m:
        c = extract_codes(m.group(1) + ' ' + m.group(2))
        if len(c.split('.')) == 16:
            f['jubao_codes16'] = c
    return f


def parse_milao(text, t):
    """米老鼠站 parser：网红七肖/爆特单双/七尾/平特/波色/暴富12码/七肖/大小肖/24码/一码~九肖等。"""
    f = {}
    Z = ZODIACS
    # 网红七肖
    m = re.search(rf'{t}期:网红七肖【(.*?)】', text)
    if m and not is_placeholder(m.group(1)):
        f['milao_wanghong7'] = extract_zodiacs(m.group(1))
    # 爆特单双
    m = re.search(rf'{t}期:爆特单双【(单数|双数)】', text)
    if m:
        f['milao_oddeven'] = '单' if m.group(1) == '单数' else '双'
    # 七尾
    m = re.search(rf'{t}期:七尾【([\d\-]+)】', text)
    if m:
        tails = re.findall(r'\d', m.group(1))
        f['milao_wei7'] = '.'.join(tails) if tails else ''
    # 深圳平特
    m = re.search(rf'{t}期:深圳平特【(.*?)】', text)
    if m and not is_placeholder(m.group(1)):
        f['milao_pingte'] = extract_zodiacs(m.group(1))
    # 必中波色
    m = re.search(rf'{t}期:必中波色【(红波|蓝波|绿波)\s*(红波|蓝波|绿波)】', text)
    if m:
        f['milao_wave1'] = WAVES.get(m.group(1), '')
        f['milao_wave2'] = WAVES.get(m.group(2), '')
    # 暴富12码（管3期，覆盖 t）
    for m in re.finditer(r'(\d+)-(\d+)期〖暴富12码〗[^\n]*\n\s*([\d.]+)', text):
        x, y = int(m.group(1)), int(m.group(2))
        if x <= t <= y:
            codes = extract_codes(m.group(3))
            if len(codes.split('.')) == 12:
                f['milao_codes12'] = codes
                break
    # 七肖栏目（带【】，非网红）
    m = re.search(rf'{t}期:七肖【(.*?)】', text)
    if m and not is_placeholder(m.group(1)):
        f['milao_zodiac7'] = extract_zodiacs(m.group(1))
    # 大小肖
    m = re.search(rf'{t}期:\s*大肖\(([^)]*)\)小肖\(([^)]*)\)', text)
    if m:
        f['milao_daxiao'] = extract_zodiacs(m.group(1)) + extract_zodiacs(m.group(2))
    # 内部24码（两行【】）
    m = re.search(rf'{t}期:【内部透露24码】.*?【(.*?)】\s*【(.*?)】', text, re.DOTALL)
    if m:
        codes = extract_codes(m.group(1) + ' ' + m.group(2))
        f['milao_codes24'] = codes
    # 两期平特（管2期）
    for m in re.finditer(r'(\d+)-(\d+)期:两期平特〖(.*?)〗', text):
        x, y = int(m.group(1)), int(m.group(2))
        if x <= t <= y:
            f['milao_pingte2'] = extract_zodiacs(m.group(3))
            break
    # 四肖爆特
    m = re.search(rf'{t}期:四肖爆特【(.*?)】', text)
    if m and not is_placeholder(m.group(1)):
        f['milao_sibao4'] = extract_zodiacs(m.group(1))
    # 一码/四码/八码
    m = re.search(rf'{t}期:一码\s+(\d+)', text)
    if m:
        f['milao_codes1'] = f"{int(m.group(1)):02d}"
    m = re.search(rf'{t}期:四码\s+([\d.]+)', text)
    if m:
        f['milao_codes4'] = extract_codes(m.group(1))
    m = re.search(rf'{t}期:八码\s+([\d.]+)', text)
    if m:
        f['milao_codes8'] = extract_codes(m.group(1))
    # 一肖~九肖（米老鼠系列，tab分隔）
    for field, name in [('milao_zodiac1', '一肖'), ('milao_zodiac2', '二肖'), ('milao_zodiac3', '三肖'),
                        ('milao_zodiac4', '四肖'), ('milao_zodiac6', '六肖'), ('milao_zodiac9', '九肖')]:
        m = re.search(rf'{t}期:{name}\s+([{Z}]+)', text)
        if m and not is_placeholder(m.group(1)):
            f[field] = m.group(1)
    # 大小中特
    m = re.search(rf'{t}期:大小中特【(大数|小数)】', text)
    if m:
        f['milao_size'] = '大' if m.group(1) == '大数' else '小'
    # 绝杀三肖
    m = re.search(rf'{t}期:绝杀三肖〖(.*?)〗', text)
    if m and not is_placeholder(m.group(1)):
        f['milao_juesha3'] = extract_zodiacs(m.group(1))
    return f


def parse_nezha(text, t):
    """哪吒站 parser：①肖①码中特系列（七肖~一肖 + ①③⑤⑩码）/ 八肖 / 五尾 / 三头 / 绝杀三肖 / 前后主六码 / 七肖中特 / 内幕平特 / 5期13码。"""
    f = {}
    Z = ZODIACS
    # 八肖：60100【三太子】八肖挑战全网！\n261期:【蛇狗龙马鸡猴鼠牛】
    m = re.search(rf'{t}期[:：]【([{Z}]{{8}})】', text)
    if m and not is_placeholder(m.group(1)):
        f['nezha_zodiac8'] = m.group(1)
    # 五尾：哪吒【五尾中特】60100.com\n261期:五尾【2.9.7.3.4尾】
    m = re.search(rf'{t}期[:：]五尾【([0-9.]+尾)】', text)
    if m:
        tails = re.findall(r'\d', m.group(1))
        if len(tails) == 5:
            f['nezha_tail5'] = '.'.join(tails) + '尾'
    # ── ①肖①码中特系列（tab 分隔：七肖~一肖 + ①③⑤⑩码）──
    for field, name, expect in [
        ('nezha_zodiac7', '七肖', 7), ('nezha_zodiac6', '六肖', 6),
        ('nezha_zodiac4', '四肖', 4), ('nezha_zodiac3', '三肖', 3),
        ('nezha_zodiac2', '二肖', 2), ('nezha_zodiac1', '一肖', 1),
    ]:
        m = re.search(rf'{t}期{name}[\t ]+([{Z}]+)', text)
        if m and not is_placeholder(m.group(1)):
            f[field] = m.group(1)
    m = re.search(rf'{t}期①码[\t ]+(\d+)', text)
    if m:
        f['nezha_codes1'] = f"{int(m.group(1)):02d}"
    for field, mark in [('nezha_codes3', '③码'), ('nezha_codes5', '⑤码')]:
        m = re.search(rf'{t}期{mark}[\t ]+([\d.]+)', text)
        if m:
            c = extract_codes(m.group(1))
            if c:
                f[field] = c
    # ⑩码跨两行：261期⑩码\t48.12.27.15.20\n44.11.35.25.49\t开:？00
    m = re.search(rf'{t}期⑩码[\t ]+([\d.]+)\s*\n([\d.]+)', text)
    if m:
        c = extract_codes(m.group(1) + ' ' + m.group(2))
        if len(c.split('.')) == 10:
            f['nezha_codes10'] = c
    # 三头中特：261期:三头中特【1.4.2头】
    m = re.search(rf'{t}期[:：]三头中特【([\d.]+)头】', text)
    if m:
        heads = re.findall(r'\d', m.group(1))
        if heads:
            f['nezha_santou'] = '.'.join(heads)
    # 绝杀三肖：261期:绝杀三肖【牛马猴】
    m = re.search(rf'{t}期[:：]绝杀三肖【([{Z}]+)】', text)
    if m and not is_placeholder(m.group(1)):
        f['nezha_juesha3'] = m.group(1)
    # 前后主六码：261期:【前后中特】…主三肖【马狗羊】…精选六码【13.49.09.33.48.24】
    m = re.search(rf'{t}期[:：]【前后中特】.*?主三肖【([{Z}]+)】', text, re.DOTALL)
    if m and not is_placeholder(m.group(1)):
        f['nezha_qianhou3'] = m.group(1)
    m = re.search(rf'{t}期[:：]【前后中特】.*?精选六码【([\d.]+)】', text, re.DOTALL)
    if m:
        c = extract_codes(m.group(1))
        if c:
            f['nezha_qianhou6'] = c
    # 七肖中特（独立栏目）：261期:七肖【龙鸡猪狗牛虎鼠】
    m = re.search(rf'{t}期[:：]七肖【([{Z}]+)】', text)
    if m and not is_placeholder(m.group(1)):
        f['nezha_qizhong7'] = m.group(1)
    # 内幕平特：261期内幕平特【狗】下900万
    m = re.search(rf'{t}期内幕平特【([{Z}])】', text)
    if m:
        f['nezha_neimu1'] = m.group(1)
    # 5期13码：本轮257期至261期:开: 1期\n01.03.05.07.12.13\n15.28.32.33.34.41.43
    for m in re.finditer(r'本轮(\d+)期至(\d+)期[^\n]*\n([\d.]+)\n([\d.]+)', text):
        x, y = int(m.group(1)), int(m.group(2))
        if x <= t <= y:
            c = extract_codes(m.group(3) + ' ' + m.group(4))
            if len(c.split('.')) == 13:
                f['nezha_codes13'] = c
                break
    return f


def parse_fengyun(text, t):
    """风云站（澳门风云 49315.com，hash 路由 JS 渲染）：22 字段。
    一肖一码系列（①⑤⑩码 + 一~九肖）+ 神算③肖/平特一肖/精选波色/金牌⑥肖/
    三期必开/投资六码/④尾⑧码/大小中特/单双主③肖。"""
    f = {}
    Z = ZODIACS
    # ── 一肖一码系列 ──
    m = re.search(rf'{t}期;①码\s+([\d.]+)', text)
    if m:
        c = extract_codes(m.group(1))
        if c:
            f['fengyun_codes1'] = c
    m = re.search(rf'{t}期;⑤码\s+([\d.]+)', text)
    if m:
        c = extract_codes(m.group(1))
        if c:
            f['fengyun_codes5'] = c
    m = re.search(rf'{t}期;⑩码\s+([\d.]+)', text)
    if m:
        c = extract_codes(m.group(1))
        if c:
            f['fengyun_codes10'] = c
    for cn, field in [('一', 'fengyun_zodiac1'), ('二', 'fengyun_zodiac2'), ('三', 'fengyun_zodiac3'),
                      ('四', 'fengyun_zodiac4'), ('五', 'fengyun_zodiac5'), ('六', 'fengyun_zodiac6'),
                      ('七', 'fengyun_zodiac7'), ('九', 'fengyun_zodiac9')]:
        m = re.search(rf'{t}期;{cn}肖\s+([{Z}]+)', text)
        if m:
            f[field] = m.group(1)
    # ── 神算③肖 ──
    m = re.search(rf'{t}期-神算③肖【([{Z}]+)】', text)
    if m:
        f['fengyun_shengsuan3'] = m.group(1)
    # ── 平特一肖 ──
    m = re.search(rf'{t}期;平特①肖【([{Z}]+)】', text)
    if m:
        f['fengyun_pingte1'] = m.group(1)[0]
    # ── 精选波色 ──
    m = re.search(rf'{t}期;双波必中【(红波|蓝波|绿波)\+(红波|蓝波|绿波)】', text)
    if m:
        f['fengyun_wave1'] = WAVES.get(m.group(1), '')
        f['fengyun_wave2'] = WAVES.get(m.group(2), '')
    # ── 金牌⑥肖 ──
    m = re.search(rf'{t}期-六肖【([{Z}]+)】', text)
    if m:
        f['fengyun_jinpai6'] = m.group(1)
    # ── 三期必开 ──
    m = re.search(rf'{t-2}期-{t}期〖([{Z}]+)〗', text)
    if m:
        f['fengyun_sanqi3'] = m.group(1)
    # ── 投资六码 ──
    m = re.search(rf'{t-4}期-{t}期〖六码〗.*?〖([\d.]+)〗', text, re.DOTALL)
    if m:
        c = extract_codes(m.group(1))
        if c:
            f['fengyun_touzi6'] = c
    # ── ④尾⑧码 ──
    m = re.search(rf'{t}期：④尾⑧码[^\n]*\n(\d)尾\(主([\d.]+)\)(\d)尾\(主([\d.]+)\)\n(\d)尾\(主([\d.]+)\)(\d)尾\(主([\d.]+)\)', text)
    if m:
        f['fengyun_wei4'] = '.'.join([m.group(1), m.group(3), m.group(5), m.group(7)])
        allc = []
        for g in [m.group(2), m.group(4), m.group(6), m.group(8)]:
            allc += extract_codes(g).split('.')
        f['fengyun_wei4_codes'] = '.'.join(allc)
    # ── 大小中特 ──
    m = re.search(rf'{t}期-大小中特【(大数|小数)】', text)
    if m:
        f['fengyun_size'] = '大' if m.group(1) == '大数' else '小'
    # ── 单双主③肖 ──
    m = re.search(rf'{t}期-〖(单数|双数)〗主〖([{Z}]+)〗', text)
    if m:
        f['fengyun_danshuang'] = '单' if m.group(1) == '单数' else '双'
        f['fengyun_danshuang3'] = m.group(2)
    return f


def parse_daying(text, t):
    """大赢站『头条内幕』栏目（#toubu18）：七肖/7码/四肖/5码/二肖/3码/内部赠送。"""
    f = {}
    Z = ZODIACS
    # 目标期块：从 "{t}期:关注" 到 "{t}期:内部赠送"
    blk_m = re.search(rf'{t}期:关注[^\n]*\n(.*?){t}期:内部赠送', text, re.DOTALL)
    blk = blk_m.group(1) if blk_m else text
    # 七肖 + 7码：七肖:狗虎鸡龙兔蛇猴\t7码:45 05 34 21 29 33 46
    m = re.search(rf'七肖[:：]([{Z}]+)[\t ]+7码[:：]([\d\s.]+)', blk)
    if m:
        f['daying_zodiac7'] = m.group(1)
        c = extract_codes(m.group(2))
        if len(c.split('.')) == 7:
            f['daying_codes7'] = c
    # 四肖 + 5码：四肖:狗虎鸡龙\t5码:45 05 34 21 29
    m = re.search(rf'四肖[:：]([{Z}]+)[\t ]+5码[:：]([\d\s.]+)', blk)
    if m:
        f['daying_zodiac4'] = m.group(1)
        c = extract_codes(m.group(2))
        if len(c.split('.')) == 5:
            f['daying_codes5'] = c
    # 二肖 + 3码：二肖:狗虎\t3码:45 05 34
    m = re.search(rf'二肖[:：]([{Z}]+)[\t ]+3码[:：]([\d\s.]+)', blk)
    if m:
        f['daying_zodiac2'] = m.group(1)
        c = extract_codes(m.group(2))
        if len(c.split('.')) == 3:
            f['daying_codes3'] = c
    # 内部赠送：263期:内部赠送<狗-45>（1肖1码）
    m = re.search(rf'{t}期:内部赠送<([{Z}])-(\d+)>', text)
    if m:
        f['daying_neimu'] = f"{m.group(1)}{int(m.group(2)):02d}"
    # 大赢家单双：263期:专家单双王【单数+鸡兔】开:？00准
    m = re.search(rf'{t}期:专家单双王【(单数|双数)\+([{Z}]+)】', text)
    if m:
        f['daying_danshuang'] = '单' if m.group(1) == '单数' else '双'
        f['daying_danshuang_zodiac2'] = m.group(2)
    # 金牌家野：263期:大赢家•家野【野兽+狗鸡】开？00准
    m = re.search(rf'{t}期:大赢家[•·・.]家野【(家禽|野兽)\+([{Z}]+)】', text)
    if m:
        f['daying_jiaye'] = '家畜' if m.group(1) == '家禽' else '野兽'
        f['daying_jiaye_zodiac2'] = m.group(2)
    return f


def cangbao_target_period(text):
    """藏宝站目标期：核心栏目（单双中特/藏宝一肖/主力推荐/重点防护/家野中特/规律四尾）的期号最大值。
    不用全局 X期:（会误采到 280期 等占位杂栏目）。"""
    nums = [int(n) for n in re.findall(r'(\d+)期[:：](?:单双中特|藏宝一肖|主力推荐|重点防护|家野中特|规律四尾)', text)]
    return max(nums) if nums else 0


def parse_sijiu(text, t):
    """四九站（0149 导航系统，与中特站同款）：牛逼双波 / 六肖六码 / 四肖四码 / 二肖二码 /
    平特一肖 / 单双中特 / 家野出特 / 大数小数 / 三头爆特 / 最准八肖 / 五尾10码 /
    每周必开 / 本周八码 / 五期必出特码 / 独家20码。"""
    f = {}
    Z = ZODIACS
    # 牛逼双波
    m = re.search(rf'{t}期牛逼双波【(红波|蓝波|绿波)(红波|蓝波|绿波)】', text)
    if m:
        f['sijiu_wave1'] = WAVES.get(m.group(1), '')
        f['sijiu_wave2'] = WAVES.get(m.group(2), '')
    # 六肖六码
    m = re.search(rf'{t}期6肖[:：]([{Z}]+)\s*⑥码([\d.]+)', text)
    if m and not is_placeholder(m.group(1)):
        f['sijiu_zodiac6'] = m.group(1)
        c = extract_codes(m.group(2))
        if c:
            f['sijiu_codes6'] = c
    # 四肖四码
    m = re.search(rf'{t}期4肖[:：]([{Z}]+)\s*④码([\d.]+)', text)
    if m and not is_placeholder(m.group(1)):
        f['sijiu_zodiac4'] = m.group(1)
        c = extract_codes(m.group(2))
        if c:
            f['sijiu_codes4'] = c
    # 二肖二码
    m = re.search(rf'{t}期2肖[:：]([{Z}]+)\s*②码([\d.]+)', text)
    if m and not is_placeholder(m.group(1)):
        f['sijiu_zodiac2'] = m.group(1)
        c = extract_codes(m.group(2))
        if c:
            f['sijiu_codes2'] = c
    # 平特一肖：279期【狗狗】
    m = re.search(rf'{t}期\s*【([{Z}])\1】', text)
    if m:
        f['sijiu_pingte1'] = m.group(1)
    # 单双中特：279期单双中特【双数+龙狗】
    m = re.search(rf'{t}期单双中特【(单数|双数)', text)
    if m:
        f['sijiu_danshuang'] = '单' if m.group(1) == '单数' else '双'
    # 家野出特：279期家野出特【野兽+马牛】
    m = re.search(rf'{t}期家野出特【(野兽|家禽)', text)
    if m:
        f['sijiu_jiaye'] = '家畜' if m.group(1) == '家禽' else '野兽'
    # 大数小数：第279期 大数大数大数
    m = re.search(rf'第{t}期\s*(大数|小数)', text)
    if m:
        f['sijiu_size'] = '大' if m.group(1) == '大数' else '小'
    # 三头爆特：279期三头爆特【2头3头4头】
    m = re.search(rf'{t}期三头爆特【(\d)头(\d)头(\d)头】', text)
    if m:
        f['sijiu_tou3'] = '.'.join([m.group(1), m.group(2), m.group(3)])
    # 最准八肖：279期【龙兔虎猪狗鸡猴羊】特开
    m = re.search(rf'{t}期【([{Z}]{{8}})】特开', text)
    if m:
        f['sijiu_zodiac8'] = m.group(1)
    # 五尾10码：279期【1尾2尾6尾7尾8尾】开
    m = re.search(rf'{t}期【((?:\d尾)+)】开', text)
    if m:
        f['sijiu_tail5'] = '.'.join(re.findall(r'\d', m.group(1)))
    # 每周必开：278期-284期:必开【牛羊】
    for m in re.finditer(rf'(\d+)期-(\d+)期[:：]必开【([{Z}]+)】', text):
        x, y = int(m.group(1)), int(m.group(2))
        if x <= t <= y:
            f['sijiu_zodiac2_weekly'] = m.group(3)
            break
    # 本周八码：278期-284期〖必开八码〗...【...】
    for m in re.finditer(r'(\d+)期-(\d+)期〖必开八码〗[^\n]*\n【([\d.]+)】', text):
        x, y = int(m.group(1)), int(m.group(2))
        if x <= t <= y:
            c = extract_codes(m.group(3))
            if c:
                f['sijiu_codes8'] = c
                break
    # 五期必出特码：278-282期 05.06.12...
    _p = text.find('五期必出特码')
    if _p >= 0:
        for m in re.finditer(r'(\d+)-(\d+)期\s*([\d.]+)', text[_p:_p + 3000]):
            x, y = int(m.group(1)), int(m.group(2))
            if x <= t <= y:
                c = extract_codes(m.group(3))
                if c:
                    f['sijiu_codes13'] = c
                    break
    # 独家20码：279期 03.04...\n27.28...
    m = re.search(r'独家20码】\n(\d+)期\s*([\d.]+)\n([\d.]+)', text)
    if m and int(m.group(1)) == t:
        c = extract_codes(m.group(2) + '.' + m.group(3))
        if c:
            f['sijiu_codes20'] = c
    return f


def parse_cangbao(text, t):
    """藏宝站（49088.com）：单双中特 / 藏宝一肖 / 主力推荐 / 重点防护 /
    一肖主①码（七五三肖+码）/ 金牌单双王 / 规律四尾 / 期期跟必赢13码 / 家禽野兽 / ③肖五期必出。"""
    f = {}
    Z = ZODIACS
    # 单双中特：279期:单双中特【单数+猪书】
    m = re.search(rf'{t}期[:：]单双中特【(单数|双数)\+([^】]+)】', text)
    if m:
        f['cangbao_danshuang'] = '单' if m.group(1) == '单数' else '双'
        z = extract_zodiacs(m.group(2))
        if z:
            f['cangbao_danshuang_zodiac2'] = z
    # 藏宝一肖：279期:藏宝一肖【龙27】
    m = re.search(rf'{t}期[:：]藏宝一肖【([{Z}])\d+】', text)
    if m:
        f['cangbao_yixiao1'] = m.group(1)
    # 主力推荐：279期:主力推荐【猪44】
    m = re.search(rf'{t}期[:：]主力推荐【[{Z}](\d+)】', text)
    if m:
        f['cangbao_zhuli1'] = f"{int(m.group(1)):02d}"
    # 重点防护：279期:重点防护【鼠07】
    m = re.search(rf'{t}期[:：]重点防护【[{Z}](\d+)】', text)
    if m:
        f['cangbao_zhongdian1'] = f"{int(m.group(1)):02d}"
    # 一肖主①码：七肖/五肖/三肖（绑定目标期 t，最新期未发则留空，不拿上一期凑数）
    _seg = ''
    _mk = list(re.finditer(rf'(\d+)期[:：]精选一肖一码', text))
    for _i, _m in enumerate(_mk):
        if int(_m.group(1)) == t:
            _start = _m.start()
            _end = _mk[_i + 1].start() if _i + 1 < len(_mk) else len(text)
            _seg = text[_start:_end]
            break
    if _seg:
        m = re.search(rf'七肖[:：]\s*([{Z}]+)\s*⑦码[:：]\s*([\d.\s]+)', _seg)
        if m:
            c = extract_codes(m.group(2))
            if c and not is_placeholder(m.group(1)):
                f['cangbao_yixiao_zodiac7'] = m.group(1)
                f['cangbao_yixiao_codes7'] = c
        m = re.search(rf'五肖[:：]\s*([{Z}]+)\s*⑤码[:：]\s*([\d.\s]+)', _seg)
        if m:
            c = extract_codes(m.group(2))
            if c and not is_placeholder(m.group(1)):
                f['cangbao_yixiao_zodiac5'] = m.group(1)
                f['cangbao_yixiao_codes5'] = c
        m = re.search(rf'三肖[:：]\s*([{Z}]+)\s*③码[:：]\s*([\d.\s]+)', _seg)
        if m:
            c = extract_codes(m.group(2))
            if c and not is_placeholder(m.group(1)):
                f['cangbao_yixiao_zodiac3'] = m.group(1)
                f['cangbao_yixiao_codes3'] = c
    # 金牌单双王：279期特肖:【金牌单双王】开:？00准 \n 单双王.主4肖【单数鼠龙马狗】
    m = re.search(rf'{t}期特肖[:：]【金牌单双王】[^\n]*\n单双王\.主4肖【(单数|双数)([{Z}]+)】', text)
    if m:
        f['cangbao_jinpai_danshuang'] = '单' if m.group(1) == '单数' else '双'
        f['cangbao_jinpai_zodiac4'] = m.group(2)
    # 规律四尾：279期：规律四尾:【3-5-4-0尾】
    m = re.search(rf'{t}期[:：]规律四尾[:：]【([\d\-]+)尾】', text)
    if m:
        f['cangbao_guiwei4'] = '.'.join(re.findall(r'\d', m.group(1)))
    # 期期跟必赢：276期➠280期48.24.03...
    for m in re.finditer(r'(\d+)期➠(\d+)期([\d.]+)', text):
        x, y = int(m.group(1)), int(m.group(2))
        if x <= t <= y:
            c = extract_codes(m.group(3))
            if c:
                f['cangbao_codes13'] = c
                break
    # 家禽野兽：279期:家野中特【家禽+蛇兔】
    m = re.search(rf'{t}期[:：]家野中特【(家禽|野兽)\+([{Z}]+)】', text)
    if m:
        f['cangbao_jiaye'] = '家畜' if m.group(1) == '家禽' else '野兽'
    # ③肖五期必出：277期➠➠➠281期【鸡虎牛】
    for m in re.finditer(rf'(\d+)期➠➠➠(\d+)期【([{Z}]+)】', text):
        x, y = int(m.group(1)), int(m.group(2))
        if x <= t <= y:
            f['cangbao_sanxiao3q'] = m.group(3)
            break
    return f


def dev_target_period(text):
    """澳刘/金多/计划/澳六/联盟 等 .dev 模板站目标期：'X期' 最大值（占位期如 283/284 会被 period_ceiling 约束回真实期）。"""
    nums = [int(n) for n in re.findall(r'(\d+)期', text)]
    return max(nums) if nums else 0


# ============================================================
# 多组汇总3 站点解析器（7 家：澳刘/金多/计划/澳六/联盟/大三/49导航）
# ============================================================
def parse_aoliu(text, t):
    """澳刘站（刘伯温 35909.com，.dev 模板）：七/五/三/二/九肖 + 平特一肖 + 单双 + 双波 + 三期必开。

    2026-11-12 316期改版：字段从「七肖+⑦码」汉字格式改为「⑦肖/⑤肖/③肖/⑨肖+⑥码」圈数字格式，
    肖码不再一一对应（码合并为一个⑥码中特）。新格式优先，旧格式 fallback（回采历史期用）。"""
    f = {}
    Z = ZODIACS

    def _last(pattern):
        ms = re.findall(pattern, text)
        return ms[-1] if ms else None

    # ── 肖字段：新格式圈数字「⑦肖/⑤肖/③肖/⑨肖」优先，旧格式汉字「七肖/五肖/三肖」fallback ──
    m = _last(rf'{t}期[:：]\s*⑦肖\s*([{Z}]+)') or _last(rf'七肖[:：]\s*([{Z}]+)')
    if m:
        f['aoliu_zodiac7'] = m
    m = _last(rf'{t}期[:：]\s*⑤肖\s*([{Z}]+)') or _last(rf'五肖[:：]\s*([{Z}]+)')
    if m:
        f['aoliu_zodiac5'] = m
    m = _last(rf'{t}期[:：]\s*③肖\s*([{Z}]+)') or _last(rf'三肖[:：]\s*([{Z}]+)')
    if m:
        f['aoliu_zodiac3'] = m
    m = _last(rf'{t}期[:：]\s*⑨肖\s*([{Z}]+)') or _last(rf'{t}期;【([{Z}]{{9}})】开')
    if m:
        f['aoliu_zodiac9'] = m
    # ── 七码：新格式「⑥码」(六码中特，6码) 优先，旧格式「⑦码」fallback ──
    m = _last(rf'{t}期[:：]\s*⑥码\s*([0-9. ]+)') or _last(rf'七肖[:：]\s*[{Z}]+[\s\S]*?⑦码[:：]\s*([0-9. ]+)')
    if m:
        c = extract_codes(m)
        if c:
            f['aoliu_codes7'] = c
    # ── 五码/三码：仅旧格式有（新格式已无分档码）──
    m = _last(rf'五肖[:：]\s*[{Z}]+[\s\S]*?⑤码[:：]\s*([0-9. ]+)')
    if m:
        c = extract_codes(m)
        if c:
            f['aoliu_codes5'] = c
    m = _last(rf'三肖[:：]\s*[{Z}]+[\s\S]*?③码[:：]\s*([0-9. ]+)')
    if m:
        c = extract_codes(m)
        if c:
            f['aoliu_codes3'] = c
    # ── 二肖/二码：新格式「六肖六码」区块（{t}期:记住… 二肖:X 2码:Y）优先，旧格式「二肖:X ~~ ②码:Y」fallback ──
    m2 = re.search(rf'{t}期:记住[\s\S]*?二肖[:：]([{Z}]+)\s*2码[:：]([0-9. ]+)', text)
    if m2:
        f['aoliu_zodiac2'] = m2.group(1)
        c = extract_codes(m2.group(2))
        if c:
            f['aoliu_codes2'] = c
    else:
        mm = _last(rf'二肖[:：]\s*([{Z}]+)\s*~~.*?②码[:：]\s*([0-9. ]+)')
        if mm:
            f['aoliu_zodiac2'] = mm[0]
            c = extract_codes(mm[1])
            if c:
                f['aoliu_codes2'] = c
    # ── 平特一肖：新格式「一肖一码【猴】主【11】」优先，旧格式「平特一肖【鼠鼠鼠】」fallback ──
    m = _last(rf'{t}期[:：]一肖一码\s*【([{Z}])】主【\d+】')
    if not m:
        m = _last(rf'{t}期;平特一肖【([{Z}])\1\1】')
    if m:
        f['aoliu_pingte1'] = m
    # ── 单双：新格式「买【单数】」优先，旧格式「【单数】主【XXX】」fallback ──
    m = _last(rf'{t}期[:：]买【(单数|双数)】')
    if not m:
        m = _last(rf'{t}期;【(单数|双数)】主【[{Z}]+】')
    if m:
        f['aoliu_danshuang'] = '单' if m == '单数' else '双'
    # ── 双波：新格式「赢钱一波【蓝波防:绿波】」优先，旧格式「⒉波【红波+绿波】」fallback ──
    mm = _last(rf'{t}期[:：]赢钱一波【(红波|蓝波|绿波)防[:：](红波|蓝波|绿波)】')
    if not mm:
        mm = _last(rf'{t}期;⒉波【(红波|蓝波|绿波)\+(红波|蓝波|绿波)】')
    if mm:
        f['aoliu_wave1'] = WAVES.get(mm[0], '')
        f['aoliu_wave2'] = WAVES.get(mm[1], '')
    # ── 三期必开：期号每 3 期一组，四肖跟在组尾期号后（仅旧格式；新格式改为「三期12码」已弃用）──
    for m in re.finditer(rf'(\d+)期\s*(\d+)期\s*(\d+)期\s*([{Z}]+)', text):
        a, b, c = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if b == a + 1 and c == a + 2 and a <= t <= c:
            f['aoliu_sanqi4'] = m.group(4)
            break
    # ── 轰动三省：'X-Y期:【3码】' → 多期范围 + 3码（找包含目标期 t 的范围，旧代码 re.search 只取第一个范围导致 316期 拿到 301-305 的错码）──
    for m in re.finditer(r'(\d+)\s*[-–]\s*(\d+)\s*期[:：]\s*【([\d\s.]+)】', text):
        a, b = int(m.group(1)), int(m.group(2))
        codes = extract_codes(m.group(3))
        if codes and a <= t <= b:
            f['_hongsan_range'] = (a, b, codes)
            break
    return f


def parse_jinduo(text, t):
    """金多站（金多宝 49110.com，.dev 模板）：七/五/三肖码 + 一肖一码 + 平特一肖 + 单双 + 大小 + 双波 + 六肖中特 + 九肖 + 三期必开 + 家野。"""
    f = {}
    Z = ZODIACS
    # 一肖一码：{t}期;七肖;虎蛇狗牛猴鼠马\t⑦码;29.26.33...
    m = re.search(rf'{t}期;七肖[;:：]([{Z}]+)\s*⑦码[;:：]([\d.]+)', text)
    if m:
        f['jinduo_zodiac7'] = m.group(1)
        c = extract_codes(m.group(2))
        if c:
            f['jinduo_codes7'] = c
    m = re.search(rf'{t}期;五肖[;:：]([{Z}]+)\s*⑤码[;:：]([\d.]+)', text)
    if m:
        f['jinduo_zodiac5'] = m.group(1)
        c = extract_codes(m.group(2))
        if c:
            f['jinduo_codes5'] = c
    m = re.search(rf'{t}期;三肖[;:：]([{Z}]+)\s*③码[;:：]([\d.]+)', text)
    if m:
        f['jinduo_zodiac3'] = m.group(1)
        c = extract_codes(m.group(2))
        if c:
            f['jinduo_codes3'] = c
    # 一肖一码【虎29】
    m = re.search(rf'{t}期;一肖一码【([{Z}])(\d+)】', text)
    if m:
        f['jinduo_yixiao1'] = m.group(1)
        f['jinduo_yima1'] = f"{int(m.group(2)):02d}"
    # 平特一肖：{t}期【猴猴猴】开:?00
    m = re.search(rf'{t}期\s*【([{Z}])\1\1】\s*开', text)
    if m:
        f['jinduo_pingte1'] = m.group(1)
    # 单双：{t}期【双数双数】开:?00
    m = re.search(rf'{t}期\s*【(单数|双数)(单数|双数)】\s*开', text)
    if m:
        f['jinduo_danshuang'] = '单' if m.group(1) == '单数' else '双'
    # 大小：{t}期【大数大数】开:?00
    m = re.search(rf'{t}期\s*【(大数|小数)(大数|小数)】\s*开', text)
    if m:
        f['jinduo_size'] = '大' if m.group(1) == '大数' else '小'
    # 双波：{t}期【红波+绿波】开:?00
    m = re.search(rf'{t}期\s*【(红波|蓝波|绿波)\+(红波|蓝波|绿波)】\s*开', text)
    if m:
        f['jinduo_wave1'] = WAVES.get(m.group(1), '')
        f['jinduo_wave2'] = WAVES.get(m.group(2), '')
    # 六肖中特：{t}-{t+1}期 虎蛇狗牛猴鼠
    m = re.search(rf'{t}-{t+1}期\s*([{Z}]+)\s*开', text)
    if m:
        f['jinduo_zodiac6'] = m.group(1)
    # 九肖：{t}期;【虎蛇狗牛猴鼠马猪龙】开:？00
    m = re.search(rf'{t}期;【([{Z}]{{9}})】开', text)
    if m:
        f['jinduo_zodiac9'] = m.group(1)
    # 三期内必开：{t-2}期 {t-1}期 {t}期 猪蛇牛猴
    for m in re.finditer(rf'{t-2}期\s*{t-1}期\s*{t}期\s*([{Z}]+)', text):
        f['jinduo_sanqi4'] = m.group(1)
        break
    # 家野主2肖：{t}期;【野兽】主【猴龙】
    m = re.search(rf'{t}期;【(野兽|家禽)】主【([{Z}]+)】', text)
    if m:
        f['jinduo_jiaye'] = '家畜' if m.group(1) == '家禽' else '野兽'
        f['jinduo_jiaye2'] = m.group(2)
    return f


def parse_jihua(text, t):
    """计划站（计划网 24849.com，.dev 模板）：12码中特 + 极限12码 + 复试连肖。"""
    f = {}
    Z = ZODIACS
    # 12码中特：{t}期;发财十二码 → 鸡〖22.34〗鼠〖19.31〗...（只取到下一期之间，避免混入后续栏目号码）
    m = re.search(rf'{t}期;发财十二码([\s\S]*?)(?={t+1}期|极限12码|\n\n\n)', text)
    if m:
        c = extract_codes(m.group(1))
        if c:
            f['jihua_codes12'] = c
    # 极限12码：{t}期{t+1}期〖极限12码〗... 数字串
    m = re.search(rf'{t}期{t+1}期〖极限12码〗[^\n]*\n?([\d.]+)', text)
    if m:
        c = extract_codes(m.group(1))
        if c:
            f['jihua_codes12_limit'] = c
    # 复试连肖：{t}期;平特『X』赠【YYY】
    m = re.search(rf'{t}期;平特『([{Z}])』赠【([{Z}]+)】', text)
    if m:
        f['jihua_pingte'] = m.group(1)
        f['jihua_fushi3'] = m.group(2)
    # 九肖特王：{t}期;【鸡猴马兔牛虎蛇龙鼠】开:？00
    m = re.search(rf'{t}期;【([{Z}]{{9}})】开', text)
    if m:
        f['jihua_zodiac9'] = m.group(1)
    return f


def parse_aoliu6(text, t):
    """澳六站（王中王 47313.com，.dev 模板）：平特一肖 + 金牌六肖 + 三组三连肖 + 内部一肖一码。"""
    f = {}
    Z = ZODIACS
    # 平特一肖：{t}期;平特①肖【羊羊】
    m = re.search(rf'{t}期;平特①肖【([{Z}])\1】', text)
    if m:
        f['aoliu6_pingte1'] = m.group(1)
    # 金牌六肖：{t}期⑥肖【龙牛鸡马猴兔】
    m = re.search(rf'{t}期⑥肖【([{Z}]{{6}})】', text)
    if m:
        f['aoliu6_zodiac6'] = m.group(1)
    # 三组三连肖：{t}期; ③组三连肖11.12倍（换行）【XXX】【XXX】【XXX】
    m = re.search(rf'{t}期;\s*③组三连肖[^\n]*\s*【([{Z}]+)】【([{Z}]+)】【([{Z}]+)】', text)
    if m:
        f['aoliu6_sanlian1'] = m.group(1)
        f['aoliu6_sanlian2'] = m.group(2)
        f['aoliu6_sanlian3'] = m.group(3)
    # 内部一肖一码：第{t}期内部一肖一码【鸡34】
    m = re.search(rf'第{t}期内部一肖一码【([{Z}])(\d+)】', text)
    if m:
        f['aoliu6_yixiao1'] = m.group(1)
        f['aoliu6_yima1'] = f"{int(m.group(2)):02d}"
    # 精准九肖：{t}期;【龙牛鸡马猴兔鼠羊蛇】开:？00准（站点偶发只填 8 肖，兼容 8~9 个）
    m = re.search(rf'{t}期;【([{Z}]{{8,9}})】开', text)
    if m:
        f['aoliu6_zodiac9'] = m.group(1)
    return f


def parse_lianmeng(text, t):
    """联盟站（港澳大联盟 01491122，0149 导航）：七/五/三/二肖码。"""
    f = {}
    Z = ZODIACS
    # 字段块在 "{t}期:观看不行动" 之后、"{t}期:前方无绝路" 之前
    m = re.search(rf'{t}期:观看不行动[\s\S]*?{t}期:前方无绝路', text)
    blk = m.group(0) if m else text
    m = re.search(rf'七肖[:：]([{Z}]+)\s*⑥码[:：]([\d\s]+)', blk)
    if m:
        f['lianmeng_zodiac7'] = m.group(1)
        c = extract_codes(m.group(2))
        if c:
            f['lianmeng_codes6'] = c
    m = re.search(rf'五肖[:：]([{Z}]+)\s*⑤码[:：]([\d\s]+)', blk)
    if m:
        f['lianmeng_zodiac5'] = m.group(1)
        c = extract_codes(m.group(2))
        if c:
            f['lianmeng_codes5'] = c
    m = re.search(rf'三肖[:：]([{Z}]+)\s*④码[:：]([\d\s]+)', blk)
    if m:
        f['lianmeng_zodiac3'] = m.group(1)
        c = extract_codes(m.group(2))
        if c:
            f['lianmeng_codes4'] = c
    m = re.search(rf'二肖[:：]([{Z}]+)~~稳准狠\s*②码[:：]([\d\s]+)', blk)
    if m:
        f['lianmeng_zodiac2'] = m.group(1)
        c = extract_codes(m.group(2))
        if c:
            f['lianmeng_codes2'] = c
    # 无错九肖：{t}期:九肖【蛇兔羊牛猴狗鼠龙马】开:？00
    m = re.search(rf'{t}期:九肖【([{Z}]{{9}})】', text)
    if m:
        f['lianmeng_zodiac9'] = m.group(1)
    return f


def parse_dasan(text, t):
    """大三站（大三巴 3807.com）：七/五/二肖码 + 单双主二肖 + 主力推荐一肖 + 无敌平特 + 家野主二肖 + 大神两波。"""
    f = {}
    Z = ZODIACS
    # 七五三二肖码：字段块在 "{t}期:推荐" 之前（文本从旧到新，取 seg 内最后一个匹配）
    idx = text.find(f'{t}期:推荐')
    seg = text[max(0, idx - 400): idx] if idx >= 0 else text
    ms = re.findall(rf'七肖[:：]([{Z}]+)\s*⑦码[:：]([\d\s]+)', seg)
    if ms:
        f['dasan_zodiac7'] = ms[-1][0]
        c = extract_codes(ms[-1][1])
        if c:
            f['dasan_codes7'] = c
    ms = re.findall(rf'五肖[:：]([{Z}]+)\s*⑤码[:：]([\d\s]+)', seg)
    if ms:
        f['dasan_zodiac5'] = ms[-1][0]
        c = extract_codes(ms[-1][1])
        if c:
            f['dasan_codes5'] = c
    ms = re.findall(rf'三肖[:：]([{Z}]+)\s*③码[:：]([\d\s]+)', seg)
    if ms:
        f['dasan_zodiac3'] = ms[-1][0]
        c = extract_codes(ms[-1][1])
        if c:
            f['dasan_codes3'] = c
    ms = re.findall(rf'二肖[:：]([{Z}]+)\s*②码[:：]([\d\s]+)', seg)
    if ms:
        f['dasan_zodiac2'] = ms[-1][0]
        c = extract_codes(ms[-1][1])
        if c:
            f['dasan_codes2'] = c
    # 单双主二肖：{t}期:单数双数【单数+兔羊】
    m = re.search(rf'{t}期:单数双数【(单数|双数)\+([{Z}]+)】', text)
    if m:
        f['dasan_danshuang'] = '单' if m.group(1) == '单数' else '双'
        f['dasan_danshuang2'] = m.group(2)
    # 主力推荐一肖一码：{t}期:主力推荐【马49-01】
    m = re.search(rf'{t}期:主力推荐【([{Z}])(\d+)', text)
    if m:
        f['dasan_zhuli1'] = m.group(1)
        f['dasan_zhuli_ma'] = f"{int(m.group(2)):02d}"
    # 无敌平特一肖：{t}期:无敌平特〖虎肖〗
    m = re.search(rf'{t}期:无敌平特〖([{Z}])肖〗', text)
    if m:
        f['dasan_pingte1'] = m.group(1)
    # 家野主二肖：{t}期:家禽野兽【家禽+蛇猴】
    m = re.search(rf'{t}期:家禽野兽【(家禽|野兽)\+([{Z}]+)】', text)
    if m:
        f['dasan_jiaye'] = '家畜' if m.group(1) == '家禽' else '野兽'
        f['dasan_jiaye2'] = m.group(2)
    # 大神两波：{t}期:大神两波『红波绿波』
    m = re.search(rf'{t}期:大神两波『(红波|蓝波|绿波)(红波|蓝波|绿波)』', text)
    if m:
        f['dasan_wave1'] = WAVES.get(m.group(1), '')
        f['dasan_wave2'] = WAVES.get(m.group(2), '')
    # 九肖：{t}期⑨肖\t马鼠狗猪蛇兔虎牛猴\t开:？00（兼容「⑨肖」/「九肖」两种写法）
    m = re.search(rf'{t}期[;:]?(?:⑨|九)肖\s*([{Z}]{{9}})', text)
    if m:
        f['dasan_zodiac9'] = m.group(1)
    return f


def parse_sijiu49(text, t):
    """49导航站（0049zy2 / 5049.com）：六/五/三/二肖码 + 暴富双波 + 内幕大小 + 每周必开 + 本周八码。"""
    f = {}
    Z = ZODIACS
    # 六五三二肖码（"5049.com内幕料"栏目，最新期在最前 → 取第一个匹配）
    # 预判：{t}期⑨肖 是否已公开真实数据（历史期）。顶部内幕料「六肖:XXX⑥码:YYY」等无期号，
    # 永远是「最新期」数据；历史期回采时这些字段会错位，需留空，仅带期号字段（⑥肖/③肖/⑨肖）可靠。
    historical = bool(re.search(rf'{t}期⑨肖\s*([{Z}]{{9}})', text))
    # 六肖：带期号「{t}期⑥肖 XXX」优先（历史期回采正确），顶部内幕料「六肖:XXX⑥码:YYY」fallback（仅最新期）
    m6 = re.search(rf'{t}期⑥肖\s*([{Z}]+)', text)
    ms6 = re.findall(rf'六肖[:：]([{Z}]+)\s*⑥码[:：]([\d.]+)', text)
    if m6:
        f['sijiu49_zodiac6'] = m6.group(1)
    elif ms6 and not historical:
        f['sijiu49_zodiac6'] = ms6[0][0]
        c = extract_codes(ms6[0][1])
        if c:
            f['sijiu49_codes6'] = c
    # 五肖：无带期号格式，仅顶部内幕料（历史期无数据，留空避免错位）
    if not historical:
        ms = re.findall(rf'五肖[:：]([{Z}]+)\s*⑤码[:：]([\d.]+)', text)
        if ms:
            f['sijiu49_zodiac5'] = ms[0][0]
            c = extract_codes(ms[0][1])
            if c:
                f['sijiu49_codes5'] = c
    # 三肖：带期号「{t}期③肖 XXX」优先（历史期回采正确），顶部内幕料「三肖:XXX③码:YYY」fallback（仅最新期）
    m3 = re.search(rf'{t}期③肖\s*([{Z}]+)', text)
    ms3 = re.findall(rf'三肖[:：]([{Z}]+)\s*③码[:：]([\d.]+)', text)
    if m3:
        f['sijiu49_zodiac3'] = m3.group(1)
    elif ms3 and not historical:
        f['sijiu49_zodiac3'] = ms3[0][0]
        c = extract_codes(ms3[0][1])
        if c:
            f['sijiu49_codes3'] = c
    # 二肖：无带期号格式，仅顶部内幕料（历史期无数据，留空避免错位）
    if not historical:
        ms = re.findall(rf'二肖[:：]([{Z}]+)\s*②码[:：]([\d.]+)', text)
        if ms:
            f['sijiu49_zodiac2'] = ms[0][0]
            c = extract_codes(ms[0][1])
            if c:
                f['sijiu49_codes2'] = c
    # 暴富双波：{t}期:暴富双波【红波绿波】
    m = re.search(rf'{t}期:暴富双波【(红波|蓝波|绿波)(红波|蓝波|绿波)】', text)
    if m:
        f['sijiu49_wave1'] = WAVES.get(m.group(1), '')
        f['sijiu49_wave2'] = WAVES.get(m.group(2), '')
    # 内幕大小：{t}期:明总内幕大小【大数】
    m = re.search(rf'{t}期:明总内幕大小【(大数|小数)】', text)
    if m:
        f['sijiu49_size'] = '大' if m.group(1) == '大数' else '小'
    # 每周必开：{x}期-{y}期:必开【羊猪】
    for m in re.finditer(rf'(\d+)期-(\d+)期:必开【([{Z}]+)】', text):
        x, y = int(m.group(1)), int(m.group(2))
        if x <= t <= y:
            f['sijiu49_zodiac2_weekly'] = m.group(3)
            break
    # 本周八码：{x}期-{y}期〖必开八码〗开?期准 【03、08、...】
    for m in re.finditer(rf'(\d+)期-(\d+)期〖必开八码〗[^\n]*【([\d、]+)】', text):
        x, y = int(m.group(1)), int(m.group(2))
        if x <= t <= y:
            c = extract_codes(m.group(2))
            if c:
                f['sijiu49_codes8'] = c
            break
    # 九肖：{t}期⑨肖\t猴马蛇龙鸡牛猪羊狗\t开:？00准
    m = re.search(rf'{t}期⑨肖\s*([{Z}]{{9}})', text)
    if m:
        f['sijiu49_zodiac9'] = m.group(1)
    elif re.search(rf'{t}期⑨肖[^\n]*(提前公开|马上发财|内幕大公开)', text):
        # 最新期九肖被站点改为「会员提前公开」跳转，免费域名拿不到真实值（如 324期⑨肖 已在784784.com提前公开）
        f['_zodiac9_placeholder'] = True
    return f


PARSERS = {
    "中特": parse_zhongte,
    "金算": parse_jinsuan,
    "聚宝": parse_jubao,
    "米老": parse_milao,
    "哪吒": parse_nezha,
    "大赢": parse_daying,
    "风云": parse_fengyun,
    "四九": parse_sijiu,
    "藏宝": parse_cangbao,
    # ── 多组汇总3 ──
    "澳刘": parse_aoliu,
    "金多": parse_jinduo,
    "计划": parse_jihua,
    "澳六": parse_aoliu6,
    "联盟": parse_lianmeng,
    "大三": parse_dasan,
    "49导航": parse_sijiu49,
}

# 多组汇总3 站点（写 multi_group_summary3 表）。验证码站（大三/49导航）待接入后补入。
SUMMARY3_SITES = {"澳刘", "金多", "计划", "澳六", "联盟", "大三", "49导航"}


def period_to_date(period):
    return (date(2026, 5, 4) + timedelta(days=period - 124)).strftime("%Y-%m-%d")


def period_ceiling():
    """采集期号上限 = 今天对应期号；每晚 21:30 开奖后站点翻到下一期（明天期号）+1。"""
    from datetime import datetime as _dt
    today = date.today()
    base = (today - date(2026, 5, 4)).days + 124
    now = _dt.now()
    if now.hour > 21 or (now.hour == 21 and now.minute >= 30):
        base += 1
    return base


def save_fields(site, period, fields):
    if not fields:
        return None
    draw_date = period_to_date(period)
    db = sqlite3.connect(DB_PATH, timeout=30)
    try:
        cols = list(fields.keys())
        sets = ", ".join([f"{c}=excluded.{c}" for c in cols])
        # 风云站 → multi_group_summary（多组汇总 V1）；多组汇总3 站 → summary3；其余 V2 站 → summary2
        if site in SUMMARY3_SITES:
            table = "multi_group_summary3"
        elif site == "风云":
            table = "multi_group_summary"
        else:
            table = "multi_group_summary2"
        db.execute(
            f"INSERT INTO {table} (draw_date, period, {', '.join(cols)}) "
            f"VALUES (?, ?, {', '.join('?' * len(cols))}) "
            f"ON CONFLICT(draw_date) DO UPDATE SET {sets}, period=excluded.period",
            [draw_date, f"{period}期"] + [fields[c] for c in cols],
        )
        db.commit()
    finally:
        db.close()
    return draw_date


def save_hongsan_range(start, end, codes):
    """轰动三省：把 3 码填入 start~end 每一期的 aoliu_hongsan3。"""
    db = sqlite3.connect(DB_PATH, timeout=30)
    try:
        for p in range(start, end + 1):
            dd = period_to_date(p)
            db.execute(
                "INSERT INTO multi_group_summary3 (draw_date, period, aoliu_hongsan3) "
                "VALUES (?, ?, ?) "
                "ON CONFLICT(draw_date) DO UPDATE SET aoliu_hongsan3=excluded.aoliu_hongsan3",
                (dd, f"{p}期", codes),
            )
        db.commit()
    finally:
        db.close()
    return f"{start}-{end}期"


def save_wuqi_ranges(ranges):
    """金算五期规律③码：多组 (start, end, codes) 展开填入 jinsuan_wuqi3。"""
    db = sqlite3.connect(DB_PATH, timeout=30)
    try:
        for start, end, codes in ranges:
            for p in range(start, end + 1):
                dd = period_to_date(p)
                db.execute(
                    "INSERT INTO multi_group_summary2 (draw_date, period, jinsuan_wuqi3) "
                    "VALUES (?, ?, ?) "
                    "ON CONFLICT(draw_date) DO UPDATE SET jinsuan_wuqi3=excluded.jinsuan_wuqi3",
                    (dd, f"{p}期", codes),
                )
        db.commit()
    finally:
        db.close()
    return f"{len(ranges)} 组"


def fetch_and_save(site, url, wait=10, force_period=None):
    t_start = time.time()
    if not ensure_cdp():
        return {"site": site, "status": "fail", "error": "CDP Edge 实例启动失败（9224 不通）"}

    def _detect(txt):
        if site == "风云":
            return fengyun_target_period(txt)
        if site == "藏宝":
            return cangbao_target_period(txt)
        if site in ("米老", "哪吒"):
            return milao_target_period(txt)
        if site in SUMMARY3_SITES:
            return dev_target_period(txt)
        return target_period(txt)

    text = fetch_text(url, wait)
    if force_period:
        t = int(force_period)
    else:
        t = _detect(text)
        # CDP 冷启动首访常加载慢/空，最多重试 3 次（等待递增，站点逐步预热）
        retry = 0
        while (not text or not t) and retry < 3:
            if time.time() - t_start > 60:
                return {"site": site, "status": "fail", "error": "采集超时（60s，站点可能抽风，可点「一键修复」后重试）"}
            retry += 1
            text = fetch_text(url, wait + 5 * retry)
            if not text:
                continue
            t = _detect(text)
    if not t:
        _txt = (text or "").strip()
        _snippet = _txt.replace("\n", " ")[:150]
        if not _txt:
            _why = "采集文本为空"
        elif "期" not in _txt:
            _why = "文本无「期」字样（疑似空白页/导航壳/验证码页）"
        else:
            _nums = re.findall(r'\d+\s*期', _txt)
            _why = "含「期」但无「第X期」格式" + (("，疑似期号：" + "、".join(_nums[:8])) if _nums else "（页面结构可能变更）")
        return {"site": site, "status": "fail",
                "error": f"未识别到目标期号（{_why}；采集文本 {len(_txt)} 字）：{_snippet}"}
    # 未指定期号时约束上限，防止采到未来期
    if force_period is None and t > period_ceiling():
        t = period_ceiling()
    fields = PARSERS[site](text, t)
    if not fields:
        return {"site": site, "status": "fail", "period": t, "error": "未解析到有效字段（可能下一期尚未公开）"}
    # 轰动三省多期展开（澳刘站）：把 3 码填入 X~Y 每一期
    hongsan = fields.pop('_hongsan_range', None)
    wuqi = fields.pop('_wuqi_ranges', None)
    zodiac9_placeholder = fields.pop('_zodiac9_placeholder', False)
    if not fields:
        # 当期核心预测字段为空（仅多期范围字段命中）——避免「字段=0 但 status=ok」的假成功
        # （#2916 澳刘改版教训：parse 只命中 _hongsan_range，pop 后 fields 空，旧代码仍返回 ok）
        if hongsan:
            save_hongsan_range(*hongsan)
        if wuqi:
            save_wuqi_ranges(wuqi)
        return {"site": site, "status": "fail", "period": t,
                "error": "当期核心预测字段未解析到（仅多期范围字段），可能该期数据尚未公开"}
    draw_date = save_fields(site, t, fields)
    if hongsan:
        save_hongsan_range(*hongsan)
    if wuqi:
        save_wuqi_ranges(wuqi)
    result = {"site": site, "status": "ok", "period": t, "draw_date": draw_date, "fields": fields}
    if zodiac9_placeholder:
        result["note"] = "九肖未公开（最新期已迁会员域名，免费域名仅历史期可见）"
    return result


if __name__ == "__main__":
    import sys
    SITES = {
        "中特": "https://piao2233mi.0149q8.app:2026/01491111.app",
        "金算": "https://01491111qaz916.0149z62.app:2026/77770149.app",
        "聚宝": "https://jb2fhsa817jb.0149a55.app:2026/01493456.app",
        "米老": "https://zzxxtt12151.12151c.app:8450/ok.html#ai5",
        "哪吒": "https://qgpy8713071.13071fj.app:8447/ok.html",
        "大赢": "https://77770149qaz524.0149a18.app:2026/01493333.app#toubu18",
        "风云": "https://f4d9-x1b6n3.r8n2q5k0l.dev:2028/#26210gg",
        "四九": "https://c9iohz3r.0149c16.app:4330/_0149_.app#0149mr",
        "藏宝": "https://84g0ck8kk8.49088aa.app:2544/#dh1",
    }
    sel = {k: SITES[k] for k in sys.argv[1:] if k in SITES} if len(sys.argv) > 1 else SITES
    for site, url in sel.items():
        print(f"\n===== 采集 {site} =====")
        r = fetch_and_save(site, url)
        print(json.dumps(r, ensure_ascii=False, indent=2))
    close_cdp()
    print("\n（CDP 实例已关闭）")
