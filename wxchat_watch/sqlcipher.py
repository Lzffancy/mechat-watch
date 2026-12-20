"""SQLCipher 4 页级解密（微信 4.x 本地库格式），独立实现、无第三方仓库依赖。

页布局：
  page 1: [ salt 16 ][ ciphertext 4000 ][ IV 16 ][ HMAC 64 ] = 4096
  others: [ ciphertext 4016            ][ IV 16 ][ HMAC 64 ] = 4096

参数（对 4.1.x / 4.2.x 实测成立）：
  AES-256-CBC；PBKDF2-HMAC-SHA512 256000 轮派生 dek；mac_key = PBKDF2(dek, salt^0x3A, 2 轮)；
  HMAC-SHA512 覆盖 ciphertext || IV || LE32(page_no)，encrypt-then-MAC。
"""

from __future__ import annotations

import hmac as _hmac
import struct
from dataclasses import dataclass

from Crypto.Cipher import AES
from Crypto.Hash import SHA512
from Crypto.Protocol.KDF import PBKDF2

PAGE_SIZE = 4096
SALT_SIZE = 16
KEY_SIZE = 32
IV_SIZE = 16
HMAC_SIZE = 64
RESERVE = IV_SIZE + HMAC_SIZE          # 80
KDF_ITER = 256_000
MAC_KDF_ITER = 2
MAC_SALT_XOR = 0x3A

SQLITE_HEADER = b"SQLite format 3\x00"
_MAC_OFFSET = PAGE_SIZE - RESERVE + IV_SIZE   # 4032
_IV_OFFSET = _MAC_OFFSET - IV_SIZE            # 4016


class DecryptError(Exception):
    pass


@dataclass(frozen=True)
class Keys:
    dek: bytes
    mac_key: bytes
    salt: bytes


def load_salt(db_path: str) -> bytes:
    with open(db_path, "rb") as f:
        salt = f.read(SALT_SIZE)
    if len(salt) != SALT_SIZE:
        raise DecryptError(f"文件不足 {SALT_SIZE} 字节: {db_path}")
    return salt


def xor_passphrase(passphrase: bytes, xor_key: bytes | None) -> bytes:
    if xor_key is None:
        return passphrase
    if len(passphrase) != KEY_SIZE or len(xor_key) != KEY_SIZE:
        raise DecryptError("passphrase / xor_key 长度必须为 32 字节")
    return bytes(a ^ b for a, b in zip(passphrase, xor_key))


def derive_keys(passphrase: bytes, salt: bytes, xor_key: bytes | None = None) -> Keys:
    raw = xor_passphrase(passphrase, xor_key)
    dek = PBKDF2(raw, salt, dkLen=KEY_SIZE, count=KDF_ITER, hmac_hash_module=SHA512)
    mac_salt = bytes(b ^ MAC_SALT_XOR for b in salt)
    mac_key = PBKDF2(dek, mac_salt, dkLen=KEY_SIZE, count=MAC_KDF_ITER, hmac_hash_module=SHA512)
    return Keys(dek=dek, mac_key=mac_key, salt=salt)


def page_span(page_no: int) -> tuple[int, int]:
    if page_no == 1:
        return SALT_SIZE, PAGE_SIZE - SALT_SIZE - RESERVE
    return 0, PAGE_SIZE - RESERVE


def _page_mac(keys: Keys, page: bytes, page_no: int) -> bytes:
    start, _ = page_span(page_no)
    mac = _hmac.new(keys.mac_key, page[start:_MAC_OFFSET], SHA512)
    mac.update(struct.pack("<I", page_no))
    return mac.digest()


def verify_page(page: bytes, keys: Keys, page_no: int) -> None:
    if len(page) != PAGE_SIZE:
        raise DecryptError(f"page {page_no} 长度 {len(page)} != {PAGE_SIZE}")
    expected = _page_mac(keys, page, page_no)
    actual = page[_MAC_OFFSET:_MAC_OFFSET + HMAC_SIZE]
    if not _hmac.compare_digest(expected, actual):
        raise DecryptError(f"page {page_no} HMAC 校验失败：密钥错，或该库不是 4.x 格式")


def decrypt_page(page: bytes, keys: Keys, page_no: int) -> bytes:
    verify_page(page, keys, page_no)
    start, ct_len = page_span(page_no)
    iv = page[_IV_OFFSET:_MAC_OFFSET]
    plain = AES.new(keys.dek, AES.MODE_CBC, iv).decrypt(page[start:start + ct_len])
    if page_no == 1:
        if plain[:2] != b"\x10\x00":  # page size 标记 4096
            raise DecryptError("page 1 结构自检失败：page size 标记不是 1000")
        return SQLITE_HEADER + plain + b"\x00" * RESERVE
    return plain + b"\x00" * RESERVE


def check_page1(page: bytes, passphrase: bytes, xor_key: bytes | None = None) -> Keys | None:
    """用 page-1 HMAC 快速校验候选密钥，通过返回派生好的 Keys。"""
    if len(page) < PAGE_SIZE:
        return None
    page = page[:PAGE_SIZE]
    try:
        keys = derive_keys(passphrase, page[:SALT_SIZE], xor_key)
        verify_page(page, keys, 1)
    except (DecryptError, ValueError):
        return None
    return keys
