import struct
import unittest

from wxchat_watch.wal import _checksum, merge_wal_snapshot


def build_wal(page_size: int, records: list[tuple[int, bytes, int]]) -> bytes:
    """records: [(pgno, page_bytes, db_size_after_commit)] → SQLite WAL 字节。"""
    magic, version = 0x377F0682, 3007000
    salt1, salt2 = 0x11223344, 0x55667788
    header = struct.pack(">IIIIII", magic, version, page_size, 0, salt1, salt2)
    c1, c2 = _checksum(header, "<")
    wal = bytearray(header + struct.pack(">II", c1, c2))
    state = (c1, c2)
    for pgno, page, db_size in records:
        assert len(page) == page_size
        fh = struct.pack(">IIII", pgno, db_size, salt1, salt2)
        state = _checksum(fh[:8], "<", state)  # SQLite 帧校验只覆盖页号+提交大小 8 字节
        state = _checksum(page, "<", state)
        wal += fh + struct.pack(">II", *state) + page
    return bytes(wal)


class WalMergeTest(unittest.TestCase):
    def setUp(self):
        self.ps = 512
        self.db = b"".join(bytes([i]) * self.ps for i in range(1, 3))  # 2 页: 0x01, 0x02

    def test_commit_applies_pages_and_extends(self):
        p2 = b"\xaa" * self.ps
        p3 = b"\xbb" * self.ps
        wal = build_wal(self.ps, [(2, p2, 0), (3, p3, 3)])
        merged, info = merge_wal_snapshot(self.db, wal, self.ps)
        self.assertEqual(info["committed_frames"], 2)
        self.assertEqual(info["database_pages"], 3)
        self.assertEqual(len(merged), 3 * self.ps)
        self.assertEqual(merged[0:self.ps], b"\x01" * self.ps)
        self.assertEqual(merged[self.ps:2 * self.ps], p2)
        self.assertEqual(merged[2 * self.ps:3 * self.ps], p3)

    def test_uncommitted_tail_ignored(self):
        p2 = b"\xaa" * self.ps
        p3 = b"\xcc" * self.ps
        wal = build_wal(self.ps, [(2, p2, 0)])  # 只有 pending，没有 commit
        merged, info = merge_wal_snapshot(self.db, wal, self.ps)
        self.assertEqual(info["committed_frames"], 0)
        self.assertEqual(merged, self.db)

    def test_commit_truncates(self):
        p1 = b"\xdd" * self.ps
        wal = build_wal(self.ps, [(1, p1, 1)])
        merged, info = merge_wal_snapshot(self.db, wal, self.ps)
        self.assertEqual(info["database_pages"], 1)
        self.assertEqual(merged, p1)

    def test_bad_checksum_raises(self):
        p2 = b"\xaa" * self.ps
        wal = bytearray(build_wal(self.ps, [(2, p2, 2)]))
        wal[32 + 24 + 10] ^= 0xFF  # 改坏页数据
        with self.assertRaises(ValueError):
            merge_wal_snapshot(self.db, bytes(wal), self.ps)

    def test_verify_callback_called(self):
        p2 = b"\xaa" * self.ps
        seen = []
        wal = build_wal(self.ps, [(2, p2, 2)])

        def verify(page, pgno):
            seen.append(pgno)
            return True

        merged, info = merge_wal_snapshot(self.db, wal, self.ps, verify_page=verify)
        self.assertEqual(seen, [2])
        self.assertEqual(merged[self.ps:2 * self.ps], p2)


if __name__ == "__main__":
    unittest.main()
