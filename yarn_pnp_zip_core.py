from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import zipfile
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Optional, Tuple
from urllib.parse import unquote, urlparse, urldefrag
from urllib.request import pathname2url


ZIP_EXTENSION_RE = re.compile(r"\.zip(?=$|[/\\:]|::)", re.IGNORECASE)
DEPENDENCY_FIELDS = ("dependencies", "peerDependencies", "optionalDependencies")
ACCESS_MARKER = ".yarn_pnp_zip_access"
COMPLETE_MARKER = ".yarn_pnp_zip_complete"


class YarnPnpZipError(Exception):
    """Base exception for YarnPnpZip failures."""


class InvalidZipUriError(YarnPnpZipError, ValueError):
    """Raised when a path is not a supported zip file URI."""


class ZipMemberNotFoundError(YarnPnpZipError, FileNotFoundError):
    """Raised when a requested member does not exist in an archive."""


class ZipMemberTooLargeError(YarnPnpZipError):
    """Raised when a requested member exceeds the configured size limit."""


class ZipArchiveTooLargeError(YarnPnpZipError):
    """Raised when an extraction exceeds the configured cache-size budget."""


@dataclass
class ExtractionBudget:
    max_bytes: int
    written_bytes: int = 0

    def record(self, size: int) -> None:
        if self.max_bytes <= 0:
            return
        self.written_bytes += size
        if self.written_bytes > self.max_bytes:
            raise ZipArchiveTooLargeError(
                "zip extraction exceeded the configured {} byte cache budget".format(self.max_bytes)
            )


@dataclass(frozen=True)
class EncodedPosition:
    row: int
    col: Optional[int] = None

    def suffix(self) -> str:
        if self.col is None:
            return ":{}".format(self.row)
        return ":{}:{}".format(self.row, self.col)


@dataclass(frozen=True)
class ZipPath:
    archive_path: str
    member_path: str
    position: Optional[EncodedPosition] = None


def is_zip_uri(value: object) -> bool:
    if not isinstance(value, str):
        return False
    normalized = normalize_zip_uri(value)
    return normalized.startswith("zip:") or normalized.startswith("/zip:")


def parse_zip_uri(uri: str) -> ZipPath:
    if not is_zip_uri(uri):
        raise InvalidZipUriError("expected a zip: URI")

    path = _strip_zip_schemes(normalize_zip_uri(uri))
    path, position = _split_position(path)

    match = ZIP_EXTENSION_RE.search(path)
    if not match:
        raise InvalidZipUriError("zip URI does not contain a .zip archive path")

    archive_path = path[: match.end()]
    member_path = path[match.end() :]

    if member_path.startswith("::"):
        member_path = member_path[2:]
    member_path = member_path.replace("\\", "/").lstrip("/")

    if not archive_path:
        raise InvalidZipUriError("zip URI has an empty archive path")
    if not member_path:
        raise InvalidZipUriError("zip URI has an empty member path")

    return ZipPath(archive_path=archive_path, member_path=member_path, position=position)


def resolve_zip_uri(
    uri: str,
    cache_root: str,
    max_file_size: int = 50 * 1024 * 1024,
    dependency_depth: int = 1,
    max_cache_size: int = 0,
) -> str:
    zip_path = parse_zip_uri(uri)
    extracted = extract_member(
        zip_path,
        cache_root,
        max_file_size=max_file_size,
        dependency_depth=dependency_depth,
        max_cache_size=max_cache_size,
    )
    if zip_path.position is None:
        return extracted
    return extracted + zip_path.position.suffix()


def resolve_zip_uri_to_file_uri(
    uri: str,
    cache_root: str,
    max_file_size: int = 50 * 1024 * 1024,
    dependency_depth: int = 1,
    max_cache_size: int = 0,
) -> str:
    uri_without_fragment, fragment = urldefrag(uri)
    resolved_path = resolve_zip_uri(
        uri_without_fragment,
        cache_root,
        max_file_size=max_file_size,
        dependency_depth=dependency_depth,
        max_cache_size=max_cache_size,
    )
    file_uri = path_to_file_uri(resolved_path)
    if fragment:
        return "{}#{}".format(file_uri, fragment)
    return file_uri


def path_to_file_uri(path: str) -> str:
    return "file://{}".format(pathname2url(os.path.abspath(path)))


def normalize_zip_uri(uri: str) -> str:
    decoded = unquote(uri)
    parsed = urlparse(decoded)
    if parsed.scheme == "file":
        return parsed.path
    return decoded


def rewrite_open_file_command(command_name: str, args: Optional[dict]) -> Optional[Tuple[str, dict]]:
    if not args:
        return None

    if command_name == "open_file":
        target = args.get("file")
    elif command_name == "open_uri":
        target = args.get("uri") or args.get("url")
    elif command_name == "open_url":
        target = args.get("url") or args.get("uri")
    else:
        return None

    if not is_zip_uri(target):
        return None

    rewritten = dict(args)
    rewritten.pop("uri", None)
    rewritten.pop("url", None)
    rewritten["file"] = normalize_zip_uri(target)
    return "yarn_pnp_zip_open_file", rewritten


def extract_member(
    zip_path: ZipPath,
    cache_root: str,
    max_file_size: int = 50 * 1024 * 1024,
    dependency_depth: int = 1,
    max_cache_size: int = 0,
) -> str:
    archive_path = _resolve_archive_path(os.path.abspath(os.path.expanduser(zip_path.archive_path)))
    if not os.path.isfile(archive_path):
        raise FileNotFoundError(archive_path)

    member_name = _normalize_member_name(zip_path.member_path)
    archive_key = _archive_cache_key(archive_path)
    target_root = os.path.join(cache_root, archive_key)
    target_path = _contained_path(target_root, member_name)

    with zipfile.ZipFile(archive_path) as archive:
        info = _find_member(archive, member_name)
        if not info.is_dir() and max_file_size and info.file_size > max_file_size:
            raise ZipMemberTooLargeError(
                "{} is {} bytes, exceeding the configured {} byte limit".format(
                    member_name, info.file_size, max_file_size
                )
            )

        extraction_budget = ExtractionBudget(max_cache_size)
        yarn_cache_index = None
        if not _is_cache_entry_complete(target_root):
            _extract_archive(archive, target_root, max_file_size, extraction_budget)
        if dependency_depth > 0 and not _is_dependency_cache_complete(target_root, dependency_depth):
            yarn_cache_index = _yarn_cache_index(os.path.dirname(archive_path))
            _extract_dependency_archives(
                archive,
                target_root,
                max_file_size,
                dependency_depth,
                {archive_path},
                extraction_budget,
                yarn_cache_index,
            )
            _touch_dependency_cache_marker(target_root, dependency_depth)

        if info.is_dir():
            os.makedirs(target_path, exist_ok=True)
        _touch_complete_marker(target_root)
        _touch_cache_entry(target_root)

    enforce_cache_size(cache_root, max_cache_size, protected_path=target_root)
    return target_path


def enforce_cache_size(cache_root: str, max_cache_size: int, protected_path: Optional[str] = None) -> None:
    if max_cache_size <= 0 or not os.path.isdir(cache_root):
        return

    protected_path = os.path.abspath(protected_path) if protected_path else None
    entries = _cache_entries(cache_root)
    total_size = sum(entry[1] for entry in entries)

    for path, size, _access_time in entries:
        if total_size <= max_cache_size:
            break
        if protected_path and os.path.abspath(path) == protected_path:
            continue

        shutil.rmtree(path, ignore_errors=True)
        total_size -= size


def _strip_zip_schemes(uri: str) -> str:
    value = uri
    while True:
        if value.startswith("zip:"):
            value = value[4:]
            continue
        if value.startswith("/zip:"):
            value = value[5:]
            continue
        break

    if value.startswith("///"):
        return value[2:]
    return value


def _split_position(path: str) -> Tuple[str, Optional[EncodedPosition]]:
    parts = path.rsplit(":", 2)
    if len(parts) == 3 and parts[1].isdigit() and parts[2].isdigit():
        base, row, col = parts
        if ".zip" in base.lower():
            return base, EncodedPosition(row=int(row), col=int(col))

    parts = path.rsplit(":", 1)
    if len(parts) == 2 and parts[1].isdigit():
        base, row = parts
        if ".zip" in base.lower():
            return base, EncodedPosition(row=int(row))

    return path, None


def _normalize_member_name(member_path: str) -> str:
    normalized_path = PurePosixPath(member_path.replace("\\", "/"))
    if normalized_path.is_absolute():
        raise InvalidZipUriError("zip member path is absolute")
    if any(part == ".." for part in normalized_path.parts):
        raise InvalidZipUriError("zip member path escapes the archive")

    normalized = str(normalized_path)
    if normalized in ("", "."):
        raise InvalidZipUriError("zip member path escapes the archive")
    return normalized


def _resolve_archive_path(archive_path: str) -> str:
    if os.path.isfile(archive_path):
        return archive_path

    virtual_path = _resolve_yarn_virtual_path(archive_path)
    if virtual_path and os.path.isfile(virtual_path):
        return virtual_path

    return archive_path


def _resolve_yarn_virtual_path(path: str) -> Optional[str]:
    normalized = path.replace("\\", "/")
    parts = normalized.split("/")
    try:
        virtual_index = parts.index("__virtual__")
    except ValueError:
        return None

    depth_index = virtual_index + 2
    rest_index = virtual_index + 3
    if len(parts) <= rest_index or not parts[depth_index].isdigit():
        return None

    base_parts = parts[:virtual_index]
    depth = int(parts[depth_index])
    if depth:
        base_parts = base_parts[:-depth]

    resolved = "/".join(base_parts + parts[rest_index:])
    if normalized.startswith("/") and not resolved.startswith("/"):
        resolved = "/" + resolved
    return resolved


def _archive_cache_key(archive_path: str) -> str:
    stat = os.stat(archive_path)
    digest_input = "{}:{}:{}".format(archive_path, stat.st_mtime_ns, stat.st_size).encode("utf-8")
    base_name = os.path.basename(archive_path)
    digest = hashlib.sha256(digest_input).hexdigest()[:16]
    return "{}-{}".format(base_name, digest)


def _touch_cache_entry(cache_entry_path: str) -> None:
    os.makedirs(cache_entry_path, exist_ok=True)
    marker_path = os.path.join(cache_entry_path, ACCESS_MARKER)
    with open(marker_path, "a", encoding="utf-8"):
        os.utime(marker_path, None)


def _is_cache_entry_complete(cache_entry_path: str) -> bool:
    return os.path.isfile(os.path.join(cache_entry_path, COMPLETE_MARKER))


def _touch_complete_marker(cache_entry_path: str) -> None:
    os.makedirs(cache_entry_path, exist_ok=True)
    marker_path = os.path.join(cache_entry_path, COMPLETE_MARKER)
    with open(marker_path, "a", encoding="utf-8"):
        os.utime(marker_path, None)


def _is_dependency_cache_complete(cache_entry_path: str, dependency_depth: int) -> bool:
    return os.path.isfile(_dependency_cache_marker(cache_entry_path, dependency_depth))


def _touch_dependency_cache_marker(cache_entry_path: str, dependency_depth: int) -> None:
    marker_path = _dependency_cache_marker(cache_entry_path, dependency_depth)
    with open(marker_path, "a", encoding="utf-8"):
        os.utime(marker_path, None)


def _dependency_cache_marker(cache_entry_path: str, dependency_depth: int) -> str:
    return os.path.join(cache_entry_path, ".yarn_pnp_zip_deps_{}".format(dependency_depth))


def _cache_entries(cache_root: str) -> list:
    entries = []
    for name in os.listdir(cache_root):
        path = os.path.join(cache_root, name)
        if not os.path.isdir(path):
            continue

        size = _directory_size(path)
        access_time = _cache_entry_access_time(path)
        entries.append((path, size, access_time))
    return sorted(entries, key=lambda entry: entry[2])


def _cache_entry_access_time(path: str) -> float:
    marker_path = os.path.join(path, ACCESS_MARKER)
    try:
        return os.path.getmtime(marker_path)
    except OSError:
        return os.path.getmtime(path)


def _directory_size(path: str) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for file_name in files:
            file_path = os.path.join(root, file_name)
            try:
                total += os.path.getsize(file_path)
            except OSError:
                pass
    return total


def _find_member(archive: zipfile.ZipFile, member_name: str) -> zipfile.ZipInfo:
    candidates = (member_name, member_name.rstrip("/") + "/")
    for candidate in candidates:
        try:
            return archive.getinfo(candidate)
        except KeyError:
            pass

    directory_prefix = member_name.rstrip("/") + "/"
    if any(name.startswith(directory_prefix) for name in archive.namelist()):
        return zipfile.ZipInfo(directory_prefix)

    raise ZipMemberNotFoundError(member_name)


def _extract_file(
    archive: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    target_path: str,
    max_file_size: int,
    extraction_budget: ExtractionBudget,
) -> None:
    os.makedirs(os.path.dirname(target_path), exist_ok=True)
    tmp_path = target_path + ".tmp"
    written = 0
    try:
        with archive.open(info) as source, open(tmp_path, "wb") as target:
            while True:
                chunk = source.read(1024 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if max_file_size and written > max_file_size:
                    raise ZipMemberTooLargeError(
                        "{} exceeded the configured {} byte limit".format(info.filename, max_file_size)
                    )
                extraction_budget.record(len(chunk))
                target.write(chunk)
        os.replace(tmp_path, target_path)
        os.chmod(target_path, 0o444)
    except Exception:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        raise


def _extract_archive(
    archive: zipfile.ZipFile,
    target_root: str,
    max_file_size: int,
    extraction_budget: ExtractionBudget,
) -> None:
    for info in archive.infolist():
        member_name = _normalize_member_name(info.filename)
        target_path = _contained_path(target_root, member_name)
        if info.is_dir():
            os.makedirs(target_path, exist_ok=True)
            continue

        if max_file_size and info.file_size > max_file_size:
            raise ZipMemberTooLargeError(
                "{} is {} bytes, exceeding the configured {} byte limit".format(
                    member_name, info.file_size, max_file_size
                )
            )

        if os.path.isfile(target_path):
            continue

        _extract_file(archive, info, target_path, max_file_size, extraction_budget)


def _contained_path(root: str, member_name: str) -> str:
    root_realpath = os.path.realpath(root)
    target_path = os.path.realpath(os.path.join(root, member_name))
    if target_path != root_realpath and not target_path.startswith(root_realpath + os.sep):
        raise InvalidZipUriError("zip member path escapes the cache root")
    return target_path


def _extract_dependency_archives(
    archive: zipfile.ZipFile,
    target_root: str,
    max_file_size: int,
    dependency_depth: int,
    seen_archives: set,
    extraction_budget: ExtractionBudget,
    yarn_cache_index: dict,
) -> None:
    dependency_names = _read_package_dependencies(archive)
    if not dependency_names:
        return

    for dependency_name in dependency_names:
        dependency_archive_path = _find_yarn_cache_archive(yarn_cache_index, dependency_name)
        if not dependency_archive_path or dependency_archive_path in seen_archives:
            continue

        seen_archives.add(dependency_archive_path)
        with zipfile.ZipFile(dependency_archive_path) as dependency_archive:
            _extract_archive(dependency_archive, target_root, max_file_size, extraction_budget)
            if dependency_depth > 1:
                _extract_dependency_archives(
                    dependency_archive,
                    target_root,
                    max_file_size,
                    dependency_depth - 1,
                    seen_archives,
                    extraction_budget,
                    yarn_cache_index,
                )


def _read_package_dependencies(archive: zipfile.ZipFile) -> list:
    for package_json_name in _package_json_candidates(archive):
        with archive.open(package_json_name) as handle:
            package_json = json.loads(handle.read().decode("utf-8"))

        dependency_names = []
        for field in DEPENDENCY_FIELDS:
            dependencies = package_json.get(field, {})
            if isinstance(dependencies, dict):
                dependency_names.extend(dependencies.keys())
        return dependency_names

    return []


def _package_json_candidates(archive: zipfile.ZipFile) -> list:
    candidates = []
    for name in archive.namelist():
        parts = PurePosixPath(name).parts
        if len(parts) in (3, 4) and parts[0] == "node_modules" and parts[-1] == "package.json":
            candidates.append(name)
    return candidates


def _yarn_cache_index(yarn_cache: str) -> dict:
    if not os.path.isdir(yarn_cache):
        return {}

    index = {}
    for file_name in os.listdir(yarn_cache):
        if not file_name.endswith(".zip"):
            continue
        index.setdefault(file_name, os.path.join(yarn_cache, file_name))
    return index


def _find_yarn_cache_archive(yarn_cache_index: dict, package_name: str) -> Optional[str]:
    cache_prefix = _yarn_cache_prefix(package_name)
    for file_name, path in yarn_cache_index.items():
        if file_name.startswith(cache_prefix) and file_name.endswith(".zip"):
            return path
    return None


def _yarn_cache_prefix(package_name: str) -> str:
    return package_name.replace("/", "-") + "-"
