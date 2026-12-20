"""微信消息类型映射与内容解压/解码小工具。"""

from __future__ import annotations

TYPE_MAP = {
    1: "text", 3: "image", 34: "voice", 37: "friend_request", 42: "card",
    43: "video", 47: "sticker", 48: "location", 49: "app", 50: "call",
    51: "status", 10000: "system", 10002: "recall",
}

# local_type 是 64 位复合值：高 32 位 sub_type，低 32 位主类型（如 (57<<32)|49 = 引用）
APP_SUB = {
    5: "link", 6: "file", 19: "merged_forward", 33: "miniprogram",
    36: "miniprogram", 40: "channels", 51: "channels_live", 57: "quote",
    62: "channels_video", 63: "channels_video", 74: "file", 87: "group_announce",
    2000: "transfer", 2001: "redpacket",
}

ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"


class _BytesReader:
    def __init__(self, data: bytes):
        self._data = data
        self._pos = 0

    def read(self, size: int = -1) -> bytes:
        if size < 0:
            size = len(self._data) - self._pos
        chunk = self._data[self._pos:self._pos + size]
        self._pos += len(chunk)
        return chunk


def type_label(local_type: int) -> str:
    base = local_type & 0xFFFFFFFF
    sub = local_type >> 32
    name = TYPE_MAP.get(base, f"type_{base}")
    if sub:
        return f"{name}:{APP_SUB.get(sub, sub)}"
    return name


def maybe_zstd(raw: bytes, ctype: int) -> bytes:
    """WCDB_CT_message_content == 4 或魔数命中则 zstd 解压；失败原样返回。"""
    if not raw:
        return raw
    if ctype != 4 and not raw.startswith(ZSTD_MAGIC):
        return raw
    try:
        import zstandard
        return zstandard.ZstdDecompressor().decompress(raw, max_output_size=16 << 20)
    except Exception:  # noqa: BLE001
        try:
            import zstandard
            return zstandard.ZstdDecompressor().stream_reader(_BytesReader(raw)).read()
        except Exception:  # noqa: BLE001
            return raw


def text_of(v) -> str:
    """text_factory=bytes 下把 bytes 统一转回 str。"""
    if isinstance(v, (bytes, bytearray)):
        return bytes(v).decode("utf-8", "replace")
    return v or ""
