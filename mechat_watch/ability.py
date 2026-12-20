"""运动员能力评分 v1：7 维 0–100 绝对锚点评分 + 加权综合分。

设计原则
- 可解释：每一维 = 原始值 → 锚点表线性插值 → 0–100；原始值和依据一并输出。
- 绝对锚点：分数不随群内其他人变化，换群/换时间可比；锚点表集中在 ANCHORS，方便按教练意见校准。
- 全员评估：n >= 1 且有可用维度即给综合分与雷达图；n >= MIN_FULL(8) 标「完整」，5–7 次「参考」，<5 次「样本少」仅供参考。
- 缺失即空：没有对应数据的维度为 None，综合分按可用维度权重归一化（可用权重 < 0.6 时不出综合分）。
- 不评判医疗/生理极限：所有输入来自本人在群里填写的打卡数据。
"""

from __future__ import annotations

RUBRIC_VERSION = "1.0"
MIN_FULL = 8
MIN_PARTIAL = 5

# (key, 中文名, 权重)
AXES = [
    ("volume", "跑量基础", 0.15),
    ("endurance", "长距离耐力", 0.20),
    ("speed", "速度能力", 0.20),
    ("efficiency", "有氧效率", 0.20),
    ("technique", "跑步技术", 0.10),
    ("structure", "训练结构", 0.10),
    ("consistency", "训练稳定性", 0.05),
]
AXIS_NAMES = {k: n for k, n, _ in AXES}
WEIGHTS = {k: w for k, _, w in AXES}

# ---- 锚点表：(原始值升序, 分数 0–100) ----
ANCHORS = {
    # 周均跑量 km
    "volume": [(0, 0), (2, 8), (3, 12), (5, 22), (8, 32), (10, 38), (15, 50), (20, 60),
               (25, 70), (30, 78), (40, 90), (50, 100)],
    # 最长单次 km 与 ≥20km 次数
    "longest": [(0, 0), (5, 15), (10, 32), (15, 45), (21.1, 62), (25, 70), (30, 80), (35, 88),
                (42.2, 95), (50, 100)],
    "long_count": [(0, 0), (1, 45), (2, 60), (3, 70), (4, 78), (6, 88), (8, 95), (12, 100)],
    # 配速（秒/km，越小越快）→ 速度能力分
    "speed": [(190, 100), (210, 96), (240, 90), (270, 84), (300, 76), (330, 66), (360, 56),
              (390, 47), (420, 40), (450, 34), (480, 28), (540, 20), (600, 14), (720, 6), (900, 0)],
    # 有氧效率 EF = 速度(m/s) / 心率
    "efficiency": [(0.012, 0), (0.0135, 15), (0.014, 25), (0.0155, 40), (0.017, 55), (0.0185, 70),
                   (0.020, 85), (0.022, 100), (0.026, 100)],
    # 步频 spm 与 ≥180 占比
    "cadence": [(150, 0), (155, 15), (160, 25), (165, 38), (170, 50), (175, 65), (180, 80),
                (185, 90), (190, 100)],
    "cadence_share": [(0, 20), (25, 40), (50, 70), (60, 80), (75, 92), (90, 100), (100, 100)],
    # 强度课占比（%）：15–25% 为最优区，0 与 >40% 扣分
    "hard_pct": [(0, 30), (5, 50), (10, 65), (15, 85), (20, 100), (25, 100), (30, 85), (40, 65),
                 (50, 45), (70, 25)],
    # 长距离次数（训练结构里的执行分）
    "long_freq": [(0, 35), (1, 60), (2, 75), (3, 85), (4, 93), (6, 100)],
    # 出勤频率（次/周）与活跃周持续性
    "freq": [(0.25, 10), (0.5, 25), (0.8, 40), (1.0, 50), (1.5, 65), (2.0, 76), (2.5, 85),
             (3.0, 92), (4.0, 100)],
    "persistence": [(0.15, 20), (0.3, 35), (0.5, 55), (0.7, 75), (0.85, 90), (1.0, 100)],
}


def interp(x: float | None, points: list[tuple[float, float]]) -> float | None:
    """分段线性插值并截断到 0–100；x 为 None 返回 None。"""
    if x is None:
        return None
    pts = sorted(points)
    if x <= pts[0][0]:
        return float(max(0.0, min(100.0, pts[0][1])))
    if x >= pts[-1][0]:
        return float(max(0.0, min(100.0, pts[-1][1])))
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x0 <= x <= x1:
            if x1 == x0:
                return float(y1)
            return float(max(0.0, min(100.0, y0 + (y1 - y0) * (x - x0) / (x1 - x0))))
    return None


def _r1(v: float | None) -> float | None:
    return None if v is None else round(v, 1)


def _fmt_km(v):
    return "—" if v is None else f"{v:g} km"


def score_athlete(r: dict) -> dict:
    """对单个运动员的统计 dict 打分（r 由 report_running.compute_report 生成）。

    需要的字段（缺失用 None）：n, weeks, span_weeks, wk_avg, max_dist, long,
    hard_pace_med, pace_best, eff_med, eff_n, cad_med, cad180, hard_pct。
    """
    n = int(r.get("n") or 0)
    weeks = int(r.get("weeks") or 0)
    span = int(r.get("span_weeks") or weeks or 0)
    axes: list[dict] = []

    # 1 跑量基础
    wk = r.get("wk_avg")
    v_score = interp(wk, ANCHORS["volume"]) if wk is not None else None
    axes.append({"key": "volume", "name": "跑量基础", "score": _r1(v_score),
                 "raw": f"周均 {wk:g} km" if wk is not None else "—", "basis": "周均跑量（总 km ÷ 有活跃打卡的自然周数）"})

    # 2 长距离耐力
    longest, lc = r.get("max_dist"), r.get("long")
    if longest is not None:
        s = 0.6 * interp(longest, ANCHORS["longest"]) + 0.4 * interp(lc or 0, ANCHORS["long_count"])
        raw = f"最长 {longest:g} km · ≥20km {lc or 0} 次"
        basis = "最长单次 60% + ≥20km 次数 40%"
    else:
        s, raw, basis = None, "无可解析距离", "标题行未写距离，无法评分"
    axes.append({"key": "endurance", "name": "长距离耐力", "score": _r1(s), "raw": raw, "basis": basis})

    # 3 速度能力
    if r.get("hard_pace_med") is not None:
        s = interp(r["hard_pace_med"], ANCHORS["speed"])
        sec = int(round(r["hard_pace_med"]))
        raw, basis = f"强度课配速中位 {sec // 60}'{sec % 60:02d}\"", "间歇/节奏/比赛/步幅专项课的配速中位"
    elif r.get("pace_best") is not None:
        s = interp(r["pace_best"], ANCHORS["speed"])
        sec = int(round(r["pace_best"]))
        raw, basis = f"最快单次配速 {sec // 60}'{sec % 60:02d}\"", "无强度课记录，退回最快单次平均配速（可能偏高估）"
    else:
        s, raw, basis = None, "无配速数据", "没有可解析配速的打卡"
    axes.append({"key": "speed", "name": "速度能力", "score": _r1(s), "raw": raw, "basis": basis})

    # 4 有氧效率
    eff = r.get("eff_med")
    if eff is not None and (r.get("eff_n") or 0) >= 3:
        s = interp(eff, ANCHORS["efficiency"])
        axes.append({"key": "efficiency", "name": "有氧效率", "score": _r1(s),
                     "raw": f"EF 中位 {eff:.4f}（n={r['eff_n']}）",
                     "basis": "轻松课（有氧/恢复/慢跑/常态）EF = 速度(m/s) ÷ 心率，取中位；n≥3"})
    else:
        axes.append({"key": "efficiency", "name": "有氧效率", "score": None,
                     "raw": f"有效样本 {r.get('eff_n') or 0} 条", "basis": "需要 ≥3 条同时含配速与心率的轻松课"})

    # 5 跑步技术（步频）
    if r.get("cad_med") is not None:
        med = interp(r["cad_med"], ANCHORS["cadence"])
        share = interp(r.get("cad180"), ANCHORS["cadence_share"]) if r.get("cad180") is not None else None
        s = 0.7 * med + 0.3 * share if share is not None else med
        axes.append({"key": "technique", "name": "跑步技术", "score": _r1(s),
                     "raw": f"步频中位 {r['cad_med']} spm · ≥180 占 {r.get('cad180')}%",
                     "basis": "步频中位 70% + ≥180 占比 30%"})
    else:
        axes.append({"key": "technique", "name": "跑步技术", "score": None, "raw": "无步频数据",
                     "basis": "打卡未填步频"})

    # 6 训练结构
    hp = r.get("hard_pct") or 0
    h_score = interp(hp, ANCHORS["hard_pct"])
    l_score = interp(lc or 0, ANCHORS["long_freq"])
    s = 0.6 * h_score + 0.4 * l_score
    axes.append({"key": "structure", "name": "训练结构", "score": _r1(s),
                 "raw": f"强度课 {hp}% · 长距离 {lc or 0} 次",
                 "basis": "强度课占比（15–25% 最优区）60% + 长距离/≥20km 次数 40%"})

    # 7 训练稳定性
    freq = (n / weeks) if weeks else None
    pers = (weeks / span) if span else None
    s = None
    if freq is not None and pers is not None:
        s = 0.5 * interp(freq, ANCHORS["freq"]) + 0.5 * interp(pers, ANCHORS["persistence"])
    axes.append({"key": "consistency", "name": "训练稳定性", "score": _r1(s),
                 "raw": f"{freq:.1f} 次/周 · 活跃 {weeks}/{span} 周" if freq is not None else "—",
                 "basis": "出勤频率 50% + 活跃周持续性 50%"})

    # 综合分：有记录就分析（n>=1 且有可用维度），样本量只影响等级/可信度提示
    avail = [(a["key"], a["score"]) for a in axes if a["score"] is not None]
    wsum = sum(WEIGHTS[k] for k, _ in avail)
    composite = None
    if n >= 1 and avail and wsum >= 0.6:
        composite = round(sum(WEIGHTS[k] * sc for k, sc in avail) / wsum, 1)
    if n >= MIN_FULL:
        level = "完整"
    elif n >= MIN_PARTIAL:
        level = "参考"
    else:
        level = "样本少"
    missing = [a["name"] for a in axes if a["score"] is None]
    return {"rubric_version": RUBRIC_VERSION, "axes": axes, "composite": composite, "level": level,
            "available_weight": round(wsum, 2), "missing": missing, "n": n}
