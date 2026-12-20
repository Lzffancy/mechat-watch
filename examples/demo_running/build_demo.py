"""生成一份完全合成的群打卡数据 → demo_state.db → demo_report.html，用于离线演示 / clone 后验收入门。

用法（在仓库根目录）：
    python examples/demo_running/build_demo.py
"""

from __future__ import annotations

import datetime as dt
import os
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from wxchat_watch import store  # noqa: E402
from wxchat_watch.report_running import build_report  # noqa: E402

HERE = Path(__file__).resolve().parent
TZ = dt.timezone(dt.timedelta(hours=8))
COACH = "教练阿德"

ATHLETES = [
    # name, wxid, base_pace_sec, hr, cadence, weekly_freq, base_dist, shoe, types_cycle
    ("阿飞", "wxid_demo_afei", 360, 148, 182, 4, 10.0, "特步 2000", ["有氧跑", "有氧跑", "节奏跑", "有氧跑", "长距离"]),
    ("小北", "wxid_demo_xiaobei", 390, 152, 176, 3, 8.0, "亚瑟士 GT2000", ["有氧跑", "恢复跑", "有氧跑", "长距离"]),
    ("晨风", "wxid_demo_chenfeng", 330, 156, 184, 3, 12.0, "索康尼 啡速3", ["有氧跑", "间歇跑", "长距离", "比赛"]),
    ("圆圆", "wxid_demo_yuanyuan", 420, 142, 178, 5, 6.0, "安踏 C202", ["恢复跑", "有氧跑", "有氧跑", "恢复跑", "有氧跑"]),
    ("老周", "wxid_demo_laozhou", 410, 145, 170, 2, 14.0, "凯乐石 EX3", ["长距离", "越野跑"]),
    ("米粒", "wxid_demo_mili", 375, 150, 180, 3, 9.0, "耐克 飞马", ["有氧跑", "恢复跑", "节奏跑", "有氧跑"]),
]
FEELINGS = [
    "状态不错，跑完很轻松，晚饭前跑完的。",
    "早上没睡好，前面有点沉，后程跑开就好了。",
    "天气闷热，心率偏高，补水两瓶。",
    "按课表控心率跑，感觉舒服。",
    "加班后夜跑，腿有点紧，跑完拉伸十分钟。",
    "周末长距离，带了能量胶和盐丸，后程掉速。",
    "和同事一起晨跑，节奏稳定，体感良好。",
]
COACH_REPLIES = [
    "状态不错，继续保持。",
    "状态还行，心率偏高，注意恢复。",
    "节奏跑质量不错，量稍微少了一点。",
    "恢复跑别跑太快，慢一点更有效。",
    "状态一般，注意休息和拉伸。",
    "长距离配速控制得不错，补给节奏再练练。",
]


def _fmt_pace3(sec: int) -> str:
    m, s = divmod(int(sec), 60)
    return f"{m}{s:02d}"


def build_messages(seed: int = 20260105) -> list[dict]:
    rnd = random.Random(seed)
    start = dt.date(2026, 1, 5)  # 周一
    msgs: list[dict] = []
    seq = [100000]

    def next_id() -> int:
        seq[0] += 1
        return seq[0]

    def add(mtype: str, local_type: int, ts: int, sender: str, wxid: str, content: str):
        sid = next_id()
        t = dt.datetime.fromtimestamp(ts, TZ)
        msgs.append({
            "msg_key": str(sid), "server_id": sid, "db": "demo.db", "local_id": sid, "ts": ts,
            "time": t.strftime("%Y-%m-%d %H:%M:%S"), "sort_seq": sid, "sender_id": 1,
            "sender_wxid": wxid, "sender": sender, "type": mtype, "local_type": local_type, "content": content,
        })
        return sid

    for week in range(10):
        monday = start + dt.timedelta(days=7 * week)
        for name, wxid, base_pace, hr, cad, freq, base_dist, shoe, cycle in ATHLETES:
            # 每人每周在固定偏移日打卡（老周腿伤缺席第 4 周；圆圆第 8 周只打 2 次）
            if name == "老周" and week == 3:
                continue
            days = sorted(rnd.sample([0, 1, 2, 3, 4, 5, 6], k=freq))
            if name == "圆圆" and week == 7:
                days = days[:2]
            run_day = monday + dt.timedelta(days=days[0])
            blocks = []
            for i, off in enumerate(days):
                d = monday + dt.timedelta(days=off)
                if d > dt.date(2026, 3, 22):
                    continue
                ttype = cycle[(week + i) % len(cycle)] if name != "晨风" else cycle[(week + i) % len(cycle)]
                if name == "老周":
                    ttype = "长距离" if i == 0 else "越野跑"
                dist = base_dist * rnd.uniform(0.85, 1.15)
                pace = base_pace + rnd.randint(-12, 12)
                hrv = hr + rnd.randint(-6, 8)
                if ttype == "恢复跑":
                    dist *= 0.65; pace += 45; hrv -= 8
                elif ttype == "节奏跑":
                    pace -= 28; hrv += 6
                elif ttype == "间歇跑":
                    dist = 8.0; pace -= 45; hrv += 8
                elif ttype == "长距离":
                    dist = max(21.5, base_dist * 2.1); pace += 18
                elif ttype == "越野跑":
                    dist = max(15.0, base_dist * 1.5); pace += 95; hrv += 2
                elif ttype == "比赛":
                    dist = 21.0975; pace -= 15; hrv += 8
                dist = round(dist * 2) / 2
                cad_v = cad + rnd.randint(-4, 4)
                block = (
                    f"1.{d.month}月{d.day}日 {ttype}{dist:g}km\n"
                    f"2.鞋：{shoe}\n"
                    f"3.平均步频：{cad_v}\n"
                    f"4.平均心率：{hrv}\n"
                    f"5.平均配速：{_fmt_pace3(pace)}\n"
                    f"6.整体感觉：{rnd.choice(FEELINGS)}"
                )
                blocks.append(block)
            if not blocks:
                continue
            # 老周每两周把两次训练合并成一条「周汇总」消息（多日期头拆条场景）
            if name == "老周" and week % 2 == 0 and len(blocks) >= 2:
                body = "\n\n".join(blocks)
                run_day = monday + dt.timedelta(days=days[-1])
            else:
                body = blocks[0]
            hour, minute = rnd.choice([(7, 30), (20, 30), (22, 10)])
            ts = int(dt.datetime(run_day.year, run_day.month, run_day.day, hour, minute, tzinfo=TZ).timestamp())
            sid = add("text", 1, ts, name, wxid, body)
            # 教练引用回复（约 55% 概率）
            if rnd.random() < 0.55:
                title = rnd.choice(COACH_REPLIES)
                quote = (
                    '<msg><appmsg appid="" sdkver="0"><title>' + title + "</title><type>57</type>"
                    "<refermsg><type>1</type><svrid>" + str(sid) + "</svrid><displayname>" + name +
                    "</displayname><content>" + body.replace("&", "&amp;").replace("<", "&lt;") + "</content></refermsg>"
                    "</appmsg></msg>"
                )
                add("app:quote", 244813135921, ts + 1800, COACH, "wxid_demo_coach", quote)
    msgs.sort(key=lambda m: (m["ts"], m["server_id"]))
    return msgs


def main() -> int:
    db_path = HERE / "demo_state.db"
    if db_path.exists():
        db_path.unlink()
    con = store.connect(db_path)
    store.init_db(con)
    target = {"target_id": "demo", "kind": "group", "wxid": "demo@chatroom", "name": "示例跑团打卡群", "filter_wxid": None}
    store.upsert_target(con, target)
    msgs = build_messages()
    ins, upd, same = store.upsert_messages(con, "demo", msgs)
    con.close()
    print(f"demo messages: {len(msgs)} (inserted {ins})")
    out_html = HERE / "demo_report.html"
    info = build_report(db_path, "demo", out_html, title="示例跑团打卡群 · 跑步打卡个人评估报告", coach_name=COACH)
    print(info)
    # 清理演示用临时库与逐人档案目录，只保留单文件报告 + 汇总 CSV
    for p in (db_path, HERE / "demo_state.db-wal", HERE / "demo_state.db-shm"):
        if p.exists():
            p.unlink()
    import shutil
    shutil.rmtree(HERE / "athletes", ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
