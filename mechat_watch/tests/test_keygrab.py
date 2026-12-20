import os
import sys
import unittest

from mechat_watch.keygrab import (DLL_KEY_RE, KEYHOOK_DIR, extract_internal_keys_from_dll, extract_wheel,
                                  is_potential_key, wheel_for_current_python)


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


class BundledWheelTest(unittest.TestCase):
    def test_wheel_matches_current_python(self):
        if os.name != "nt":
            self.skipTest("bundled wx_key wheel is Windows-only")
        wheel = wheel_for_current_python()
        if sys.version_info[:2] < (3, 11) or sys.version_info[:2] > (3, 14):
            self.skipTest("no bundled wheel for this Python version")
        self.assertIsNotNone(wheel)
        self.assertTrue(wheel.is_file())
        self.assertTrue(str(wheel).startswith(str(KEYHOOK_DIR)))

    def test_extract_wheel_contains_module(self):
        wheel = wheel_for_current_python()
        if os.name != "nt" or wheel is None:
            self.skipTest("no bundled wheel")
        base = extract_wheel(wheel)
        self.assertTrue((base / "wx_key" / "__init__.py").is_file())
        self.assertTrue(any(p.suffix.lower() == ".pyd" for p in (base / "wx_key").iterdir()))


if __name__ == "__main__":
    unittest.main()
