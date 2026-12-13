import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "dot_local", "libexec", "immich-api"))

import timeutil  # noqa: E402


class ParseDurationTest(unittest.TestCase):
    def test_units(self):
        self.assertEqual(timeutil.parse_duration("30m"), 1800)
        self.assertEqual(timeutil.parse_duration("12h"), 43200)
        self.assertEqual(timeutil.parse_duration("7d"), 604800)
        self.assertEqual(timeutil.parse_duration("45s"), 45)

    def test_bare_number_is_seconds(self):
        self.assertEqual(timeutil.parse_duration("3600"), 3600)

    def test_invalid(self):
        for bad in ("", "abc", "12x", "-5m", "0", "1.5h", "h"):
            with self.assertRaises(ValueError, msg=bad):
                timeutil.parse_duration(bad)


if __name__ == "__main__":
    unittest.main()
