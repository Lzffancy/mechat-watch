"""运动员档案导出：每人一个 JSON + 全量 athletes.csv + 可选的 Markdown 卡片。

数据来源：report_running.compute_report() 产出的 runners 列表（含 ability 评分）。
档案是本地隐私数据，默认输出到 reports/athletes/（已被 .gitignore 排除）。
"""

from __future__ import annotations

import csv
import json
import os
import re
from pathlib import Path

from .ability import AXES, MIN_FULL, MIN_PARTIAL, RUBRIC_VERSION

SCHEMA = "mechat_watch.athlete_profile/v1"


def safe_filename(name: str) -> str:
    s = re.sub(r'[\\/:*?"<>|\s]+', "_", name).strip("._")
    return s or "athlete"


def _pace(sec) -> str:
    if not sec:
        return ""
    sec = int(round(sec))
    return f"{sec // 60}'{sec % 60:02d}\""


def profile_of(r: dict, report: dict) -> dict:
    """把 runner dict 整理成稳定 schema 的档案对象。"""
    ab = r["ability"]
    return {
        "schema": SCHEMA,
        "group": report.get("group"),
        "generated_at": report.get("generated_at"),
        "rubric_version": RUBRIC_VERSION,
        "name": r["name"],
        "wxid": r.get("wxid"),
        "level": ab["level"],
        "ranks": {
            "checkin": r.get("rank"), "km": r.get("rank_km"), "composite": r.get("rank_composite"),
            "pace": r.get("rank_pace_med"), "cadence": r.get("rank_cad_med"),
        },
        "sample": {
            "entries": r["n"], "weeks_active": r["weeks"], "span_weeks": r["span_weeks"],
            "first_date": r["first"], "last_date": r["last"], "data_counts": r.get("data_counts", {}),
        },
        "metrics": {
            "total_km": r["km"], "weekly_avg_km": r["wk_avg"], "avg_distance_km": r["avg_dist"],
            "max_distance_km": r["max_dist"], "best_week_km": r["best_wk"],
            "pace_median_sec": r["pace_med"], "pace_best_sec": r["pace_best"],
            "hard_pace_median_sec": r.get("hard_pace_med"),
            "hr_median": r["hr_med"], "hr_max": r["hr_max"],
            "cadence_median": r["cad_med"], "cadence_ge180_pct": r["cad180"],
            "stride_median_m": r.get("stride_med"), "ef_median": r.get("eff_med"), "ef_samples": r.get("eff_n"),
            "ef_trend_pct": r.get("eff_trend"),
            "hard_sessions": r["hard"], "hard_pct": r["hard_pct"], "easy_sessions": r["easy"],
            "long_sessions": r["long"], "races": r["races"],
        },
        "ability": {
            "composite": ab["composite"], "level": ab["level"], "available_weight": ab["available_weight"],
            "missing_axes": ab["missing"],
            "axes": [{"key": a["key"], "name": a["name"], "weight": w, "score": a["score"], "raw": a["raw"],
                      "basis": a["basis"]} for a, (_, _, w) in zip(ab["axes"], AXES)],
        },
        "tags": r["tags"],
        "evaluation": r["eval"],
        "monthly_km": {"months": report["months"]["labels"], "values": r["month_km"]},
        "training_types": [{"type": t, "count": n} for t, n in r["types"]],
        "longest_run": r.get("longest_run"),
        "coach": {"replies": r["coach_n"], "keywords": [{"word": k, "count": v} for k, v in r["coach_kw"]],
                  "samples": r.get("coach_samples", [])},
        "notes": ["能力分为打卡文本数据的锚点评分，非医学/教练结论；图片进阶指标尚未并入。",
                  f"有记录即出综合分与雷达图；有效打卡 ≥{MIN_FULL} 次为「完整」，{MIN_PARTIAL}–{MIN_FULL - 1} 次为「参考」，<{MIN_PARTIAL} 次为「样本少」——低样本分数仅供参考。"],
    }


def _markdown(p: dict) -> str:
    ab = p["ability"]
    lines = [f'# {p["name"]} · 跑步档案', "",
             f'- 等级：**{p["level"]}** · 能力综合分：**{ab["composite"] if ab["composite"] is not None else "—"}**'
             f'（rubric v{p["rubric_version"]}）',
             f'- 打卡 {p["sample"]["entries"]} 次 / 累计 {p["metrics"]["total_km"]:g} km'
             f'（{p["sample"]["first_date"]} ~ {p["sample"]["last_date"]}）',
             f'- 标签：{"、".join(p["tags"])}', "",
             "| 维度 | 得分 | 原始值 | 依据 |", "|---|---:|---|---|"]
    for a in ab["axes"]:
        lines.append(f'| {a["name"]} | {a["score"] if a["score"] is not None else "—"} | {a["raw"]} | {a["basis"]} |')
    lines += ["", f'**评估**：{p["evaluation"]}', ""]
    if p["coach"]["replies"]:
        lines.append(f'**教练点评**：{p["coach"]["replies"]} 条；关键词：'
                     + "、".join(f'{k["word"]}×{k["count"]}' for k in p["coach"]["keywords"]))
    return "\n".join(lines) + "\n"


CSV_COLS = ["打卡排名", "姓名", "等级", "能力综合分", "综合排名", "打卡次数", "总km", "周均km", "单次均距km", "最长单次km",
            "配速中位", "配速中位秒", "心率中位", "最大心率", "步频中位", "步频≥180占比", "有氧效率EF", "效率趋势%",
            "强度课次数", "强度课占比", "长距离次数", "比赛次数", "活跃周数", "首末跨周", "首次打卡", "最近打卡",
            "教练点评条数", "标签"] + [f'{name}分' for _, name, _ in AXES]


def export_profiles(report: dict, out_dir: str | os.PathLike, *, markdown: bool = False) -> dict:
    """写出 athletes.csv + athletes/<姓名>.json（+ 可选 .md）。返回统计信息。"""
    out = Path(out_dir)
    adir = out / "athletes"
    adir.mkdir(parents=True, exist_ok=True)
    runners = report["runners"]
    rows = []
    for r in runners:
        ab = r["ability"]
        score_by_key = {a["key"]: a["score"] for a in ab["axes"]}
        prof = profile_of(r, report)
        (adir / f'{safe_filename(r["name"])}.json').write_text(
            json.dumps(prof, ensure_ascii=False, indent=2), encoding="utf-8")
        if markdown:
            (adir / f'{safe_filename(r["name"])}.md').write_text(_markdown(prof), encoding="utf-8")
        rows.append({
            "打卡排名": r["rank"], "姓名": r["name"], "等级": ab["level"],
            "能力综合分": ab["composite"] if ab["composite"] is not None else "",
            "综合排名": r.get("rank_composite", ""),
            "打卡次数": r["n"], "总km": r["km"], "周均km": r["wk_avg"], "单次均距km": r["avg_dist"],
            "最长单次km": r["max_dist"], "配速中位": _pace(r["pace_med"]), "配速中位秒": r["pace_med"],
            "心率中位": r["hr_med"], "最大心率": r["hr_max"], "步频中位": r["cad_med"],
            "步频≥180占比": r["cad180"], "有氧效率EF": r.get("eff_med"), "效率趋势%": r.get("eff_trend"),
            "强度课次数": r["hard"], "强度课占比": r["hard_pct"], "长距离次数": r["long"], "比赛次数": r["races"],
            "活跃周数": r["weeks"], "首末跨周": r["span_weeks"], "首次打卡": r["first"], "最近打卡": r["last"],
            "教练点评条数": r["coach_n"], "标签": "、".join(r["tags"]),
            **{f"{name}分": score_by_key.get(key) for key, name, _ in AXES},
        })
    csv_path = out / "athletes.csv"
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CSV_COLS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    return {"csv": str(csv_path), "json_dir": str(adir), "profiles": len(rows),
            "with_composite": sum(1 for r in runners if r.get("composite") is not None)}
