"""lib.py のテスト。実行: python3 -I -m unittest discover -s bootstrap/uv"""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from lib import console_scripts, normalize, top_level


def dist_info(site, name, version, scripts):
    d = os.path.join(site, f"{name.replace('-', '_')}-{version}.dist-info")
    os.makedirs(d)
    with open(os.path.join(d, "METADATA"), "w", encoding="utf-8") as f:
        f.write(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n")
    with open(os.path.join(d, "entry_points.txt"), "w", encoding="utf-8") as f:
        f.write("[console_scripts]\n" + "".join(f"{s} = {name}.cli:main\n" for s in scripts))


class LibTest(unittest.TestCase):
    def test_console_scripts_only_top_level(self):
        with tempfile.TemporaryDirectory() as site:
            dist_info(site, "graphifyy", "0.9.121", ["graphify", "graphify-mcp"])
            dist_info(site, "numpy", "2.5.5", ["f2py", "numpy-config"])
            self.assertEqual(console_scripts([site], "graphifyy"), ["graphify", "graphify-mcp"])

    def test_console_scripts_matches_normalized_name(self):
        with tempfile.TemporaryDirectory() as site:
            dist_info(site, "awslabs.aws-pricing-mcp-server", "1.1.2", ["awslabs.aws-pricing-mcp-server"])
            self.assertEqual(
                console_scripts([site], "awslabs-aws-pricing-mcp-server"), ["awslabs.aws-pricing-mcp-server"]
            )

    def test_console_scripts_missing_dist_is_error(self):
        with tempfile.TemporaryDirectory() as site, self.assertRaises(LookupError):
            console_scripts([site], "graphifyy")

    def test_normalized_name(self):
        self.assertEqual(normalize("awslabs.aws-pricing-mcp-server"), "awslabs-aws-pricing-mcp-server")
        self.assertEqual(normalize("Markdown_To.Confluence"), "markdown-to-confluence")

    def test_top_level_from_requirements_in(self):
        text = "# graphify\ngraphifyy[sql,terraform]==0.9.121\n"
        self.assertEqual(top_level(text), "graphifyy")


if __name__ == "__main__":
    unittest.main()
