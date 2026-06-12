import unittest

from yarn_pnp_zip_core import rewrite_open_file_command


class RewriteOpenFileCommandTest(unittest.TestCase):
    def test_rewrites_zip_open_file_command(self):
        result = rewrite_open_file_command(
            "open_file",
            {"file": "/zip:/tmp/cache/pkg.zip/node_modules/pkg/index.js", "encoded_position": True},
        )

        self.assertEqual(
            (
                "yarn_pnp_zip_open_file",
                {"file": "/zip:/tmp/cache/pkg.zip/node_modules/pkg/index.js", "encoded_position": True},
            ),
            result,
        )

    def test_rewrites_encoded_zip_file_uri_open_file_command(self):
        result = rewrite_open_file_command(
            "open_file",
            {"file": "file:///zip%3A/tmp/cache/pkg.zip/node_modules/pkg/index.js"},
        )

        self.assertEqual(
            (
                "yarn_pnp_zip_open_file",
                {"file": "/zip:/tmp/cache/pkg.zip/node_modules/pkg/index.js"},
            ),
            result,
        )

    def test_rewrites_open_uri_command(self):
        result = rewrite_open_file_command(
            "open_uri",
            {"uri": "file:///zip%3A/tmp/cache/pkg.zip/node_modules/pkg/index.js"},
        )

        self.assertEqual(
            (
                "yarn_pnp_zip_open_file",
                {"file": "/zip:/tmp/cache/pkg.zip/node_modules/pkg/index.js"},
            ),
            result,
        )

    def test_rewrites_open_url_command_with_url_argument(self):
        result = rewrite_open_file_command(
            "open_url",
            {"url": "file:///zip%3A/tmp/cache/pkg.zip/node_modules/pkg/index.js"},
        )

        self.assertEqual(
            (
                "yarn_pnp_zip_open_file",
                {"file": "/zip:/tmp/cache/pkg.zip/node_modules/pkg/index.js"},
            ),
            result,
        )

    def test_ignores_non_open_file_command(self):
        self.assertIsNone(rewrite_open_file_command("show_overlay", {"file": "zip:/tmp/pkg.zip/a.js"}))

    def test_ignores_regular_file(self):
        self.assertIsNone(rewrite_open_file_command("open_file", {"file": "/tmp/index.js"}))


if __name__ == "__main__":
    unittest.main()
