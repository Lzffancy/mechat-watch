"""冷拷 db+wal → 合并 WAL → 页级解密到临时明文目录。只读源文件，不修改原库。"""

from __future__ import annotations

import hashlib
import hmac
import os
import shutil
import struct
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from .sqlcipher import (
    IV_SIZE,
    PAGE_SIZE,
    RESERVE,
    SALT_SIZE,
    check_page1,
    decrypt_page,
    derive_keys,
)

from .config import WatchConfig
from .wal import merge_wal_snapshot


@dataclass
class DbDecryptInfo:
    rel: str
    plain: str
    bytes: int = 0
    pages: int = 0
    wal_bytes: int = 0
    wal_committed: int = 0
    wal_applied: int = 0
    wal_skipped: bool = False
    error: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


def find_account_dir(data_root: str | os.PathLike, account: str | None = None) -> Path:
    root = Path(data_root)
    if account:
        cand = root / account
        if (cand / "db_storage").is_dir():
            return cand
        raise FileNotFoundError(f"找不到账号目录: {cand}")
    cands = [d for d in root.iterdir() if d.is_dir() and (d / "db_storage").is_dir()] if root.is_dir() else []
    if not cands:
        raise FileNotFoundError(f"{root} 下没有包含 db_storage 的账号目录")
    # 多账号：取 db_storage 最近修改的
    cands.sort(key=lambda d: (d / "db_storage").stat().st_mtime, reverse=True)
    return cands[0]


def _page_mac(mac_key: bytes, page: bytes, pgno: int) -> bytes:
    start = SALT_SIZE if pgno == 1 else 0
    mac = hmac.new(mac_key, page[start:PAGE_SIZE - RESERVE + IV_SIZE], hashlib.sha512)
    mac.update(struct.pack("<I", pgno))
    return mac.digest()


def _decrypt_pages(data: bytes, keys) -> bytes:
    n = len(data) // PAGE_SIZE
    out = bytearray()
    for pgno in range(1, n + 1):
        out += decrypt_page(data[(pgno - 1) * PAGE_SIZE:pgno * PAGE_SIZE], keys, pgno)
    return bytes(out)


def _snapshot_one(src: Path, snap_dir: Path, key: bytes, max_try: int = 3) -> tuple[bytes, dict, object]:
    """复制三件套并合并 WAL。返回 (merged_db_bytes, wal_info, keys)。WAL 快照不一致时重试。"""
    head = src.read_bytes()[:PAGE_SIZE] if src.stat().st_size >= PAGE_SIZE else b""
    if len(head) < PAGE_SIZE or check_page1(head, key) is None:
        raise PermissionError(f"密钥校验失败: {src.name}（密钥错或微信升级后参数变化，需要重新取 key）")
    keys = derive_keys(key, head[:SALT_SIZE])

    last_err: Exception | None = None
    for attempt in range(max_try):
        db_copy = snap_dir / src.name
        wal_src = Path(str(src) + "-wal")
        wal_copy = snap_dir / (src.name + "-wal")
        shutil.copy2(src, db_copy)
        if wal_src.is_file():
            shutil.copy2(wal_src, wal_copy)
        db_bytes = db_copy.read_bytes()
        wal_bytes = wal_copy.read_bytes() if wal_copy.is_file() else b""
        try:
            merged, info = merge_wal_snapshot(
                db_bytes, wal_bytes, PAGE_SIZE,
                verify_page=lambda page, pgno: hmac.compare_digest(
                    page[-64:], _page_mac(keys.mac_key, page, pgno)),
            )
            # 注意：database_pages 只能在校验/解密之后写回明文 header[28:32]；
            # 在密文页上改字节会破坏 page-1 的 HMAC。
            info["wal_bytes"] = len(wal_bytes)
            return merged, info, keys
        except ValueError as exc:  # 快照期间被改写，重试
            last_err = exc
            time.sleep(0.35 * (attempt + 1))
    # 三次都失败：退回主库（丢弃 WAL），显式标记
    db_bytes = (snap_dir / src.name).read_bytes()
    info = {"wal_bytes": 0, "committed_frames": 0, "applied_pages": 0, "ignored_tail_bytes": 0,
            "database_pages": len(db_bytes) // PAGE_SIZE, "wal_error": str(last_err)}
    return db_bytes, info, keys


def snapshot_and_decrypt(cfg: WatchConfig, key: bytes | None = None,
                         db_rels: list[str] | None = None) -> tuple[Path, list[DbDecryptInfo]]:
    """解密配置中的库到临时明文目录。返回 (plain_dir, infos)；调用方负责删除 plain_dir。"""
    key = key or _load_key(cfg)
    account_dir = find_account_dir(cfg.data_root, cfg.account)
    db_root = account_dir / "db_storage"
    rels = db_rels or cfg.message_dbs

    cfg.state_db.parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="sync_", dir=str(cfg.state_db.parent)))
    snap_dir = work / "snap"
    plain_dir = work / "plain"
    snap_dir.mkdir()
    plain_dir.mkdir()
    infos: list[DbDecryptInfo] = []
    try:
        for rel in rels:
            src = db_root / rel
            name = Path(rel).name
            if not src.is_file():
                continue
            merged, wal_info, keys = _snapshot_one(src, snap_dir, key)
            plain = _decrypt_pages(merged, keys)
            if plain[:16] != b"SQLite format 3\x00":
                raise RuntimeError(f"{name} 解密结果不是 SQLite 文件")
            if wal_info.get("committed_frames"):
                # 明文 header 的 28..32 字节是数据库页数：WAL 合并后按提交值修正
                pb = bytearray(plain)
                pb[28:32] = int(wal_info["database_pages"]).to_bytes(4, "big")
                plain = bytes(pb)
            dst = plain_dir / name
            dst.write_bytes(plain)
            infos.append(DbDecryptInfo(
                rel=rel, plain=str(dst), bytes=len(plain), pages=len(plain) // PAGE_SIZE,
                wal_bytes=int(wal_info.get("wal_bytes", 0)),
                wal_committed=int(wal_info.get("committed_frames", 0)),
                wal_applied=int(wal_info.get("applied_pages", 0)),
                wal_skipped=bool(wal_info.get("wal_error")),
                error=wal_info.get("wal_error"),
            ))
    except Exception:
        shutil.rmtree(work, ignore_errors=True)
        raise
    return plain_dir, infos


def _load_key(cfg: WatchConfig) -> bytes:
    from .keystore import load_key
    return load_key(cfg.key_file)
