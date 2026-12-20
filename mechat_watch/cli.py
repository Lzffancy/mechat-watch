"""命令行入口：python -m mechat_watch <command>

命令：
  key set|status       密钥校验与 DPAPI 缓存
  sync                 一次同步（默认增量，--full 全量重扫）
  report               生成跑步分析 HTML 报告
  run                  常驻循环，每 --interval 秒 sync 一次
  schedule             生成每日同步的 .cmd 与 schtasks 注册命令（不自动执行）
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from . import __version__
from .config import load_config
from .keystore import load_key, parse_key_text, probe_db, save_key, verify_key
from .snapshot import find_account_dir
from .sync import run_sync


def _print(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def cmd_key(args) -> int:
    cfg = load_config(args.config)
    if args.key_cmd == "grab":
        from .keygrab import grab_key
        def log(msg: str) -> None:
            print(msg, file=sys.stderr, flush=True)
        info = grab_key(cfg, method=args.method, exe=args.exe, restart=not args.no_restart,
                        click=not args.no_click, wait=args.wait, log=log)
        _print(info)
        return 0
    account_dir = find_account_dir(cfg.data_root, cfg.account)
    db = probe_db(account_dir)
    if args.key_cmd == "set":
        text = args.hex or os.environ.get("MECHAT_DB_KEY")
        if not text:
            print("从标准输入粘贴 64 位 hex 密钥（Ctrl+Z 回车结束）：", file=sys.stderr)
            text = sys.stdin.read()
        key = parse_key_text(text)
        if not verify_key(key, db):
            print(f"密钥校验失败（page-1 HMAC 不通过）: {db}", file=sys.stderr)
            return 2
        path = save_key(key, cfg.key_file)
        print(f"密钥校验通过（{Path(db).name}），已用 DPAPI 加密保存到 {path}")
        return 0
    # status
    try:
        key = load_key(cfg.key_file)
    except Exception as exc:  # noqa: BLE001
        print(f"读取密钥失败: {exc}", file=sys.stderr)
        return 1
    ok = verify_key(key, db)
    _print({"key_file": str(cfg.key_file), "source": "env" if os.environ.get("MECHAT_DB_KEY") else "dpapi",
            "verify_ok": ok, "probe_db": Path(db).name})
    return 0 if ok else 2


def cmd_sync(args) -> int:
    cfg = load_config(args.config)
    summary = run_sync(cfg, full=args.full, target_ids=args.target or None)
    _print(summary)
    return 0 if summary.get("ok") else 1


def cmd_report(args) -> int:
    from .report_running import build_report
    cfg = load_config(args.config)
    target_id = (args.target or [cfg.targets[0].id])[0]
    out = Path(args.out) if args.out else (cfg.base_dir / "reports" / "跑步分析报告.html")
    info = build_report(cfg.state_db, target_id, out, title=args.title, markdown=args.markdown, coach_name=cfg.coach_name)
    _print(info)
    return 0


def cmd_run(args) -> int:
    cfg = load_config(args.config)
    while True:
        try:
            summary = run_sync(cfg, full=False, target_ids=args.target or None)
            print(time.strftime("%Y-%m-%d %H:%M:%S"), "sync ok", json.dumps(
                [{"target": t["target_id"], "mode": t["mode"], "inserted": t["inserted"], "updated": t["updated"],
                  "db_total": t["db_total"]} for t in summary["targets"]], ensure_ascii=False), flush=True)
        except Exception as exc:  # noqa: BLE001
            print(time.strftime("%Y-%m-%d %H:%M:%S"), "sync FAILED:", type(exc).__name__, exc, flush=True)
            if args.once_fail:
                return 1
        if args.loop_count and args.loop_count > 0:
            args.loop_count -= 1
            if args.loop_count == 0:
                return 0
        time.sleep(max(30, int(args.interval)))


def cmd_schedule(args) -> int:
    cfg = load_config(args.config)
    cfg.state_db.parent.mkdir(parents=True, exist_ok=True)
    logs = cfg.state_db.parent / "logs"
    logs.mkdir(exist_ok=True)
    cmd_path = cfg.state_db.parent / "sync_daily.cmd"
    py = sys.executable
    pkg_root = Path(__file__).resolve().parent.parent  # 含 mechat_watch 的目录（mechat/）
    cmd_path.write_text(
        "@echo off\r\n"
        f'chcp 65001 >nul\r\n'
        f'cd /d "{pkg_root}"\r\n'
        f'"{py}" -m mechat_watch sync --config "{cfg.config_path}" >> "{logs / "sync.log"}" 2>&1\r\n',
        encoding="utf-8", errors="ignore",
    )
    task = "mechat_watch_daily"
    create = (f'schtasks /Create /TN "{task}" /SC DAILY /ST {args.time} '
              f'/TR "\\"{cmd_path}\\"" /F')
    _print({
        "cmd_file": str(cmd_path),
        "log_file": str(logs / "sync.log"),
        "schtasks_create": create,
        "note": "以当前用户运行 schtasks 注册每日任务；也可改用 WorkBuddy 定时任务或 run --loop 常驻。",
    })
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m mechat_watch", description="微信群打卡增量抓取与跑步分析")
    ap.add_argument("--version", action="version", version=f"mechat_watch {__version__}")
    ap.add_argument("--config", default=None, help="配置文件路径（默认 env MECHAT_WATCH_CONFIG 或 ./watch_config.toml）")
    sub = ap.add_subparsers(dest="command", required=True)

    k = sub.add_parser("key", help="密钥：set 手动写入 / status 检查 / grab 自动获取")
    k.add_argument("key_cmd", choices=["set", "status", "grab"])
    k.add_argument("--hex", help="set：64 位 hex 密钥（不传则读环境变量 MECHAT_DB_KEY 或 stdin）")
    k.add_argument("--method", choices=["auto", "scan", "hook"], default="auto",
                   help="grab：auto=先只读扫描再 hook（默认）；scan=仅只读指针扫描(4.1.x)；hook=启动期短时 hook(4.1.10.31+/4.2.x)")
    k.add_argument("--no-restart", action="store_true", help="grab --method hook：不重启微信（需你手动触发打开数据库）")
    k.add_argument("--no-click", action="store_true", help="grab --method hook：不自动点登录窗口的「进入微信」")
    k.add_argument("--wait", type=float, default=45.0, help="grab --method hook：等待捕获秒数（默认 45）")
    k.add_argument("--exe", help="grab：Weixin.exe 路径（默认自动定位）")
    k.set_defaults(func=cmd_key)

    s = sub.add_parser("sync", help="同步一次（默认增量）")
    s.add_argument("--full", action="store_true", help="忽略游标，全量重扫并 upsert")
    s.add_argument("--target", nargs="*", help="只同步指定 target id")
    s.set_defaults(func=cmd_sync)

    r = sub.add_parser("report", help="生成跑步分析报告 HTML")
    r.add_argument("--target", nargs="*", help="target id（默认第一个）")
    r.add_argument("-o", "--out", help="输出 HTML 路径")
    r.add_argument("--title", default=None, help="报告标题")
    r.add_argument("--markdown", action="store_true", help="同时为每位运动员输出一份 Markdown 档案卡")
    r.set_defaults(func=cmd_report)

    run = sub.add_parser("run", help="常驻循环同步（定时任务的替代）")
    run.add_argument("--interval", type=int, default=3600, help="间隔秒数，默认 3600")
    run.add_argument("--loop-count", type=int, default=0, help="跑 N 轮后退出（调试用，0=无限）")
    run.add_argument("--once-fail", action="store_true", help="首轮失败即退出")
    run.add_argument("--target", nargs="*")
    run.set_defaults(func=cmd_run)

    sc = sub.add_parser("schedule", help="生成每日同步脚本与 schtasks 命令")
    sc.add_argument("--time", default="08:30", help="每日执行时间 HH:MM")
    sc.set_defaults(func=cmd_schedule)
    return ap


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    # 允许 --config 写在子命令前后任意位置
    for i, tok in enumerate(argv):
        if tok == "--config" and i + 1 < len(argv):
            val = argv[i + 1]
            del argv[i:i + 2]
            argv = ["--config", val] + argv
            break
        if tok.startswith("--config="):
            val = tok.split("=", 1)[1]
            del argv[i]
            argv = ["--config", val] + argv
            break
    ap = build_parser()
    args = ap.parse_args(argv)
    try:
        return args.func(args)
    except Exception as exc:  # noqa: BLE001
        print(f"错误: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
