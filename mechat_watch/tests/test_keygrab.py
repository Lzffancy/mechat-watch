import unittest

from mechat_watch.keygrab import DLL_KEY_RE, extract_internal_keys_from_dll, is_potential_key


class KeyGrabHelpersTest(unittest.TestCase):
    def test_extract_internal_keys_from_dll_bytes(self):
        k1, k2 = bytes(range(8)), bytes(range(8, 16))
        k3, k4 = bytes(range(16, 24)), bytes(range(24, 32))
        blob = (b"\x90" * 8 + b"\x48\xBA" + k1 + b"\x90\x90\x90" + b"\x48\xBA" + k2 +
                b"\x90" * 4 + b"\x48\xBA" + k3 + b"\x90" * 5 + b"\x48\xBA" + k4 + b"\x90" * 3 + b"\x48\x85\xC0" +
                b"\x90" * 16)
        keys = extract_internal_keys_from_dll(blob)
        self.assertEqual(keys, [k1 + k2 + k3 + k4])
        self.assertEqual(len(DLL_KEY_RE.findall(blob)), 1)

    def test_is_potential_key(self):
        self.assertTrue(is_potential_key(bytes(range(32))))
        self.assertFalse(is_potential_key(b"\x00" * 32))
        self.assertFalse(is_potential_key(b"a" * 32))          # 可打印字符太多
        self.assertFalse(is_potential_key(b"\x01" * 31 + b"\x02"))  # 相异字节太少


if __name__ == "__main__":
    unittest.main()
