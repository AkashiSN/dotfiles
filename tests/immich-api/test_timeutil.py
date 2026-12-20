import datetime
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


class ParseShiftTest(unittest.TestCase):
    def test_forms(self):
        for text, want in (("+1h30m", 90), ("-90", -90), ("-2h", -120), ("+1h", 60), ("30m", 30),
                           ("-1h30m", -90), ("+90", 90), ("1d", 1440), ("0", 0)):
            self.assertEqual(timeutil.parse_shift(text), want, text)

    def test_invalid(self):
        for bad in ("", "+", "abc", "1x", "1.5h", "1h 30m", "--5"):
            with self.assertRaises(ValueError, msg=bad):
                timeutil.parse_shift(bad)


class ParseAwareTest(unittest.TestCase):
    def test_requires_offset(self):
        with self.assertRaises(ValueError):
            timeutil.parse_aware("2019-08-12T14:03:00")
        with self.assertRaises(ValueError):
            timeutil.parse_aware("garbage")

    def test_offset_and_z(self):
        a = timeutil.parse_aware("2019-08-12T14:03:00+09:00")
        b = timeutil.parse_aware("2019-08-12T05:03:00Z")
        self.assertEqual(a, b)
        self.assertEqual(timeutil.parse_aware("2019-08-12T05:03:00.123Z").microsecond, 123000)


class FormatTest(unittest.TestCase):
    def test_iso_jst(self):
        dt = datetime.datetime(2019, 8, 12, 5, 3, tzinfo=datetime.timezone.utc)
        self.assertEqual(timeutil.iso_jst(dt), "2019-08-12T14:03:00.000+09:00")

    def test_to_jst_str(self):
        dt = datetime.datetime(2019, 8, 12, 5, 3, tzinfo=datetime.timezone.utc)
        self.assertEqual(timeutil.to_jst_str(dt), "2019-08-12 14:03:00 JST")


if __name__ == "__main__":
    unittest.main()
