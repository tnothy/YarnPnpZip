# YarnPnpZip

YarnPnpZip is a Sublime Text 4 package for Yarn Berry Plug'n'Play projects. It lets Sublime and LSP follow package locations that are reported as Yarn ZipFS paths.

Language servers commonly return locations such as:

```text
zip:/zip:/path/to/.yarn/cache/package.zip/node_modules/package/index.d.ts:12:4
file:///zip%3A/path/to/.yarn/cache/package.zip/node_modules/package/index.d.ts
```

Sublime cannot open those paths directly. YarnPnpZip resolves the archive path, extracts package files to a deterministic Sublime cache directory, opens the cached file as read-only, and integrates with LSP's file URI opener for Go to Definition.

## Features

- Opens direct `zip:` paths, Sublime-normalized `/zip:` paths, and encoded `file:///zip%3A/...` URIs.
- Resolves Yarn virtual archive paths under `.yarn/__virtual__` back to their real `.yarn/cache` archive.
- Extracts the whole package archive so relative imports inside `.d.ts` files can resolve.
- Prefetches direct package dependencies from the same Yarn cache into the extracted cache tree.
- Provides a Command Palette command: `YarnPnpZip: Clear Cache`.
- Uses only the Sublime API and Python standard library.

## Settings

Settings live in `YarnPnpZip.sublime-settings`.

```json
{
    "max_file_size": 52428800,
    "dependency_depth": 1,
    "max_cache_size": 1073741824
}
```

`max_file_size` limits the size of an individual file extracted from a zip archive. The value is in bytes. Set it to `0` to disable the per-file limit.

`dependency_depth` controls dependency prefetching. `0` disables dependency extraction. `1` extracts direct dependencies listed in `dependencies`, `peerDependencies`, and `optionalDependencies`. Higher values recursively extract transitive dependencies.

`max_cache_size` limits YarnPnpZip's Sublime cache size in bytes. After extraction, least-recently-used package cache folders are evicted until the cache is under this limit. The package cache folder just opened is protected from eviction. Set this to `0` to disable automatic cache eviction.

## Development

Run unit tests:

```sh
python3 -m unittest discover -s tests
```

## Requirements

- Sublime Text 4 build 4200
- LSP and LSP-typescript SublimeText packages
- yarn ts sdk present
- MacOS / Linux
