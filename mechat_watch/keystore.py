"""密钥缓存：Windows DPAPI 加密落盘（只允许当前用户解密），环境变量可覆盖。

用法：
    python -m mechat_watch key set --hex <64位hex>      # 校验通过后加密保存
    python -m mechat_watch key status                    # 检查是否存在 + 校验
环境变量 MECHAT_DB_KEY 优先于缓存文件（适合临时/CI 场景，不落盘）。
"""

from __future__ import annotations

import base64
import ctypes
import os
import sys
from ctypes import wintypes
from pathlib import Path

from .sqlcipher import check_page1

ENV_KEY = "MECHAT_DB_KEY"
CRYPTPROTECT_UI_FORBIDDEN = 0x01


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi(protect: bool, data: bytes) -> bytes:
    if os.name != "nt":
        raise RuntimeError("DPAPI 仅支持 Windows；其他平台请用环境变量 MECHAT_DB_KEY")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    buf = ctypes.create_string_buffer(data, len(data))
    blob_in = _DataBlob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = _DataBlob()
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    if protect:
        ok = fn(ctypes.byref(blob_in), None, None, None, None, CRYPTPROTECT_UI_FORBIDDEN,
                ctypes.byref(blob_out))
    else:
        ok = fn(ctypes.byref(blob_in), None, None, None, None, CRYPTPROTECT_UI_FORBIDDEN,
                ctypes.byref(blob_out))
    if not ok:
        raise OSError(f"DPAPI {'protect' if protect else 'unprotect'} 失败: {ctypes.get_last_error()}")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def parse_key_text(text: str) -> bytes:
    """接受 64 位 hex（可带空格/0x）或 32 字节原始文本。"""
    t = (text or "").strip().strip("'\"")
    if t.lower().startswith("0x"):
        t = t[2:]
    compact = "".join(t.split())
    try:
        raw = bytes.fromhex(compact)
        if len(raw) == 32:
            return raw
    except ValueError:
        pass
    raw = t.encode("utf-8", "surrogateescape")
    if len(raw) != 32:
        raise ValueError(f"密钥长度应为 32 字节：hex 解析失败且原始长度 {len(raw)}")
    return raw


def verify_key(key: bytes, db_path: str | os.PathLike) -> bool:
    """用任意一个加密库的 page-1 HMAC 校验密钥。"""
    try:
        with open(db_path, "rb") as f:
            head = f.read(4096)
    except OSError:
        return False
    return len(head) == 4096 and check_page1(head, key) is not None


def save_key(key: bytes, key_file: str | os.PathLike) -> Path:
    p = Path(key_file)
    p.parent.mkdir(parents=True, exist_ok=True)
    blob = _dpapi(True, key)
    p.write_text(base64.b64encode(blob).decode("ascii"), encoding="ascii")
    return p


def load_key(key_file: str | os.PathLike) -> bytes:
    env = os.environ.get(ENV_KEY)
    if env:
        return parse_key_text(env)
    p = Path(key_file)
    if not p.is_file():
        raise FileNotFoundError(
            f"找不到密钥缓存 {p}；先执行 key set，或设置环境变量 {ENV_KEY}"
        )
    blob = base64.b64decode(p.read_text(encoding="ascii").strip())
    key = _dpapi(False, blob)
    if len(key) != 32:
        raise ValueError(f"密钥缓存内容异常：解出 {len(key)} 字节，应为 32")
    return key


def probe_db(account_dir: str | os.PathLike) -> str:
    """挑一个用于校验密钥的库（优先 contact.db / 小库）。"""
    root = Path(account_dir) / "db_storage"
    for rel in ("contact/contact.db", "session/session.db", "message/message_0.db"):
        p = root / rel
        if p.is_file() and p.stat().st_size >= 4096:
            return str(p)
    for p in sorted(root.rglob("*.db")):
        if p.stat().st_size >= 4096:
            return str(p)
    raise FileNotFoundError(f"{root} 下没有可用的 .db 用于校验")


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - 便捷入口
    argv = sys.argv[1:] if argv is None else argv
    print("请使用: python -m mechat_watch key <set|status> ...")
    return 2
