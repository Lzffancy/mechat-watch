"""跑步打卡分析（个人维度）：从 state.db 的群消息解析打卡条目 → 按人统计/排名/画像 → 单文件 HTML 报告。"""

from __future__ import annotations

import collections
import datetime as _dt
import html
import math
import os
import re
import statistics
from pathlib import Path

from . import store
from .ability import AXES, RUBRIC_VERSION, WEIGHTS, MIN_FULL, MIN_PARTIAL, score_athlete
from .checkin_parser import TRAINING_TYPES, clean_alias_prefix, is_template_message, parse_messages

EASY_TYPES = ("恢复跑", "有氧跑", "慢跑", "未注明")
HARD_TYPES = ("间歇跑", "节奏跑", "比赛", "步幅专项")

# ---------- 格式化 ----------


def fmt_pace(sec: float | None) -> str:
    if not sec:
        return "—"
    sec = int(round(sec))
    return f"{sec // 60}'{sec % 60:02d}\""


def esc(s) -> str:
    return html.escape(str(s if s is not None else ""))


def week_monday(iso: str) -> str:
    d = _dt.date.fromisoformat(iso)
    return (d - _dt.timedelta(days=d.weekday())).isoformat()


def _nice_max(v: float) -> float:
    if v <= 0:
        return 1
    exp = 10 ** math.floor(math.log10(v))
    for m in (1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10):
        if v <= m * exp:
            return m * exp
    return 10 * exp


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    k = (len(s) - 1) * q
    lo, hi = int(math.floor(k)), int(math.ceil(k))
    return s[lo] if lo == hi else s[lo] + (s[hi] - s[lo]) * (k - lo)


# ---------- SVG 图表 ----------


def _svg_open(width: int, height: int, label: str) -> str:
    return (f'<svg viewBox="0 0 {width} {height}" width="100%" role="img" aria-label="{esc(label)}" '
            f'xmlns="http://www.w3.org/2000/svg" class="chart">')


def svg_bar(labels, values, *, width=640, height=250, color="#b23a2a", unit="", label_every=1,
            show_values=True, yticks=4, small=False) -> str:
    L, R, T, B = (42, 12, 18, 34) if small else (44, 14, 24, 42)
    pw, ph = width - L - R, height - T - B
    vmax = _nice_max(max(values or [0]))
    parts = [_svg_open(width, height, "柱状图")]
    for i in range(yticks + 1):
        y = T + ph - ph * i / yticks
        parts.append(f'<line x1="{L}" y1="{y:.1f}" x2="{L + pw}" y2="{y:.1f}" stroke="#e2dccd" stroke-width="1"/>')
        parts.append(f'<text x="{L - 8}" y="{y + 4:.1f}" text-anchor="end" class="ax">{vmax * i / yticks:g}</text>')
    n = max(1, len(values))
    step = pw / n
    bw = max(4, min(38, step * 0.62))
    for i, (lab, v) in enumerate(zip(labels, values)):
        x = L + step * i + (step - bw) / 2
        h = ph * (v / vmax) if vmax else 0
        y = T + ph - h
        parts.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bw:.1f}" height="{max(h, 0):.1f}" rx="2" fill="{color}"/>')
        if show_values and v:
            parts.append(f'<text x="{x + bw / 2:.1f}" y="{y - 6:.1f}" text-anchor="middle" class="val">{v:g}{unit}</text>')
        if i % label_every == 0:
            parts.append(f'<text x="{x + bw / 2:.1f}" y="{T + ph + 19}" text-anchor="middle" class="ax">{esc(lab)}</text>')
    parts.append("</svg>")
    return "".join(parts)


def svg_line(labels, values, *, width=640, height=250, color="#2e5c63", unit="", yticks=4,
             fill="rgba(46,92,99,.12)") -> str:
    L, R, T, B = 46, 18, 26, 40
    pw, ph = width - L - R, height - T - B
    vmax = _nice_max(max(values or [0]))
    n = max(2, len(values))
    parts = [_svg_open(width, height, "折线图")]
    for i in range(yticks + 1):
        y = T + ph - ph * i / yticks
        parts.append(f'<line x1="{L}" y1="{y:.1f}" x2="{L + pw}" y2="{y:.1f}" stroke="#e2dccd" stroke-width="1"/>')
        parts.append(f'<text x="{L - 8}" y="{y + 4:.1f}" text-anchor="end" class="ax">{vmax * i / yticks:g}</text>')
    pts = []
    for i, v in enumerate(values):
        x = L + pw * i / (n - 1)
        y = T + ph - ph * (v / vmax)
        pts.append((x, y))
    d = " ".join(f"{'M' if i == 0 else 'L'}{x:.1f},{y:.1f}" for i, (x, y) in enumerate(pts))
    parts.append(f'<path d="{d} L{pts[-1][0]:.1f},{T + ph} L{pts[0][0]:.1f},{T + ph} Z" fill="{fill}" stroke="none"/>')
    parts.append(f'<path d="{d}" fill="none" stroke="{color}" stroke-width="2" stroke-linejoin="round"/>')
    for x, y in pts:
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="2.6" fill="{color}"/>')
    ev = max(1, math.ceil(len(labels) / 10))
    for i, lab in enumerate(labels):
        if i % ev == 0 or i == len(labels) - 1:
            x = L + pw * i / (n - 1)
            parts.append(f'<text x="{x:.1f}" y="{T + ph + 20}" text-anchor="middle" class="ax">{esc(lab)}</text>')
    if values:
        mi = max(range(len(values)), key=lambda i: values[i])
        x, y = pts[mi]
        parts.append(f'<text x="{min(max(x, L + 30), L + pw - 30):.1f}" y="{max(y - 9, 14):.1f}" text-anchor="middle" '
                     f'class="val">{values[mi]:g}{unit}</text>')
    parts.append("</svg>")
    return "".join(parts)


def svg_hbar(items, *, width=460, color="#2e5c63", max_value=None, unit="", label_w=118, row_h=26) -> str:
    n = len(items)
    height = 14 + n * row_h + 8
    vmax = _nice_max(max_value or max((v for _, v in items), default=1))
    parts = [_svg_open(width, height, "水平条形图")]
    bw_max = width - label_w - 58
    for i, (lab, v) in enumerate(items):
        y = 12 + i * row_h
        bw = bw_max * v / vmax
        parts.append(f'<text x="{label_w - 8}" y="{y + row_h / 2 + 4}" text-anchor="end" class="ax">{esc(lab)}</text>')
        parts.append(f'<rect x="{label_w}" y="{y + 5}" width="{max(bw, 1):.1f}" height="{row_h - 10}" rx="2" fill="{color}"/>')
        parts.append(f'<text x="{label_w + bw + 6:.1f}" y="{y + row_h / 2 + 4}" class="val">{v:g}{unit}</text>')
    parts.append("</svg>")
    return "".join(parts)


def svg_radar(axes: list[dict], *, width=330, height=262, color="#b23a2a") -> str:
    """7 维能力雷达图。axes: [{key,name,score}]（按 AXES 顺序）。"""
    n = len(axes)
    cx, cy, R = width / 2, height / 2 + 4, 76
    parts = [_svg_open(width, height, "能力雷达图")]
    angles = [-math.pi / 2 + 2 * math.pi * i / n for i in range(n)]

    def pt(i, frac):
        return cx + R * frac * math.cos(angles[i]), cy + R * frac * math.sin(angles[i])

    for ring in (0.2, 0.4, 0.6, 0.8, 1.0):
        pts = " ".join(f"{pt(i, ring)[0]:.1f},{pt(i, ring)[1]:.1f}" for i in range(n))
        parts.append(f'<polygon points="{pts}" fill="none" stroke="#e2dccd" stroke-width="1"/>')
    for i in range(n):
        x, y = pt(i, 1.0)
        parts.append(f'<line x1="{cx}" y1="{cy}" x2="{x:.1f}" y2="{y:.1f}" stroke="#e2dccd" stroke-width="1"/>')
    vals = []
    for i, a in enumerate(axes):
        sc = a.get("score")
        vals.append(max(0.0, min(100.0, float(sc))) if sc is not None else 0.0)
    poly = " ".join(f"{pt(i, vals[i] / 100)[0]:.1f},{pt(i, vals[i] / 100)[1]:.1f}" for i in range(n))
    parts.append(f'<polygon points="{poly}" fill="{color}" fill-opacity="0.20" stroke="{color}" stroke-width="2" stroke-linejoin="round"/>')
    for i, a in enumerate(axes):
        x, y = pt(i, vals[i] / 100)
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3" fill="{color}"/>')
        lx, ly = pt(i, 1.0 + 26 / R)
        cos = math.cos(angles[i])
        anchor = "middle" if abs(cos) < 0.25 else ("start" if cos > 0 else "end")
        name = a["name"]
        sc = a.get("score")
        parts.append(f'<text x="{lx:.1f}" y="{ly - 3:.1f}" text-anchor="{anchor}" class="ax" '
                     f'style="font-size:11px;fill:#4a4338">{esc(name)}</text>')
        parts.append(f'<text x="{lx:.1f}" y="{ly + 10:.1f}" text-anchor="{anchor}" class="val" '
                     f'style="font-size:11px">{esc("—" if sc is None else f"{sc:g}")}</text>')
    parts.append("</svg>")
    return "".join(parts)


# ---------- 统计 ----------


def _parse_coach_replies(msgs: list[dict], coach_name: str | None = None):
    """返回 (全部引用回复, {被点评人: [点评标题]}, 教练点评标题列表, 教练名)。

    coach_name 未指定时自动取引用回复（app:quote）发得最多的人；一条都没有则返回空。
    """
    by_svrid = {str(m["server_id"]): m for m in msgs if m.get("server_id")}
    quotes = [m for m in msgs if m["type"] == "app:quote"]
    if not coach_name and quotes:
        coach_name = collections.Counter(q.get("sender") for q in quotes).most_common(1)[0][0]
    received: dict[str, list[str]] = collections.defaultdict(list)
    all_coach_titles: list[str] = []
    for q in quotes:
        if coach_name and q["sender"] != coach_name:
            continue
        raw = html.unescape(q["content"] or "")
        mt = re.search(r"<title>(.*?)</title>", raw, re.S)
        title = re.sub(r"<[^>]+>", "", mt.group(1)) if mt else ""
        title = re.sub(r"@\S+", "", title).strip()
        if not title:
            continue
        all_coach_titles.append(title)
        ms = re.search(r"<refermsg>.*?<svrid>(\d+)</svrid>", raw, re.S)
        orig = by_svrid.get(ms.group(1)) if ms else None
        if orig and orig.get("sender") and orig["sender"] != coach_name:
            received[orig["sender"]].append(title)
    return quotes, received, all_coach_titles, coach_name


def compute_report(msgs: list[dict], *, title: str | None = None, coach_name: str | None = None) -> dict:
    entries = parse_messages(msgs)
    if not entries:
        raise ValueError("没有解析出任何跑步打卡条目")
    type_counts = collections.Counter(m["type"] for m in msgs)
    template_msgs = {m["msg_key"] for m in msgs
                     if m["type"] == "text" and is_template_message(clean_alias_prefix(m["content"] or ""))}

    quotes, coach_received, coach_titles, coach_name = _parse_coach_replies(msgs, coach_name)
    ref_svrids = set()
    for q in quotes:
        mm = re.search(r"<refermsg>.*?<svrid>(\d+)</svrid>", html.unescape(q["content"] or ""), re.S)
        if mm:
            ref_svrids.add(mm.group(1))
    replied_templates = sum(1 for m in msgs if m["msg_key"] in template_msgs and str(m.get("server_id") or "") in ref_svrids)
    coach_kw = ["恢复", "量", "心率", "步幅", "步频", "慢", "快", "强度", "配速", "拉伸", "放松", "补给", "休息"]

    # ---- 全局月份轴 ----
    months = sorted({m["time"][:7] for m in msgs if m["type"] != "system" and m["time"]})
    month_labels = [f"{int(mo[5:7])}月" for mo in months]

    # ---- 个人统计 ----
    mem: dict[str, list[dict]] = collections.defaultdict(list)
    for e in entries:
        mem[e["sender"]].append(e)

    runners: list[dict] = []
    for name, lst in mem.items():
        lst.sort(key=lambda e: (e["run_date"] or "", e["msg_time"] or ""))
        n = len(lst)
        kms = [e["distance_km"] for e in lst if e["distance_km"]]
        paces = [e["avg_pace_sec"] for e in lst if e["avg_pace_sec"]]
        hrs = [e["avg_hr"] for e in lst if e["avg_hr"]]
        cads = [e["avg_cadence"] for e in lst if e["avg_cadence"]]
        strides = [e["avg_stride_m"] for e in lst if e["avg_stride_m"]]
        total_km = sum(kms)
        week_set = set()
        wk_km: dict[str, float] = collections.defaultdict(float)
        for e in lst:
            if e["run_date"]:
                w = week_monday(e["run_date"])
                week_set.add(w)
                wk_km[w] += e["distance_km"] or 0
        weeks = len(week_set)
        m_km = collections.defaultdict(float)
        for e in lst:
            if e["distance_km"]:
                m_km[(e["msg_time"] or "")[:7]] += e["distance_km"]
        month_km = [round(m_km.get(mo, 0), 1) for mo in months]
        tc = collections.Counter(e["training_type"] for e in lst)
        hard = sum(1 for e in lst if e["training_type"] in HARD_TYPES)
        easy = sum(1 for e in lst if e["training_type"] in EASY_TYPES)
        longn = sum(1 for e in lst if e["training_type"] == "长距离" or (e["distance_km"] or 0) >= 20)
        races = tc.get("比赛", 0)
        # 有氧效率：只取轻松课（有氧/恢复/慢跑/常态）的 速度(m/s) ÷ 心率
        eff_easy = [((1000 / e["avg_pace_sec"]) / e["avg_hr"]) for e in lst
                    if e["avg_pace_sec"] and e["avg_hr"] and e["training_type"] in EASY_TYPES]
        eff_med = round(statistics.median(eff_easy), 4) if eff_easy else None
        # 速度能力：强度课配速中位
        hard_paces = [e["avg_pace_sec"] for e in lst
                      if e["avg_pace_sec"] and e["training_type"] in HARD_TYPES]
        hard_pace_med = round(statistics.median(hard_paces)) if hard_paces else None
        eff_trend = None
        if len(eff_easy) >= 9:
            k = max(3, len(eff_easy) // 3)
            a, b = statistics.mean(eff_easy[:k]), statistics.mean(eff_easy[-k:])
            eff_trend = round((b - a) / a * 100, 1)
        longest = max(lst, key=lambda e: e["distance_km"] or 0)
        # 首末跨周（含首尾），用于稳定性/持续性
        wk_list = sorted(week_set)
        span_weeks = 0
        if wk_list:
            d0, d1 = _dt.date.fromisoformat(wk_list[0]), _dt.date.fromisoformat(wk_list[-1])
            span_weeks = (d1 - d0).days // 7 + 1
        cr = coach_received.get(name, [])
        wxid = lst[0].get("sender_wxid")
        ckw = [(k, sum(1 for t in cr if k in t)) for k in coach_kw]
        ckw = [(k, v) for k, v in ckw if v > 0]
        ckw.sort(key=lambda kv: -kv[1])
        runners.append({
            "name": name, "wxid": wxid, "n": n, "km": round(total_km, 1), "avg_dist": round(total_km / len(kms), 1) if kms else None,
            "max_dist": round(longest["distance_km"], 1) if longest.get("distance_km") else None,
            "max_dist_date": longest.get("run_date"), "max_dist_type": longest.get("training_type"),
            "weeks": weeks, "span_weeks": span_weeks, "wk_avg": round(total_km / weeks, 1) if weeks else None,
            "best_wk": round(max(wk_km.values()), 1) if wk_km else None,
            "pace_med": round(statistics.median(paces)) if paces else None,
            "pace_best": min(paces) if paces else None,
            "hr_med": round(statistics.median(hrs)) if hrs else None, "hr_max": max(hrs) if hrs else None,
            "cad_med": round(statistics.median(cads)) if cads else None,
            "cad180": round(sum(1 for c in cads if c >= 180) / len(cads) * 100) if cads else None,
            "stride_med": round(statistics.median(strides), 2) if strides else None,
            "hard": hard, "easy": easy, "hard_pct": round(hard / n * 100), "long": longn, "races": races,
            "types": tc.most_common(), "month_km": month_km, "first": lst[0]["run_date"], "last": lst[-1]["run_date"],
            "coach_n": len(cr), "coach_kw": ckw[:4], "coach_samples": [t for t in cr if len(t) >= 8][:2],
            "hard_pace_med": hard_pace_med, "eff_med": eff_med, "eff_n": len(eff_easy), "eff_trend": eff_trend,
            "data_counts": {"距离": len(kms), "配速": len(paces), "心率": len(hrs), "步频": len(cads), "步幅": len(strides)},
            "longest_run": {"date": longest.get("run_date"), "type": longest.get("training_type"),
                            "distance_km": longest.get("distance_km"), "pace_sec": longest.get("avg_pace_sec"),
                            "hr": longest.get("avg_hr")},
        })

    runners.sort(key=lambda r: (-r["n"], -r["km"], r["name"]))
    for i, r in enumerate(runners, 1):
        r["rank"] = i

    # 榜内名次（仅在有有效数值的人里排）
    def assign_rank(key: str, reverse: bool = True, min_n: int = 1):
        cand = [r for r in runners if r.get(key) is not None and r["n"] >= min_n]
        cand.sort(key=lambda r: (r[key] if not reverse else -r[key], r["name"]))
        for i, r in enumerate(cand, 1):
            r[f"rank_{key}"] = i

    assign_rank("km")
    assign_rank("n")
    assign_rank("pace_med", reverse=False, min_n=8)   # 越小越快
    assign_rank("cad_med", reverse=True, min_n=8)

    # ---- 能力评分（7 维锚点 + 综合分；n<8 不出综合分）----
    for r in runners:
        r["ability"] = score_athlete(r)
        r["composite"] = r["ability"]["composite"]
    comp_runners = sorted([r for r in runners if r["composite"] is not None],
                          key=lambda r: (-r["composite"], r["name"]))
    for i, r in enumerate(comp_runners, 1):
        r["rank_composite"] = i

    # 群体分位数（用于标签）
    n_vals = [r["n"] for r in runners]
    km_vals = [r["km"] for r in runners if r["km"] > 0]
    pace_vals = [r["pace_med"] for r in runners if r["pace_med"] and r["n"] >= 5]
    hr_vals = [r["hr_med"] for r in runners if r["hr_med"] and r["n"] >= 5]
    thr = {
        "n_p75": _pct(n_vals, 0.75), "km_p75": _pct(km_vals, 0.75),
        "pace_p25": _pct(pace_vals, 0.25), "pace_p75": _pct(pace_vals, 0.75),
        "hr_p25": _pct(hr_vals, 0.25), "hr_p75": _pct(hr_vals, 0.75),
    }

    for r in runners:
        tags = []
        if r["n"] >= 15 or (thr["n_p75"] and r["n"] >= thr["n_p75"] and r["n"] >= 10):
            tags.append("高频打卡")
        if r["km"] >= 300 or (thr["km_p75"] and r["km"] >= thr["km_p75"] and r["km"] >= 100):
            tags.append("跑量担当")
        if r["avg_dist"] and r["avg_dist"] >= 15:
            tags.append("单次里程长")
        if r["pace_med"] and r["n"] >= 5 and thr["pace_p25"] and r["pace_med"] <= thr["pace_p25"]:
            tags.append("配速偏快")
        if r["pace_med"] and r["n"] >= 5 and thr["pace_p75"] and r["pace_med"] >= thr["pace_p75"]:
            tags.append("慢跑为主")
        if r["hr_med"] and r["n"] >= 5 and thr["hr_p25"] and r["hr_med"] <= thr["hr_p25"]:
            tags.append("低心率巡航")
        if r["hr_med"] and r["n"] >= 5 and thr["hr_p75"] and r["hr_med"] >= thr["hr_p75"]:
            tags.append("高心率输出")
        if r["cad180"] is not None and r["cad180"] >= 60:
            tags.append("步频达标")
        if r["cad180"] is not None and r["cad180"] <= 25:
            tags.append("步频偏低")
        if r["long"] >= 3:
            tags.append("长距离常客")
        if r["hard"] >= 3 and r["hard_pct"] >= 20:
            tags.append("强度课型")
        if r["races"] >= 1:
            tags.append("有比赛记录")
        if r["coach_n"] >= 10:
            tags.append("教练常点评")
        r["tags"] = tags[:4] or ["参与型"]

        # ---- 个人评估文字（全部来自计算值） ----
        seg = [f'打卡 {r["n"]} 次（全群第 {r["rank"]}），覆盖 {r["weeks"]} 个自然周，'
               f'累计 {r["km"]:g} km' + (f'（周均 {r["wk_avg"]:g} km）' if r["wk_avg"] else '') + '。']
        if r["avg_dist"]:
            seg.append(f'单次均距 {r["avg_dist"]:g} km，最长 {r["max_dist"]:g} km'
                       + (f'（{r["max_dist_date"][5:]}，{r["max_dist_type"]}）' if r["max_dist_date"] else '') + '。')
        tech = []
        if r["pace_med"]:
            tech.append(f'配速中位 {fmt_pace(r["pace_med"])}/km')
        if r["hr_med"]:
            tech.append(f'心率中位 {r["hr_med"]}（最高 {r["hr_max"]}）')
        if r["cad_med"]:
            tech.append(f'步频中位 {r["cad_med"]} spm（≥180 占 {r["cad180"]}%）')
        if tech:
            seg.append("；".join(tech) + '。')
        seg.append(f'课型：有氧/恢复/常态 {r["easy"]} 次，强度课 {r["hard"]} 次（{r["hard_pct"]}%），长距离或 ≥20km {r["long"]} 次。')
        if r["coach_n"]:
            seg.append(f'收到教练引用点评 {r["coach_n"]} 条' + (f'，高频词：{"、".join(k for k, _ in r["coach_kw"][:3])}' if r["coach_kw"] else '') + '。')
        if r["eff_trend"] is not None:
            t = r["eff_trend"]
            word = "上升" if t >= 5 else ("下降" if t <= -5 else "基本持平")
            seg.append(f'配速/心率效率（前后各 1/3 均值）{word}（{t:+.1f}%，样本少仅供参照）。')
        if r.get("composite") is not None:
            low = f'；有效打卡仅 {r["n"]} 次，样本偏少，分数仅供参考' if r["n"] < MIN_FULL else ''
            seg.append(f'能力综合分 {r["composite"]:g}（7 维锚点评分 v{RUBRIC_VERSION}），综合榜第 {r["rank_composite"]}{low}。')
        else:
            seg.append(f'有效打卡 {r["n"]} 次，可用维度不足，暂不出综合分。')
        r["eval"] = "".join(seg)

    # ---- 维度领先 ----
    leaders = []
    lead_comp = [r for r in comp_runners if r["n"] >= MIN_FULL] or comp_runners
    if lead_comp:
        leaders.append(("能力综合第一", lead_comp[0], lambda r: f'{r["composite"]:g} 分 · 打卡 {r["n"]} 次'))
    leaders.append(("出勤王", max(runners, key=lambda r: (r["n"], r["km"])), lambda r: f'{r["n"]} 次'))
    kmr = [r for r in runners if r["km"] > 0]
    if kmr:
        l = max(kmr, key=lambda r: r["km"])
        leaders.append(("跑量王", l, lambda r: f'{r["km"]:g} km'))
    for label, key, rev, min_n, fmt in (
            ("最快中位配速", "pace_med", False, 8, lambda r: fmt_pace(r["pace_med"]) + "/km"),
            ("最低中位心率", "hr_med", False, 8, lambda r: f'{r["hr_med"]} bpm'),
            ("步频中位最高", "cad_med", True, 8, lambda r: f'{r["cad_med"]} spm · ≥180 占 {r["cad180"]}%'),
            ("长距离最多", "long", True, 5, lambda r: f'{r["long"]} 次'),
            ("教练点评最多", "coach_n", True, 1, lambda r: f'{r["coach_n"]} 条')):
        cand = [r for r in runners if r.get(key) is not None and r["n"] >= min_n]
        if cand:
            l = sorted(cand, key=lambda r: (-r[key] if rev else r[key], r["name"]))[0]
            leaders.append((label, l, fmt))

    # ---- 群体分布（作为个人评估的参照系） ----
    dists = [e["distance_km"] for e in entries if e["distance_km"]]
    paces = [e["avg_pace_sec"] for e in entries if e["avg_pace_sec"]]
    hrs = [e["avg_hr"] for e in entries if e["avg_hr"]]
    cads = [e["avg_cadence"] for e in entries if e["avg_cadence"]]
    wk_km: dict[str, float] = collections.defaultdict(float)
    for e in entries:
        if e["run_date"]:
            wk_km[week_monday(e["run_date"])] += e["distance_km"] or 0
    weeks = []
    if wk_km:
        cur, end = _dt.date.fromisoformat(min(wk_km)), _dt.date.fromisoformat(max(wk_km))
        while cur <= end:
            weeks.append(cur.isoformat())
            cur += _dt.timedelta(days=7)
    pace_bins = [("<4'30\"", 0, 270), ("4'30–5'00", 270, 300), ("5'00–5'30", 300, 330), ("5'30–6'00", 330, 360),
                 ("6'00–6'30", 360, 390), ("6'30–7'00", 390, 420), ("7'00–8'00", 420, 480), ("≥8'00", 480, 9999)]
    hr_bins = [("<130", 0, 130), ("130–139", 130, 140), ("140–149", 140, 150), ("150–159", 150, 160),
               ("160–169", 160, 170), ("170–179", 170, 180), ("≥180", 180, 999)]
    cad_bins = [("<165", 0, 165), ("165–169", 165, 170), ("170–174", 170, 175), ("175–179", 175, 180),
                ("180–184", 180, 185), ("185–189", 185, 190), ("≥190", 190, 999)]
    tcount = collections.Counter(e["training_type"] for e in entries)

    evening = sum(1 for e in entries if e["msg_time"] and int(e["msg_time"][11:13]) in range(19, 24))
    overview = {
        "messages": len(msgs), "range": [msgs[0]["time"] if msgs else "", msgs[-1]["time"] if msgs else ""],
        "text": type_counts.get("text", 0), "image": type_counts.get("image", 0), "quote": type_counts.get("app:quote", 0),
        "template_msgs": len(template_msgs), "entries": len(entries), "runners": len(runners),
        "total_km": round(sum(dists), 1), "avg_km": round(statistics.mean(dists), 1) if dists else None,
        "pace_median": statistics.median(paces) if paces else None, "hr_median": statistics.median(hrs) if hrs else None,
        "cad_median": statistics.median(cads) if cads else None,
        "cad_ge180_pct": round(sum(1 for c in cads if c >= 180) / max(1, len(cads)) * 100),
        "evening_pct": round(evening / len(entries) * 100),
        "has_distance": len(dists), "has_pace": len(paces), "has_hr": len(hrs), "has_cad": len(cads),
    }
    insights = {
        "scale": f'{len(runners)} 位跑者、{len(entries)} 次跑步打卡，累计 {overview["total_km"]:,.0f} km；'
                 f'下面是按人拆开的排行榜、个人档案与画像。',
        "group": f'全群单次距离中位数 {statistics.median(dists):g} km，配速中位 {fmt_pace(overview["pace_median"])}/km，'
                 f'心率中位 {overview["hr_median"]:.0f} bpm，步频中位 {overview["cad_median"]:.0f} spm（步频 ≥180 的打卡占 {overview["cad_ge180_pct"]}%）；'
                 f'打卡有 {overview["evening_pct"]}% 发生在 19–23 点。',
        "coach": f'教练引用点评 {len(coach_titles)} 条，覆盖 {replied_templates} / {len(template_msgs)} 条模板打卡消息（{replied_templates / max(1, len(template_msgs)) * 100:.0f}%）；'
                 f'点评里出现最多的是「量 / 恢复 / 心率 / 步幅 / 步频」。',
    }
    return {
        "title": title or "跑步打卡分析报告", "generated_at": _dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "overview": overview, "insights": insights, "runners": runners, "leaders": leaders,
        "months": {"labels": month_labels},
        "weeks": {"labels": [w[5:].replace("-", "/") for w in weeks], "km": [round(wk_km.get(w, 0), 1) for w in weeks]},
        "pace_hist": {"labels": [b[0] for b in pace_bins], "counts": [sum(1 for p in paces if lo <= p < hi) for _, lo, hi in pace_bins]},
        "hr_hist": {"labels": [b[0] for b in hr_bins], "counts": [sum(1 for x in hrs if lo <= x < hi) for _, lo, hi in hr_bins]},
        "cad_hist": {"labels": [b[0] for b in cad_bins], "counts": [sum(1 for x in cads if lo <= x < hi) for _, lo, hi in cad_bins]},
        "types": [(t, tcount.get(t, 0)) for t in TRAINING_TYPES if tcount.get(t, 0)],
        "coach": {"name": coach_name, "coach_replies": len(coach_titles), "replied": replied_templates, "template": len(template_msgs),
                  "kw": [(k, sum(1 for t in coach_titles if k in t)) for k in coach_kw]},
        "thresholds": thr,
    }


# ---------- HTML ----------

CSS = """
:root{--paper:#f6f1e7;--card:#fdfaf3;--ink:#211d17;--sub:#6f6657;--line:#d9d1c0;--accent:#b23a2a;--accent2:#2e5c63}
*{box-sizing:border-box}
html,body{margin:0;padding:0}
body{background:var(--paper);color:var(--ink);font:15px/1.75 "PingFang SC","Microsoft YaHei","Noto Sans SC",sans-serif;-webkit-font-smoothing:antialiased}
.wrap{max-width:1000px;margin:0 auto;padding:46px 30px 60px}
header.top{border-bottom:2px solid var(--ink);padding-bottom:22px;margin-bottom:26px}
.kicker{font:600 11px/1.4 "Helvetica Neue",Arial,sans-serif;letter-spacing:.22em;color:var(--accent);text-transform:uppercase;margin-bottom:14px}
h1{font-family:"Songti SC","Noto Serif SC","Source Han Serif SC",SimSun,serif;font-weight:700;font-size:38px;line-height:1.25;margin:0 0 12px}
.lede{font-size:16px;color:var(--sub);max-width:780px;margin:0 0 14px}
.meta{font-size:12px;color:var(--sub);letter-spacing:.04em}
h2{font-family:"Songti SC","Noto Serif SC",SimSun,serif;font-size:24px;margin:0;font-weight:700}
.sec{margin:38px 0 0}
.sec-head{display:flex;align-items:baseline;gap:12px;border-bottom:1px solid var(--line);padding-bottom:10px;margin-bottom:16px}
.sec-no{font:600 12px/1 "Helvetica Neue",Arial,sans-serif;color:var(--accent);letter-spacing:.12em}
.sec-sub{color:var(--sub);font-size:13px}
.stats{display:grid;grid-template-columns:repeat(5,1fr);gap:12px}
.stat{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px 16px 14px}
.stat .n{font:700 27px/1.15 "Helvetica Neue",Arial,"PingFang SC",sans-serif;letter-spacing:-.01em}
.stat .u{font-size:12px;color:var(--sub);font-weight:400;margin-left:3px}
.stat .l{font-size:12px;color:var(--sub);margin-top:6px}
.panel{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:18px 18px 12px}
.panel h3{font-size:14px;margin:0 0 2px;font-weight:600}
.panel .hint{font-size:12px;color:var(--sub);margin:0 0 8px}
.chart{display:block;overflow:visible}
.chart .ax{font:400 11px "Helvetica Neue",Arial,"PingFang SC",sans-serif;fill:#8a8172}
.chart .val{font:600 11px "Helvetica Neue",Arial,"PingFang SC",sans-serif;fill:#3b352c}
.grid2{display:grid;grid-template-columns:1.1fr 1fr;gap:22px}
.grid3{display:grid;grid-template-columns:repeat(3,1fr);gap:16px}
table{width:100%;border-collapse:collapse;font-size:13px}
th{font-weight:600;text-align:left;color:var(--sub);font-size:12px;border-bottom:1px solid var(--ink);padding:8px 6px;white-space:nowrap}
th[data-key]{cursor:pointer;user-select:none}
th[data-key]:hover{color:var(--accent)}
th .arrow{font-size:9px;color:var(--accent);margin-left:2px}
td{padding:7px 6px;border-bottom:1px solid var(--line);white-space:nowrap}
tr:last-child td{border-bottom:none}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums}
.rank-table td{font-size:12.5px}
.rank-table .nm{font-weight:600}
.rank-table tr.me td{background:#fbf4e6}
.rank{color:var(--accent);font:600 12px "Helvetica Neue",Arial,sans-serif;margin-right:6px;display:inline-block;min-width:20px}
.leaders{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin-bottom:16px}
.lead{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.lead .k{font-size:11px;color:var(--accent);letter-spacing:.08em;font-weight:600}
.lead .v{font-size:14px;font-weight:600;margin-top:2px}
.lead .d{font-size:12px;color:var(--sub)}
.leg{display:flex;flex-wrap:wrap;gap:6px 8px;margin:0 0 12px}
.tag{display:inline-block;background:var(--paper);border:1px solid var(--line);border-radius:20px;padding:1px 9px;font-size:11.5px;color:var(--sub);line-height:1.7}
.tag.hot{background:#f6e3dc;border-color:#e4b9ab;color:#8e2d1e}
.pgrid{display:grid;grid-template-columns:1fr 1fr;gap:16px}
html{scroll-behavior:smooth}
.pcard{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:18px 18px 14px;break-inside:avoid;scroll-margin-top:18px}
.pcard:target{outline:2px solid var(--accent);outline-offset:3px;box-shadow:0 4px 18px rgba(178,58,42,.12)}
.athlink{color:inherit;text-decoration:none;border-bottom:1px dashed #c9b8a8}
.athlink:hover{color:var(--accent);border-bottom-color:var(--accent)}
.backtop{margin-left:auto;font-size:11px;color:var(--sub);text-decoration:none;border:1px solid var(--line);border-radius:12px;padding:1px 8px;line-height:1.6;white-space:nowrap}
.backtop:hover{color:var(--accent);border-color:var(--accent)}
.noradar{background:var(--paper);border:1px dashed var(--line);border-radius:8px;padding:14px 16px;font-size:12.5px;color:var(--sub);line-height:1.8;margin:6px 0 8px;text-align:center}
.lowsample{font-size:11.5px;color:#8a651f;text-align:center;margin:-2px 0 6px;line-height:1.7}
.phead{display:flex;align-items:baseline;gap:8px;flex-wrap:wrap;margin-bottom:10px}
.phead h3{font-family:"Songti SC","Noto Serif SC",SimSun,serif;font-size:20px;margin:0;font-weight:700}
.prank{font:700 12px "Helvetica Neue",Arial,sans-serif;color:var(--accent)}
.pstats{display:grid;grid-template-columns:repeat(5,1fr);gap:5px 6px;margin:4px 0 8px}
.pradar{max-width:340px;margin:2px auto 0}
.axisline{font-size:11.5px;color:var(--sub);text-align:center;margin:-2px 0 6px;line-height:1.8}
.pstats div{background:var(--paper);border-radius:6px;padding:6px 8px}
.pstats b{display:block;font:700 15px/1.3 "Helvetica Neue",Arial,"PingFang SC",sans-serif}
.pstats span{font-size:11px;color:var(--sub)}
.pchart{margin:2px 0 4px}
.peval{font-size:12.5px;line-height:1.75;margin:6px 0 8px;color:#3b352c}
.pcoach{font-size:12px;color:var(--sub);border-top:1px dashed var(--line);padding-top:8px;line-height:1.7}
.pcoach b{color:var(--ink);font-weight:600}
.note{font-size:12px;color:var(--sub);line-height:1.7}
.insight{background:var(--card);border-left:3px solid var(--accent);padding:12px 16px;margin:14px 0 0;font-size:13.5px}
.qual{font-size:12px;color:var(--sub);line-height:1.75}
ul.clean{margin:4px 0 0;padding-left:18px}
ul.clean li{margin:4px 0}
footer{margin-top:42px;border-top:2px solid var(--ink);padding-top:14px;font-size:12px;color:var(--sub)}
@media (max-width:860px){.stats{grid-template-columns:repeat(2,1fr)}.pgrid,.grid2,.grid3{grid-template-columns:1fr}.leaders{grid-template-columns:repeat(2,1fr)}h1{font-size:30px}.rank-table{font-size:11px}}
@media print{body{background:#fff}.pcard,.panel,.stat,.lead{break-inside:avoid}}
"""

SORT_JS = """
document.querySelectorAll('#rank-table th[data-key]').forEach(function(th){
  var dir = -1;
  th.addEventListener('click', function(){
    var key = th.getAttribute('data-key'), num = th.getAttribute('data-type') === 'num';
    var tb = document.querySelector('#rank-table tbody');
    var rows = Array.prototype.slice.call(tb.querySelectorAll('tr'));
    rows.sort(function(a,b){
      var va = a.getAttribute('data-'+key), vb = b.getAttribute('data-'+key);
      if(num){ va = parseFloat(va); vb = parseFloat(vb); return (va-vb)*dir; }
      return va.localeCompare(vb,'zh')*dir;
    });
    rows.forEach(function(r){ tb.appendChild(r); });
    dir = -dir;
    document.querySelectorAll('#rank-table th .arrow').forEach(function(s){ s.textContent=''; });
    var s = document.createElement('span'); s.className='arrow'; s.textContent = dir === 1 ? '▲' : '▼'; th.appendChild(s);
  });
});
"""


def render_html(d: dict) -> str:
    ov, ins = d["overview"], d["insights"]
    cards = [
        (f'{ov["runners"]}', "位跑者", f'完成 {ov["entries"]} 次跑步打卡'),
        (f'{ov["entries"]}', "次打卡", f'来自 {ov["template_msgs"]} 条模板消息'),
        (f'{ov["total_km"]:,.0f}', "km 累计跑量", f'单次均距 {ov["avg_km"]:g} km'),
        (fmt_pace(ov["pace_median"]), "配速中位数", f'心率中位 {ov["hr_median"]:.0f} bpm · 步频 {ov["cad_median"]:.0f} spm'),
        (f'{ov["messages"]:,}', "条群消息归档", f'图片 {ov["image"]:,} · 引用回复 {ov["quote"]:,}'),
    ]
    card_html = "".join(f'<div class="stat"><div class="n">{esc(v)}<span class="u">{esc(u)}</span></div><div class="l">{esc(l)}</div></div>'
                        for v, u, l in cards)

    # 领先榜
    lead_html = ""
    for label, r, fmt in d["leaders"]:
        lead_html += f'<div class="lead"><div class="k">{esc(label)}</div><div class="v">{esc(r["name"])}</div><div class="d">{esc(fmt(r))}</div></div>'

    # 锚点：排行榜姓名 → 个人档案卡 id
    anchor_of = {r["name"]: f"ath-{i + 1:02d}" for i, r in enumerate(d["runners"])}

    # 排行榜（全员，可点表头排序；点姓名跳到下方对应档案卡）
    trs = ""
    for r in d["runners"]:
        comp = r.get("composite")
        anchor = anchor_of[r["name"]]
        trs += (
            f'<tr data-n="{r["n"]}" data-comp="{comp if comp is not None else -1}" data-km="{r["km"]}" '
            f'data-wk="{r["wk_avg"] if r["wk_avg"] is not None else -1}" '
            f'data-avgd="{r["avg_dist"] if r["avg_dist"] is not None else -1}" data-pace="{r["pace_med"] or 99999}" '
            f'data-hr="{r["hr_med"] or 999}" data-cad="{r["cad_med"] or 0}" data-ge180="{r["cad180"] if r["cad180"] is not None else -1}" '
            f'data-maxd="{r["max_dist"] or -1}" data-hard="{r["hard"]}" data-coach="{r["coach_n"]}">'
            f'<td class="num"><span class="rank">{r["rank"]:02d}</span></td>'
            f'<td class="nm"><a class="athlink" href="#{anchor}" title="跳到 {esc(r["name"])} 的档案卡">{esc(r["name"])}</a></td>'
            f'<td class="num"><b>{comp if comp is not None else "—"}{"*" if (comp is not None and r["n"] < MIN_FULL) else ""}</b></td>'
            f'<td class="num">{r["n"]}</td>'
            f'<td class="num">{r["km"]:g}</td>'
            f'<td class="num">{r["wk_avg"] if r["wk_avg"] is not None else "—"}</td>'
            f'<td class="num">{r["avg_dist"] if r["avg_dist"] is not None else "—"}</td>'
            f'<td class="num">{fmt_pace(r["pace_med"])}</td>'
            f'<td class="num">{r["hr_med"] or "—"}</td>'
            f'<td class="num">{r["cad_med"] or "—"}</td>'
            f'<td class="num">{str(r["cad180"]) + "%" if r["cad180"] is not None else "—"}</td>'
            f'<td class="num">{r["max_dist"] if r["max_dist"] is not None else "—"}</td>'
            f'<td class="num">{r["hard"]}</td>'
            f'<td class="num">{r["coach_n"] or "—"}</td></tr>')
    rank_table = (
        '<div class="panel" style="padding:16px 14px 10px">'
        f'<h3>全群个人榜（{len(d["runners"])} 人）</h3><p class="hint">默认按打卡次数排名；点击表头可按该列重新排序（配速列升序=更快）；'
        '<b>点击姓名可跳到下方对应的档案卡</b>。'
        '「能力分」= 7 维锚点评分加权综合分（有记录即出分；≥8 次为完整样本，带 * 为 <8 次的参考分，见第 03 节）；「周均」= 总跑量 ÷ 有打卡的自然周数；'
        '「强度课」= 间歇+节奏+比赛+步幅专项；「点评」= 教练引用回复条数。</p>'
        '<div style="overflow-x:auto"><table id="rank-table" class="rank-table"><thead><tr>'
        '<th class="num">打卡排名</th><th data-key="nm" data-type="str">成员</th><th class="num" data-key="comp" data-type="num">能力分</th>'
        '<th class="num" data-key="n" data-type="num">打卡</th><th class="num" data-key="km" data-type="num">总 km</th>'
        '<th class="num" data-key="wk" data-type="num">周均 km</th><th class="num" data-key="avgd" data-type="num">均距 km</th>'
        '<th class="num" data-key="pace" data-type="num">配速中位</th><th class="num" data-key="hr" data-type="num">心率中位</th>'
        '<th class="num" data-key="cad" data-type="num">步频中位</th><th class="num" data-key="ge180" data-type="num">步频≥180</th>'
        '<th class="num" data-key="maxd" data-type="num">最长单次</th><th class="num" data-key="hard" data-type="num">强度课</th>'
        '<th class="num" data-key="coach" data-type="num">点评</th></tr></thead><tbody>'
        + trs + '</tbody></table></div></div>')

    # 个人档案卡：全员（有记录就分析）。有综合分的按综合分从高到低排、带 7 维雷达图；
    # 有效打卡 < MIN_FULL 的标「参考 / 样本少」，分数仅供参考；维度缺失过多无综合分的排最后
    comp_cards = sorted([r for r in d["runners"] if r.get("composite") is not None],
                        key=lambda r: (r.get("rank_composite", 999), r["name"]))
    no_comp_cards = sorted([r for r in d["runners"] if r.get("composite") is None],
                           key=lambda r: (r["rank"], r["name"]))
    full_cards = [r for r in comp_cards if r["n"] >= MIN_FULL]
    low_cards = [r for r in comp_cards if r["n"] < MIN_FULL]
    card_order = full_cards + low_cards + no_comp_cards
    n_low = len(low_cards)
    n_full = len(comp_cards)
    pcards = ""
    for r in card_order:
        ab = r["ability"]
        anchor = anchor_of[r["name"]]
        has_comp = r.get("composite") is not None
        low = r["n"] < MIN_FULL
        tags = "".join(f'<span class="tag{" hot" if i == 0 else ""}">{esc(t)}</span>' for i, t in enumerate(r["tags"]))
        if low:
            tags += '<span class="tag" style="border-color:#e0c48a;color:#8a651f;background:#fbf2dc">样本少</span>'
        if has_comp and not low:
            head_label = f'能力 No.{r["rank_composite"]:02d}'
        elif has_comp:
            head_label = f'{"参考" if r["n"] >= MIN_PARTIAL else "样本"} No.{r["rank_composite"]:02d}'
        else:
            head_label = f'档案 No.{r["rank"]:02d}'
        mini = svg_bar(d["months"]["labels"], r["month_km"], width=440, height=140, color="#2e5c63", label_every=1,
                       show_values=False, yticks=2, small=True)
        type_line = " · ".join(f"{t} {n}" for t, n in r["types"][:5])
        ck = " · ".join(f"{k}×{v}" for k, v in r["coach_kw"]) or "—"
        sample = f'<br>“{esc(r["coach_samples"][0][:70])}”' if r["coach_samples"] else ""
        comp_txt = f'{r["composite"]:g}' if has_comp else "—"
        if has_comp:
            radar = svg_radar(ab["axes"])
            axis_line = " · ".join(f'{esc(a["name"])} <b>{a["score"]:g}</b>' for a in ab["axes"] if a["score"] is not None)
            low_note = (f'<div class="lowsample">有效打卡 {r["n"]} 次（{"参考" if r["n"] >= MIN_PARTIAL else "样本少"}），'
                        f'各维与综合分仅供参考</div>') if low else ''
            ability_html = f'<div class="pradar">{radar}</div><div class="axisline">{axis_line}</div>{low_note}'
        else:
            ability_html = ('<div class="noradar">缺少可用维度（距离/配速/步频等），暂不出雷达图与综合分；'
                            '以下为基础数据与文本评估。</div>')
        pcards += (
            f'<div class="pcard" id="{anchor}"><div class="phead"><span class="prank">{head_label}</span><h3>{esc(r["name"])}</h3>{tags}'
            f'<a class="backtop" href="#rank-table">↑ 返回榜单</a></div>'
            f'<div class="pstats">'
            f'<div><b>{comp_txt}</b><span>能力综合分</span></div>'
            f'<div><b>{r["n"]}</b><span>打卡次数</span></div>'
            f'<div><b>{r["km"]:g}</b><span>累计 km</span></div>'
            f'<div><b>{r["wk_avg"] if r["wk_avg"] is not None else "—"}</b><span>周均 km</span></div>'
            f'<div><b>{fmt_pace(r["pace_med"])}</b><span>配速中位</span></div>'
            f'<div><b>{r["hr_med"] or "—"}</b><span>心率中位</span></div>'
            f'<div><b>{r["cad_med"] or "—"}</b><span>步频中位</span></div>'
            f'<div><b>{r["max_dist"] if r["max_dist"] is not None else "—"}</b><span>最长单次 km</span></div>'
            f'<div><b>{r["hard"]}</b><span>强度课次数</span></div>'
            f'<div><b>{r["coach_n"] or "—"}</b><span>教练点评</span></div>'
            f'</div>'
            f'{ability_html}'
            f'<div class="pchart">{mini}</div>'
            f'<div class="note">月度跑量（km，{d["months"]["labels"][0]}–{d["months"]["labels"][-1]}）；课型：{esc(type_line)}</div>'
            f'<p class="peval">{esc(r["eval"])}</p>'
            f'<div class="pcoach"><b>教练点评</b> {r["coach_n"]} 条 · 关键词：{esc(ck)}{sample}</div></div>')

    rubric_desc = [
        ("跑量基础", "15%", "周均跑量 = 总 km ÷ 有活跃打卡的自然周数", "10km=38 · 20km=60 · 30km=78 · 40km=90 · 50km=100"),
        ("长距离耐力", "20%", "最长单次 60% + ≥20km 次数 40%", "最长 15km=45 · 半马=62 · 30km=80 · 42.2km=95；次数 1 次=45 · 4 次=78 · 8 次=95"),
        ("速度能力", "20%", "强度课（间歇/节奏/比赛/步幅专项）配速中位；无强度课退回最快单次配速", "5'00\"=76 · 5'30\"=66 · 6'00\"=56 · 6'30\"=47 · 4'30\"=84 · 3'30\"=96"),
        ("有氧效率", "20%", "轻松课（有氧/恢复/慢跑/常态）EF = 速度(m/s) ÷ 心率 的中位（需 ≥3 条）", "0.016=45 · 0.0185=70 · 0.020=85 · 0.022=100"),
        ("跑步技术", "10%", "步频中位 70% + ≥180 占比 30%", "步频 170=50 · 180=80 · 190=100；占比 50%=70 · 90%=100"),
        ("训练结构", "10%", "强度课占比 60% + 长距离次数 40%", "强度占比 15–25% 最优=100；0%=30；40%=65；长距离 3 次=85"),
        ("训练稳定性", "5%", "出勤频率 50% + 活跃周持续性 50%", "2 次/周=76 · 3 次/周=92；持续性（活跃周÷首末跨周）100%=100"),
    ]
    rubric_rows = "".join(
        f'<tr><td><b>{esc(n)}</b></td><td class="num">{esc(w)}</td><td>{esc(a)}</td><td>{esc(b)}</td></tr>'
        for n, w, a, b in rubric_desc)

    week_chart = svg_line(d["weeks"]["labels"], d["weeks"]["km"], height=230, color="#2e5c63", unit=" km")
    pace_chart = svg_bar(d["pace_hist"]["labels"], d["pace_hist"]["counts"], height=220, color="#b23a2a", yticks=4)
    hr_chart = svg_bar(d["hr_hist"]["labels"], d["hr_hist"]["counts"], height=220, color="#b23a2a", yticks=4)
    cad_chart = svg_bar(d["cad_hist"]["labels"], d["cad_hist"]["counts"], height=220, color="#2e5c63", yticks=4)
    type_chart = svg_hbar([(t, n) for t, n in d["types"]], width=460, color="#2e5c63", unit=" 次", label_w=86, row_h=24)
    coach_chart = svg_hbar([(k, n) for k, n in d["coach"]["kw"] if n > 0], width=460, color="#b23a2a", unit=" 次", label_w=70, row_h=24)

    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(d["title"])}</title><style>{CSS}</style></head>
<body><div class="wrap">
<header class="top">
  <div class="kicker">Runner profile analysis · {esc(ov["range"][0][:4])}</div>
  <h1>{esc(d["title"])}</h1>
  <p class="lede">{esc(ins["scale"])}</p>
  <div class="meta">数据来源：微信群聊本地库增量归档 mechat_watch · 统计口径：文本模板打卡解析 · 生成时间 {esc(d["generated_at"])}</div>
</header>

<div class="stats">{card_html}</div>
<div class="insight">{esc(ins["group"])}</div>

<section class="sec">
  <div class="sec-head"><span class="sec-no">01</span><h2>个人排行榜</h2><span class="sec-sub">按人排名，点表头可排序，点姓名跳到档案卡</span></div>
  <div class="leaders">{lead_html}</div>
  {rank_table}
  <div class="note" style="margin-top:10px">说明：<b>左侧排名按打卡次数排序</b>（次数相同看跑量）；<b>能力分</b>是另一套 7 维锚点评分，点「能力分」表头可按综合分重排，两者用途不同。
  少样本（&lt;{MIN_FULL} 次）不出能力分，其配速/心率/步频波动也大。女性跑者的心率/配速天然与男性不同，不做男女混排的「更强」结论。</div>
</section>

<section class="sec">
  <div class="sec-head"><span class="sec-no">02</span><h2>个人档案与能力卡</h2><span class="sec-sub">共 {len(d["runners"])} 人，有记录就分析：{n_full} 人带 7 维雷达图与综合分；其中 {n_low} 人有效打卡 &lt;{MIN_FULL} 次，标「样本少」，分数仅供参考</span></div>
  <div class="pgrid">{pcards}</div>
  <div class="note" style="margin-top:12px">标签规则：高频打卡 ≥15 次；跑量担当 ≥300km；配速偏快/慢跑为主 = 个人配速中位处于全群前/后 25%（≥5 次，配速数字越大越慢）；低心率巡航/高心率输出 = 心率中位处于全群后/前 25%；步频达标 = ≥180 占比 ≥60%，步频偏低 ≤25%；长距离常客 ≥3 次（课型或 ≥20km）；强度课型 = 间歇+节奏+比赛+步幅专项 ≥3 次且占比 ≥20%；教练常点评 = 收到教练引用回复 ≥10 条。标签是相对全群的描述，不代表褒贬。</div>
</section>

<section class="sec">
  <div class="sec-head"><span class="sec-no">03</span><h2>能力评分口径</h2><span class="sec-sub">rubric v{RUBRIC_VERSION} · 7 维绝对锚点评分，0–100</span></div>
  <div class="panel" style="padding:14px 14px 10px">
    <table><thead><tr><th>维度</th><th class="num">权重</th><th>评分依据</th><th>锚点（原始值 → 分数，线性插值）</th></tr></thead>
    <tbody>{rubric_rows}</tbody></table>
  </div>
  <div class="note" style="margin-top:10px">
    <b>综合分</b> = Σ(权重 × 维度分) ÷ 可用维度权重（某维缺数据时剔除并重新归一化；可用权重 &lt; 0.6 时不出综合分）。
    <b>全员评估</b>：有记录即出雷达图与综合分；有效打卡 ≥{MIN_FULL} 次为「完整」样本；{MIN_PARTIAL}–{MIN_FULL - 1} 次标「参考」；&lt;{MIN_PARTIAL} 次标「样本少」——低样本分数波动大，仅供看趋势与特征，不据此下强结论。
    各维原始值与依据见 <code>reports/athletes/&lt;姓名&gt;.json</code> 与 <code>athletes.csv</code>。
  </div>
</section>

<section class="sec">
  <div class="sec-head"><span class="sec-no">04</span><h2>群体参照系</h2><span class="sec-sub">个人评估所对比的全群分布与整体节奏</span></div>
  <div class="panel"><h3>周跑量（全群合计，km）</h3><p class="hint">按训练日期归入自然周；峰值来自 1 月底阳江拉练周</p>{week_chart}</div>
  <div class="grid3" style="margin-top:16px">
    <div class="panel"><h3>平均配速分布（/km）</h3><p class="hint">n = {sum(d["pace_hist"]["counts"])}，中位 {fmt_pace(ov["pace_median"])}</p>{pace_chart}</div>
    <div class="panel"><h3>平均心率分布（bpm）</h3><p class="hint">n = {sum(d["hr_hist"]["counts"])}，中位 {ov["hr_median"]:.0f}</p>{hr_chart}</div>
    <div class="panel"><h3>平均步频分布（spm）</h3><p class="hint">n = {sum(d["cad_hist"]["counts"])}，中位 {ov["cad_median"]:.0f}；≥180 占 {ov["cad_ge180_pct"]}%</p>{cad_chart}</div>
  </div>
  <div class="grid2" style="margin-top:16px">
    <div class="panel"><h3>训练类型分布（次）</h3><p class="hint">按标题行关键词归类；未注明 = 标题没写课型</p>{type_chart}</div>
    <div class="panel"><h3>教练点评高频词（条）</h3><p class="hint">{esc(d["coach"]["name"] or "教练")} {d["coach"]["coach_replies"]} 条引用回复标题；覆盖 {d["coach"]["replied"]} / {d["coach"]["template"]} 条模板打卡消息</p>{coach_chart}</div>
  </div>
  <div class="insight">{esc(ins["coach"])}</div>
</section>

<section class="sec">
  <div class="sec-head"><span class="sec-no">05</span><h2>数据边界与口径</h2></div>
  <div class="panel qual">
    <ul class="clean">
      <li>消息来自 {ov["messages"]:,} 条群消息（{ov["range"][0]} 至 {ov["range"][1]}），其中文本 {ov["text"]:,} 条、图片 {ov["image"]:,} 条、引用回复 {ov["quote"]:,} 条。</li>
      <li>打卡条目只取文本类「模板消息」（同时含配速/步频/心率/整体感觉等字段），一条消息里的多日周汇总按日期头拆成多条；休息、肌力、爬楼等非跑步条目不记。</li>
      <li>距离只取标题行（如「1.1月11日 15km」），避免把跑鞋型号、感受里的数字误当距离；步频 120–230、心率 60–230、配速 2'30"–25'00" 之外的异常值丢弃。</li>
      <li>共解析 {ov["entries"]} 条跑步条目：有距离 {ov["has_distance"]} 条、有配速 {ov["has_pace"]} 条、有心率 {ov["has_hr"]} 条、有步频 {ov["has_cad"]} 条；缺失值不参与对应指标的中位数/均值。同一人同一日期同一组数值的重复条目已去重。</li>
      <li>个人评估只依据打卡文本里的距离、配速、心率、步频、课型、教练点评等可验证字段；<b>不是医学或教练结论</b>。图片里的等强配速、最快 1km、训练负荷、触地时间等进阶指标尚未并入。</li>
    </ul>
  </div>
</section>

<footer>由 mechat_watch 生成 · 仅本地处理，未上传 · {esc(d["generated_at"])}</footer>
</div><script>{SORT_JS}</script></body></html>"""


def build_report(state_db: str | os.PathLike, target_id: str, out_path: str | os.PathLike,
                 *, title: str | None = None, markdown: bool = False, coach_name: str | None = None) -> dict:
    con = store.connect(state_db)
    try:
        trow = con.execute("SELECT * FROM targets WHERE target_id=?", (target_id,)).fetchone()
        msgs = store.load_messages(con, target_id)
    finally:
        con.close()
    if not msgs:
        raise ValueError(f"state.db 里没有 target={target_id} 的消息，先执行 sync")
    group_name = trow["name"] if trow else target_id
    report_title = title or f"{group_name} · 跑步打卡个人评估报告"
    data = compute_report(msgs, title=report_title, coach_name=coach_name)
    data["group"] = group_name
    html_text = render_html(data)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html_text, encoding="utf-8")
    from .athlete_profile import export_profiles
    profiles = export_profiles(data, out.parent, markdown=markdown)
    return {"out": str(out), "bytes": len(html_text.encode("utf-8")), "entries": data["overview"]["entries"],
            "runners": data["overview"]["runners"], "total_km": data["overview"]["total_km"], "title": report_title,
            "profiles": profiles}
