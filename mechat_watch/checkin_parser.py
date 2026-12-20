"""群打卡文本解析：把“模板型”打卡消息拆成结构化跑步条目。

输入：messages 列表（mechat_watch.store 的字段：type/content/sender/sender_wxid/time/server_id/msg_key）
输出：entries 列表，每条 = 一次跑步（一人一天一次），字段见 parse_entry。
"""

from __future__ import annotations

import re
from datetime import date, datetime

ALIAS_PREFIX = re.compile(r"^[A-Za-z0-9_\-\.]{3,32}:\s*\n")

DATE_HEADER = re.compile(
    r"^\s*(?:\d{1,2}\s*[\.、．]\s*)?"
    r"(?:(?P<m1>\d{1,2})\s*月\s*(?P<d1>\d{1,2})\s*日|(?P<m2>\d{1,2})\s*[\./]\s*(?P<d2>\d{1,2}))(?![\/\d])"
)

FIELD_LABELS = (r"(?:平均步频|平均心率|平均配速|平均步幅|平均等强配速|累计爬升|累计下降|整体感觉|整体感受|训练总结|"
                r"跑鞋|用鞋|配速|步频|心率|步幅|爬升|下降|感觉|感受|总结|心得|鞋)")

# 距离：支持 公里 / km / KM / k / ㎞
DIST_RE = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(公里|km|KM|Km|㎞|k(?![A-Za-z]))")

PACE_RES = [
    re.compile(r"配速\s*[：:]?\s*(\d{1,2})\s*[′'’]\s*(\d{1,2})\s*[″\"”]?"),      # 5'30 / 6′42″
    re.compile(r"配速\s*[：:]?\s*(\d{1,2})\s*分\s*(\d{1,2})\s*秒?"),               # 5分30秒
    re.compile(r"配速\s*[：:]?\s*(\d)\s*[\.．]\s*(\d{2})(?!\d)"),                 # 6.30
    re.compile(r"配速\s*[：:]?\s*(\d{1,2})\s*[：:]\s*(\d{2})(?!\d)"),              # 5:30
    re.compile(r"配速\s*[：:]?\s*([2-9])(\d{2})(?!\d)"),                          # 553
]

# 训练类型（只在标题行判定，按优先级）
TYPE_RULES = [
    ("越野跑", r"越野"),
    ("比赛", r"全马|半马|马拉松|比赛|赛事|厦马|容马|广马|梅马|马\s*拉松|山地马"),
    ("间歇跑", r"间歇|×\s*\d|\*\s*\d{1,2}|x\s*\d{1,2}\b|组快|冲刺跑|重复跑"),
    ("节奏跑", r"节奏"),
    ("长距离", r"长距离|LSD|lsd"),
    ("步幅专项", r"步幅专项|加速跑|专项跑"),
    ("跑步机", r"跑步机"),
    ("恢复跑", r"恢复"),
    ("有氧跑", r"有氧"),
    ("慢跑", r"慢跑"),
]
NON_RUN_HEADER = re.compile(r"休息|肌力|力量|核心|爬楼|游泳|骑行|单车|羽毛球|篮球|徒步|散步")

# 主观感受抽取
FEELING_RE = re.compile(r"(?:整体感觉|整体感受|训练总结|感觉|感受|总结|心得)\s*[：:]?\s*(.+)", re.S)

# 明确不是跑步的打卡口径（按用户要求：只记跑步）
TRAINING_TYPES = ["有氧跑", "恢复跑", "节奏跑", "间歇跑", "长距离", "越野跑", "比赛", "慢跑", "步幅专项", "跑步机", "未注明"]


def clean_alias_prefix(content: str) -> str:
    s = content or ""
    m = ALIAS_PREFIX.match(s)
    return s[m.end():] if m else s


def _parse_header_date(header: str, msg_date: date) -> str | None:
    m = DATE_HEADER.match(header)
    if not m:
        return None
    mo = int(m.group("m1") or m.group("m2"))
    da = int(m.group("d1") or m.group("d2"))
    year = msg_date.year
    if mo > msg_date.month + 2:  # 年初补记去年 12 月
        year -= 1
    try:
        return date(year, mo, da).isoformat()
    except ValueError:
        return None


def parse_pace(text: str) -> int | None:
    for rx in PACE_RES:
        m = rx.search(text)
        if not m:
            continue
        a, b = int(m.group(1)), int(m.group(2))
        if b >= 60:
            continue
        sec = a * 60 + b
        if 150 <= sec <= 1500:
            return sec
    return None


def _header_line(block: str) -> str:
    for ln in block.splitlines():
        if ln.strip():
            return ln.strip()
    return ""


def _distance_from_header(header: str) -> float | None:
    vals = []
    for m in DIST_RE.finditer(header):
        v = float(m.group(1))
        if 1.0 <= v <= 100:  # 过滤 “10*200km” 这类组数×距离的写法
            vals.append(v)
    return round(sum(vals), 2) if vals else None


def _classify_type(header: str) -> str:
    for name, pat in TYPE_RULES:
        if re.search(pat, header):
            return name
    return "未注明"


def parse_entry(block: str, msg_date: date) -> dict | None:
    header = _header_line(block)
    if not header:
        return None
    if NON_RUN_HEADER.search(header) and not re.search(r"跑", header):
        return None
    distance = _distance_from_header(header)
    ttype = _classify_type(header)
    if distance is None and ttype == "未注明":
        # 标题只有 “1. 1月8日 11” 这种缺单位的情况：留空，不猜
        pass
    if distance is None and ttype in ("未注明", "恢复跑", "有氧跑", "慢跑") and not re.search(r"配速|心率|步频", block):
        return None
    e = {
        "run_date": _parse_header_date(header, msg_date),
        "training_type": ttype,
        "distance_km": distance,
        "avg_pace_sec": parse_pace(block),
        "avg_hr": None, "avg_cadence": None, "avg_stride_m": None, "elev_gain_m": None,
        "shoe": None, "feeling": None, "raw": block.strip()[:500],
    }
    m = re.search(r"心率\s*[：:]?\s*(\d{2,3})", block)
    if m and 60 <= int(m.group(1)) <= 230:
        e["avg_hr"] = int(m.group(1))
    m = re.search(r"步频\s*[：:]?\s*(\d{2,3})", block)
    if m and 120 <= int(m.group(1)) <= 230:
        e["avg_cadence"] = int(m.group(1))
    m = re.search(r"步幅\s*[：:]?\s*(\d(?:\.\d{1,2})?)", block)
    if m:
        v = float(m.group(1))
        if 0.5 <= v <= 2.0:
            e["avg_stride_m"] = v
    m = re.search(r"爬升\s*[：:]?\s*(\d+(?:\.\d+)?)", block)
    if m and float(m.group(1)) <= 5000:
        e["elev_gain_m"] = float(m.group(1))
    m = re.search(r"(?:跑鞋|用鞋|鞋)\s*[：:]\s*([^\n]{1,30})", block)
    if m:
        e["shoe"] = re.sub(r"\s+", " ", m.group(1)).strip()[:20]
    m = FEELING_RE.search(block)
    if m:
        e["feeling"] = re.sub(r"\s+", " ", m.group(1)).strip()[:200]
    if e["distance_km"] is None and e["avg_pace_sec"] is None and e["avg_hr"] is None:
        return None
    return e


def split_entry_blocks(body: str, msg_date: date) -> list[str]:
    lines = body.splitlines()
    starts: list[int] = []
    pos = 0
    for ln in lines:
        if DATE_HEADER.match(ln):
            starts.append(pos)
        pos += len(ln) + 1
    if not starts:
        return [body]
    blocks = []
    for i, st in enumerate(starts):
        en = starts[i + 1] if i + 1 < len(starts) else len(body)
        blocks.append(body[st:en])
    if starts[0] > 0 and re.search(r"配速|步频|心率|整体感觉", body[:starts[0]]):
        blocks[0] = body[:starts[0]] + "\n" + blocks[0]
    return blocks


def is_template_message(body: str) -> bool:
    if len(body) < 25 or body.lstrip().startswith(("<", "<?xml")):
        return False
    hints = re.findall(r"配速|步频|心率|整体感觉|整体感受|训练总结", body)
    return len(hints) >= 2


def parse_messages(messages: list[dict]) -> list[dict]:
    """把 text 类型消息里的模板打卡拆成跑步条目列表（含发送者与消息元信息，去重）。"""
    out: list[dict] = []
    seen: set[tuple] = set()
    for r in messages:
        if r.get("type") != "text":
            continue
        body = clean_alias_prefix(r.get("content") or "")
        if not is_template_message(body):
            continue
        try:
            msg_dt = datetime.strptime(r["time"], "%Y-%m-%d %H:%M:%S")
        except Exception:
            continue
        for blk in split_entry_blocks(body, msg_dt.date()):
            if not re.search(r"配速|步频|心率", blk):
                continue
            e = parse_entry(blk, msg_dt.date())
            if not e:
                continue
            if e["run_date"] is None:
                e["run_date"] = msg_dt.date().isoformat()
            key = (r.get("sender_wxid"), e["run_date"], e["distance_km"], e["avg_pace_sec"], e["avg_hr"],
                   e["avg_cadence"], (e["raw"] or "")[:60])
            if key in seen:
                continue
            seen.add(key)
            e.update(sender=r.get("sender"), sender_wxid=r.get("sender_wxid"), msg_time=r.get("time"),
                     server_id=r.get("server_id"), msg_key=r.get("msg_key"))
            out.append(e)
    out.sort(key=lambda x: (x["run_date"] or "", x["msg_time"] or ""))
    return out
