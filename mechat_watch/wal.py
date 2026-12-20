"""SQLite WAL 合并：把已提交的 WAL 帧并回加密主库字节，再整体解密。

思路与 wcda 的 sqlite_wal.merge_wal_snapshot 一致：
- WAL header 32 字节；帧 = 24 字节帧头 + page_size 字节（加密页）
- 帧头前 8 字节参与 SQLite 累积校验；salt(header[16:24]) 不匹配的帧属于旧 WAL 世代，遇则停
- db_size != 0 的帧表示一次提交；只把最后一次提交覆盖的页并入，并按 db_size 截断/扩展
- verify_page(page, pgno) 校验 SQLCipher 页 HMAC；校验失败抛错，不静默
"""

from __future__ import annotations

import struct
from collections.abc import Callable


def _checksum(data: bytes, endian: str, state: tuple[int, int] = (0, 0)) -> tuple[int, int]:
    a, b = state
    for x, y in struct.iter_unpack(endian + "II", data):
        a = (a + x + b) & 0xFFFFFFFF
        b = (b + y + a) & 0xFFFFFFFF
    return a, b


def merge_wal_snapshot(
    database: bytes,
    wal: bytes,
    page_size: int,
    *,
    verify_page: Callable[[bytes, int], bool] | None = None,
) -> tuple[bytes, dict]:
    """把 WAL 中已提交的页合并进主库字节。

    返回 (merged_db_bytes, info)。info: wal_bytes / committed_frames / applied_pages /
    ignored_tail_bytes / database_pages。
    """
    info = {"wal_bytes": len(wal), "committed_frames": 0, "applied_pages": 0, "ignored_tail_bytes": 0,
            "database_pages": len(database) // page_size}
    if not wal:
        return database, info
    if len(wal) < 32:
        raise ValueError("WAL 文件头不完整")
    magic, version, wal_page_size = struct.unpack(">III", wal[:12])
    if magic not in (0x377F0682, 0x377F0683) or version != 3007000:
        raise ValueError("WAL 文件头或版本无效")
    if wal_page_size != page_size or len(database) % page_size:
        raise ValueError("WAL 与数据库页大小不匹配，或主库页不完整")
    endian = "<" if magic == 0x377F0682 else ">"
    state = _checksum(wal[:24], endian)
    if state != struct.unpack(">II", wal[24:32]):
        raise ValueError("WAL 文件头校验失败")
    salt = wal[16:24]
    frame_size = 24 + page_size
    pending: dict[int, bytes] = {}
    committed: dict[int, bytes] = {}
    base_pages = len(database) // page_size
    size = base_pages
    commit_end = 32

    for offset in range(32, len(wal) - frame_size + 1, frame_size):
        header = wal[offset:offset + 24]
        if header[8:16] != salt:
            break  # WAL 重置后的旧帧 / 预分配的零尾巴
        pgno, db_size = struct.unpack(">II", header[:8])
        if pgno == 0 or pgno > 0xFFFFFFFE:
            raise ValueError("WAL 页号无效")
        page = wal[offset + 24:offset + frame_size]
        state = _checksum(page, endian, _checksum(header[:8], endian, state))
        if state != struct.unpack(">II", header[16:24]):
            raise ValueError("WAL 帧校验失败（快照期间文件被改写）")
        pending[pgno] = page
        if db_size:
            committed.update(pending)
            pending.clear()
            base_pages = min(base_pages, db_size)
            committed = {n: p for n, p in committed.items() if n <= db_size}
            size = db_size
            commit_end = offset + frame_size
            info["committed_frames"] = (commit_end - 32) // frame_size

    info.update(applied_pages=len(committed), ignored_tail_bytes=len(wal) - commit_end, database_pages=size)
    if not info["committed_frames"]:
        return database, info

    output = bytearray(database[:base_pages * page_size])
    output.extend(b"\0" * (size * page_size - len(output)))
    for pgno, page in committed.items():
        if verify_page is not None and not verify_page(page, pgno):
            raise ValueError(f"WAL 第 {pgno} 页 HMAC 校验失败")
        output[(pgno - 1) * page_size:pgno * page_size] = page
    return bytes(output), info
