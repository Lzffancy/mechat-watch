"""一次同步的编排：解密 → 解析目标 → 增量过滤 → 入库 → 更新游标 → 记录 sync_runs。"""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

from . import store
from .config import WatchConfig
from .fetch import load_contacts, read_target_messages, resolve_target
from .keystore import load_key
from .snapshot import snapshot_and_decrypt


def _remove_tree(path: Path, tries: int = 3) -> None:
    """Windows 上偶发文件句柄未释放，重试几次删除临时明文目录。"""
    for i in range(tries):
        shutil.rmtree(path, ignore_errors=True)
        if not path.exists():
            return
        time.sleep(0.3 * (i + 1))


def _cleanup_stale_dirs(parent: Path, max_age_sec: int = 3600) -> None:
    """清理上次异常退出遗留的 sync_* 临时目录（只在超过 max_age 秒时删）。"""
    if not parent.is_dir():
        return
    now = time.time()
    for d in parent.glob("sync_*"):
        try:
            if d.is_dir() and now - d.stat().st_mtime > max_age_sec:
                _remove_tree(d)
        except OSError:
            continue


def run_sync(cfg: WatchConfig, *, full: bool = False, target_ids: list[str] | None = None) -> dict:
    """执行一次同步。默认增量：只把 cursor.last_ts - overlap 之后的消息交给 upsert。

    - 首次（无游标）或 full=True：全量读取并 upsert（幂等，不会重复）
    - 每次都全量解密目标库并读取目标表（单群几千~几万条，毫秒级），这样能捕获迟到的消息；
      “增量”体现在窗口过滤与幂等 upsert，不依赖 server_id 严格递增
    """
    started = time.time()
    key = load_key(cfg.key_file)
    con = store.connect(cfg.state_db)
    store.init_db(con)
    cfg.state_db.parent.mkdir(parents=True, exist_ok=True)
    _cleanup_stale_dirs(cfg.state_db.parent)
    plain_dir: Path | None = None
    summary: dict = {"mode": "full" if full else "incremental", "targets": [], "dbs": [], "seconds": 0.0,
                     "ok": False}
    try:
        plain_dir, infos = snapshot_and_decrypt(cfg, key=key)
        summary["dbs"] = [i.to_dict() for i in infos]
        contact_db = plain_dir / "contact.db"
        if not contact_db.is_file():
            raise FileNotFoundError("解密结果里没有 contact.db，检查配置 message_dbs 是否包含 contact/contact.db")
        contacts = load_contacts(contact_db)
        targets = [t for t in cfg.targets if not target_ids or t.id in target_ids]
        if not targets:
            raise ValueError("没有匹配的目标（配置 targets 或 --target 指定）")

        for tcfg in targets:
            target = resolve_target(contact_db, tcfg, contacts)
            messages = read_target_messages(plain_dir, target, contacts)
            cursor = store.get_cursor(con, target["target_id"])
            if full or cursor is None:
                window_msgs = messages
                mode = "full" if full else "initial"
                window_start = None
            else:
                cutoff = int(cursor["last_ts"]) - int(cfg.overlap_hours) * 3600
                window_msgs = [m for m in messages if m["ts"] >= cutoff]
                mode = "incremental"
                window_start = cutoff
            window_end = max((m["ts"] for m in messages), default=None)

            store.upsert_target(con, target)
            run_id = store.start_run(con, mode, target["target_id"], window_start, window_end)
            inserted, updated, unchanged = store.upsert_messages(con, target["target_id"], window_msgs)
            if messages:
                last_ts = max(m["ts"] for m in messages)
                last_time = max(messages, key=lambda m: m["ts"])["time"]
                store.set_cursor(con, target["target_id"], last_ts, last_time)
            store.finish_run(con, run_id, fetched=len(window_msgs), inserted=inserted, updated=updated,
                             unchanged=unchanged,
                             wal_json=json.dumps([i.to_dict() for i in infos], ensure_ascii=False))
            summary["targets"].append({
                "target_id": target["target_id"], "name": target["name"], "wxid": target["wxid"],
                "filter_wxid": target.get("filter_wxid"), "mode": mode,
                "target_total": len(messages), "fetched": len(window_msgs), "inserted": inserted,
                "updated": updated, "unchanged": unchanged,
                "db_total": store.message_count(con, target["target_id"]),
                "last_time": max((m["time"] for m in messages), default=""),
                "range": [min((m["time"] for m in messages), default=""), max((m["time"] for m in messages), default="")],
            })
        summary["ok"] = True
    except Exception as exc:  # noqa: BLE001
        summary["error"] = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        if plain_dir is not None:
            _remove_tree(plain_dir.parent)
        summary["seconds"] = round(time.time() - started, 2)
        con.close()
    return summary
