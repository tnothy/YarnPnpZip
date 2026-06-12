import os
import stat
import tempfile
import unittest
import zipfile

from yarn_pnp_zip_core import (
    EncodedPosition,
    InvalidZipUriError,
    ZipArchiveTooLargeError,
    ZipMemberNotFoundError,
    ZipMemberTooLargeError,
    ZipPath,
    enforce_cache_size,
    extract_member,
    is_zip_uri,
    path_to_file_uri,
    parse_zip_uri,
    resolve_zip_uri,
    resolve_zip_uri_to_file_uri,
)


class ParseZipUriTest(unittest.TestCase):
    def test_parses_yarn_double_zip_scheme(self):
        result = parse_zip_uri("zip:/zip:/tmp/cache/pkg.zip/node_modules/pkg/index.d.ts:12:4")

        self.assertEqual("/tmp/cache/pkg.zip", result.archive_path)
        self.assertEqual("node_modules/pkg/index.d.ts", result.member_path)
        self.assertEqual(EncodedPosition(12, 4), result.position)

    def test_parses_sublime_normalized_zip_scheme(self):
        result = parse_zip_uri(
            "/zip:/Users/me/project/.yarn/cache/pkg.zip/node_modules/pkg/index.d.ts"
        )

        self.assertEqual("/Users/me/project/.yarn/cache/pkg.zip", result.archive_path)
        self.assertEqual("node_modules/pkg/index.d.ts", result.member_path)

    def test_parses_encoded_file_uri_for_zip_path(self):
        result = parse_zip_uri(
            "file:///zip%3A/Users/me/project/.yarn/cache/%40scope-pkg.zip/node_modules/@scope/pkg/index.d.ts"
        )

        self.assertEqual("/Users/me/project/.yarn/cache/@scope-pkg.zip", result.archive_path)
        self.assertEqual("node_modules/@scope/pkg/index.d.ts", result.member_path)

    def test_detects_encoded_file_uri_for_zip_path(self):
        self.assertTrue(is_zip_uri("file:///zip%3A/Users/me/project/.yarn/cache/pkg.zip/node_modules/pkg/a.js"))

    def test_parses_vscode_double_colon_member_separator(self):
        result = parse_zip_uri("zip:/tmp/cache/pkg.zip::/node_modules/pkg/index.js")

        self.assertEqual("/tmp/cache/pkg.zip", result.archive_path)
        self.assertEqual("node_modules/pkg/index.js", result.member_path)
        self.assertIsNone(result.position)

    def test_decodes_percent_encoded_paths(self):
        result = parse_zip_uri("zip:/tmp/cache/my%20pkg.zip/node_modules/pkg/a%20b.js")

        self.assertEqual("/tmp/cache/my pkg.zip", result.archive_path)
        self.assertEqual("node_modules/pkg/a b.js", result.member_path)

    def test_rejects_non_zip_uri(self):
        with self.assertRaises(InvalidZipUriError):
            parse_zip_uri("/tmp/cache/pkg.zip/node_modules/pkg/index.js")

    def test_rejects_missing_member(self):
        with self.assertRaises(InvalidZipUriError):
            parse_zip_uri("zip:/tmp/cache/pkg.zip")

    def test_rejects_member_path_traversal(self):
        with tempfile.TemporaryDirectory() as workspace:
            archive_path = os.path.join(workspace, "pkg.zip")
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("outside.js", "content")

            result = parse_zip_uri("zip:{}/node_modules/pkg/../../outside.js".format(archive_path))

            with self.assertRaises(InvalidZipUriError):
                extract_member(result, os.path.join(workspace, "cache"))


class ExtractMemberTest(unittest.TestCase):
    def test_extracts_member_to_read_only_cache(self):
        with tempfile.TemporaryDirectory() as workspace:
            archive_path = os.path.join(workspace, "pkg.zip")
            cache_root = os.path.join(workspace, "cache")
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("node_modules/pkg/index.js", "module.exports = 1;\n")
                archive.writestr("node_modules/pkg/core.js", "module.exports = 2;\n")

            resolved = extract_member(
                ZipPath(archive_path, "node_modules/pkg/index.js"),
                cache_root,
            )
            sibling = os.path.join(os.path.dirname(resolved), "core.js")

            with open(resolved, "r", encoding="utf-8") as handle:
                self.assertEqual("module.exports = 1;\n", handle.read())
            with open(sibling, "r", encoding="utf-8") as handle:
                self.assertEqual("module.exports = 2;\n", handle.read())
            self.assertFalse(os.stat(resolved).st_mode & stat.S_IWUSR)
            self.assertFalse(os.stat(sibling).st_mode & stat.S_IWUSR)

    def test_extracts_direct_dependency_archives_into_same_cache_root(self):
        with tempfile.TemporaryDirectory() as workspace:
            yarn_cache = os.path.join(workspace, ".yarn", "cache")
            cache_root = os.path.join(workspace, "provider-cache")
            os.makedirs(yarn_cache)

            archive_path = os.path.join(yarn_cache, "consumer-npm-1.0.0-hash.zip")
            dependency_path = os.path.join(yarn_cache, "dependency-npm-1.0.0-hash.zip")
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr(
                    "node_modules/consumer/package.json",
                    '{"dependencies":{"dependency":"^1.0.0"}}',
                )
                archive.writestr("node_modules/consumer/index.d.ts", 'import "dependency";\n')
            with zipfile.ZipFile(dependency_path, "w") as archive:
                archive.writestr("node_modules/dependency/package.json", '{"name":"dependency"}')
                archive.writestr("node_modules/dependency/index.d.ts", "export {};\n")

            resolved = extract_member(
                ZipPath(archive_path, "node_modules/consumer/index.d.ts"),
                cache_root,
            )
            dependency = os.path.join(
                os.path.dirname(os.path.dirname(resolved)),
                "dependency",
                "index.d.ts",
            )

            with open(dependency, "r", encoding="utf-8") as handle:
                self.assertEqual("export {};\n", handle.read())

    def test_extracts_scoped_dependency_archives_into_same_cache_root(self):
        with tempfile.TemporaryDirectory() as workspace:
            yarn_cache = os.path.join(workspace, ".yarn", "cache")
            cache_root = os.path.join(workspace, "provider-cache")
            os.makedirs(yarn_cache)

            archive_path = os.path.join(yarn_cache, "@scope-consumer-npm-1.0.0-hash.zip")
            dependency_path = os.path.join(yarn_cache, "@scope-dependency-npm-1.0.0-hash.zip")
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr(
                    "node_modules/@scope/consumer/package.json",
                    '{"peerDependencies":{"@scope/dependency":"^1.0.0"}}',
                )
                archive.writestr(
                    "node_modules/@scope/consumer/dist/index.d.ts",
                    'import { DependencyType } from "@scope/dependency";\n',
                )
            with zipfile.ZipFile(dependency_path, "w") as archive:
                archive.writestr(
                    "node_modules/@scope/dependency/dist/index.d.ts",
                    "export interface DependencyType {}\n",
                )

            resolved = extract_member(
                ZipPath(archive_path, "node_modules/@scope/consumer/dist/index.d.ts"),
                cache_root,
            )
            dependency = os.path.join(
                os.path.dirname(os.path.dirname(os.path.dirname(resolved))),
                "dependency",
                "dist",
                "index.d.ts",
            )

            with open(dependency, "r", encoding="utf-8") as handle:
                self.assertEqual("export interface DependencyType {}\n", handle.read())

    def test_can_disable_dependency_archive_extraction(self):
        with tempfile.TemporaryDirectory() as workspace:
            yarn_cache = os.path.join(workspace, ".yarn", "cache")
            cache_root = os.path.join(workspace, "provider-cache")
            os.makedirs(yarn_cache)

            archive_path = os.path.join(yarn_cache, "consumer-npm-1.0.0-hash.zip")
            dependency_path = os.path.join(yarn_cache, "dependency-npm-1.0.0-hash.zip")
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr(
                    "node_modules/consumer/package.json",
                    '{"dependencies":{"dependency":"^1.0.0"}}',
                )
                archive.writestr("node_modules/consumer/index.d.ts", 'import "dependency";\n')
            with zipfile.ZipFile(dependency_path, "w") as archive:
                archive.writestr("node_modules/dependency/index.d.ts", "export {};\n")

            resolved = extract_member(
                ZipPath(archive_path, "node_modules/consumer/index.d.ts"),
                cache_root,
                dependency_depth=0,
            )
            dependency = os.path.join(
                os.path.dirname(os.path.dirname(resolved)),
                "dependency",
                "index.d.ts",
            )

            self.assertFalse(os.path.exists(dependency))

    def test_resolves_yarn_virtual_archive_to_real_cache_archive(self):
        with tempfile.TemporaryDirectory() as workspace:
            yarn_cache = os.path.join(workspace, ".yarn", "cache")
            os.makedirs(yarn_cache)
            archive_path = os.path.join(yarn_cache, "@scope-pkg-npm-1.0.0-hash.zip")
            virtual_archive_path = os.path.join(
                workspace,
                ".yarn",
                "__virtual__",
                "@scope-pkg-virtual-hash",
                "0",
                "cache",
                "@scope-pkg-npm-1.0.0-hash.zip",
            )
            cache_root = os.path.join(workspace, "provider-cache")
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("node_modules/@scope/pkg/index.d.ts", "export {};\n")

            resolved = extract_member(
                ZipPath(virtual_archive_path, "node_modules/@scope/pkg/index.d.ts"),
                cache_root,
            )

            with open(resolved, "r", encoding="utf-8") as handle:
                self.assertEqual("export {};\n", handle.read())

    def test_resolve_preserves_encoded_position(self):
        with tempfile.TemporaryDirectory() as workspace:
            archive_path = os.path.join(workspace, "pkg.zip")
            cache_root = os.path.join(workspace, "cache")
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("node_modules/pkg/index.js", "content")

            resolved = resolve_zip_uri(
                "zip:{}/node_modules/pkg/index.js:3:8".format(archive_path),
                cache_root,
            )

            self.assertTrue(resolved.endswith("index.js:3:8"))
            self.assertTrue(os.path.exists(resolved[:-4]))

    def test_resolve_to_file_uri_preserves_lsp_fragment(self):
        with tempfile.TemporaryDirectory() as workspace:
            archive_path = os.path.join(workspace, "pkg.zip")
            cache_root = os.path.join(workspace, "cache")
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("node_modules/pkg/index.js", "content")

            resolved = resolve_zip_uri_to_file_uri(
                "file:///zip%3A{}/node_modules/pkg/index.js#L3,8".format(archive_path),
                cache_root,
            )
            resolved_path = resolve_zip_uri(
                "zip:{}/node_modules/pkg/index.js".format(archive_path),
                cache_root,
            )

            self.assertEqual(path_to_file_uri(resolved_path) + "#L3,8", resolved)

    def test_raises_for_unknown_member(self):
        with tempfile.TemporaryDirectory() as workspace:
            archive_path = os.path.join(workspace, "pkg.zip")
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("known.js", "content")

            with self.assertRaises(ZipMemberNotFoundError):
                extract_member(ZipPath(archive_path, "missing.js"), os.path.join(workspace, "cache"))

    def test_rejects_unsafe_archive_member_when_extracting_archive(self):
        with tempfile.TemporaryDirectory() as workspace:
            archive_path = os.path.join(workspace, "pkg.zip")
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("known.js", "content")
                archive.writestr("../escaped.js", "escaped")

            with self.assertRaises(InvalidZipUriError):
                extract_member(ZipPath(archive_path, "known.js"), os.path.join(workspace, "cache"))

    def test_rejects_absolute_archive_member_when_extracting_archive(self):
        with tempfile.TemporaryDirectory() as workspace:
            outside_path = os.path.join(workspace, "escaped.js")
            archive_path = os.path.join(workspace, "pkg.zip")
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("known.js", "content")
                archive.writestr(outside_path, "PWNED")

            with self.assertRaises(InvalidZipUriError):
                extract_member(ZipPath(archive_path, "known.js"), os.path.join(workspace, "cache"))
            self.assertFalse(os.path.exists(outside_path))

    def test_reuses_complete_cache_entry_without_reextracting_files(self):
        with tempfile.TemporaryDirectory() as workspace:
            archive_path = os.path.join(workspace, "pkg.zip")
            cache_root = os.path.join(workspace, "cache")
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("known.js", "original")

            resolved = extract_member(ZipPath(archive_path, "known.js"), cache_root)
            os.chmod(resolved, 0o644)
            with open(resolved, "w", encoding="utf-8") as handle:
                handle.write("cached")

            extract_member(ZipPath(archive_path, "known.js"), cache_root)

            with open(resolved, "r", encoding="utf-8") as handle:
                self.assertEqual("cached", handle.read())

    def test_creates_directory_for_implicit_directory_member(self):
        with tempfile.TemporaryDirectory() as workspace:
            archive_path = os.path.join(workspace, "pkg.zip")
            cache_root = os.path.join(workspace, "cache")
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("node_modules/pkg/index.js", "content")

            resolved = extract_member(ZipPath(archive_path, "node_modules/pkg"), cache_root)

            self.assertTrue(os.path.isdir(resolved))

    def test_enforces_size_limit(self):
        with tempfile.TemporaryDirectory() as workspace:
            archive_path = os.path.join(workspace, "pkg.zip")
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("large.js", "123456")

            with self.assertRaises(ZipMemberTooLargeError):
                extract_member(
                    ZipPath(archive_path, "large.js"),
                    os.path.join(workspace, "cache"),
                    max_file_size=5,
                )

    def test_enforces_aggregate_extraction_budget(self):
        with tempfile.TemporaryDirectory() as workspace:
            archive_path = os.path.join(workspace, "pkg.zip")
            with zipfile.ZipFile(archive_path, "w") as archive:
                archive.writestr("large.js", "123456")

            with self.assertRaises(ZipArchiveTooLargeError):
                extract_member(
                    ZipPath(archive_path, "large.js"),
                    os.path.join(workspace, "cache"),
                    max_cache_size=5,
                )

    def test_evicts_least_recently_used_cache_entries(self):
        with tempfile.TemporaryDirectory() as workspace:
            cache_root = os.path.join(workspace, "cache")
            old_entry = os.path.join(cache_root, "old")
            new_entry = os.path.join(cache_root, "new")
            os.makedirs(old_entry)
            os.makedirs(new_entry)
            with open(os.path.join(old_entry, "file.txt"), "w", encoding="utf-8") as handle:
                handle.write("old")
            with open(os.path.join(new_entry, "file.txt"), "w", encoding="utf-8") as handle:
                handle.write("new")

            os.utime(old_entry, (10, 10))
            os.utime(new_entry, (20, 20))

            enforce_cache_size(cache_root, 4)

            self.assertFalse(os.path.exists(old_entry))
            self.assertTrue(os.path.exists(new_entry))

    def test_does_not_evict_protected_cache_entry(self):
        with tempfile.TemporaryDirectory() as workspace:
            cache_root = os.path.join(workspace, "cache")
            protected_entry = os.path.join(cache_root, "protected")
            old_entry = os.path.join(cache_root, "old")
            os.makedirs(protected_entry)
            os.makedirs(old_entry)
            with open(os.path.join(protected_entry, "file.txt"), "w", encoding="utf-8") as handle:
                handle.write("protected")
            with open(os.path.join(old_entry, "file.txt"), "w", encoding="utf-8") as handle:
                handle.write("old")

            os.utime(protected_entry, (10, 10))
            os.utime(old_entry, (20, 20))

            enforce_cache_size(cache_root, 1, protected_path=protected_entry)

            self.assertTrue(os.path.exists(protected_entry))
            self.assertFalse(os.path.exists(old_entry))


if __name__ == "__main__":
    unittest.main()
