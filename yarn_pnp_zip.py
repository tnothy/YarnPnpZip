from __future__ import annotations

import os
import shutil
from importlib import import_module

import sublime
import sublime_plugin

from . import yarn_pnp_zip_core


SETTINGS_FILE = "YarnPnpZip.sublime-settings"
PACKAGE_NAME = "YarnPnpZip"
LSP_INTEGRATION_NOTE = (
    "Validated against Sublime LSP APIs used by ST4 build 4200: "
    "Session.try_open_uri_async and locationpicker.open_basic_file."
)

_ORIGINAL_LSP_TRY_OPEN_URI_ASYNC = None
_ORIGINAL_LSP_OPEN_BASIC_FILE = None
_LSP_REWRITE_FAILURE_LOGGED = False


def plugin_loaded():
    _install_lsp_integration()


def plugin_unloaded():
    _remove_lsp_integration()


class YarnPnpZipOpenFileCommand(sublime_plugin.WindowCommand):
    def run(self, file, **kwargs):
        try:
            resolved = _resolve_for_sublime(file)
        except Exception as error:
            sublime.error_message("YarnPnpZip: {}".format(error))
            return

        args = dict(kwargs)
        args["file"] = resolved
        self.window.run_command("open_file", args)


class YarnPnpZipClearCacheCommand(sublime_plugin.WindowCommand):
    def run(self):
        cache_root = _cache_root()
        if os.path.isdir(cache_root):
            shutil.rmtree(cache_root)
        os.makedirs(cache_root, exist_ok=True)
        sublime.status_message("YarnPnpZip cache cleared")


class YarnPnpZipEventListener(sublime_plugin.EventListener):
    def on_window_command(self, window, command_name, args):
        return yarn_pnp_zip_core.rewrite_open_file_command(command_name, args)

    def on_load_async(self, view):
        file_name = view.file_name()
        if not file_name:
            return

        cache_root = _cache_root()
        if not os.path.abspath(file_name).startswith(os.path.abspath(cache_root) + os.sep):
            return

        view.set_read_only(True)
        view.set_status("yarn_pnp_zip", "YarnPnpZip read-only cache")


def _resolve_for_sublime(uri):
    settings = sublime.load_settings(SETTINGS_FILE)
    max_file_size = int(settings.get("max_file_size", 50 * 1024 * 1024))
    dependency_depth = int(settings.get("dependency_depth", 1))
    max_cache_size = int(settings.get("max_cache_size", 0))
    try:
        return yarn_pnp_zip_core.resolve_zip_uri(
            uri,
            _cache_root(),
            max_file_size=max_file_size,
            dependency_depth=dependency_depth,
            max_cache_size=max_cache_size,
        )
    except yarn_pnp_zip_core.InvalidZipUriError:
        raise
    except yarn_pnp_zip_core.YarnPnpZipError:
        raise


def _cache_root():
    return os.path.join(sublime.cache_path(), PACKAGE_NAME)


def _install_lsp_integration():
    global _ORIGINAL_LSP_TRY_OPEN_URI_ASYNC
    global _ORIGINAL_LSP_OPEN_BASIC_FILE

    if _ORIGINAL_LSP_TRY_OPEN_URI_ASYNC is not None:
        return

    try:
        sessions = import_module("LSP.plugin.core.sessions")
        locationpicker = import_module("LSP.plugin.locationpicker")
    except ImportError:
        return

    session_class = getattr(sessions, "Session", None)
    try_open_uri_async = getattr(session_class, "try_open_uri_async", None)
    open_basic_file = getattr(locationpicker, "open_basic_file", None)
    if not callable(try_open_uri_async):
        return

    _ORIGINAL_LSP_TRY_OPEN_URI_ASYNC = getattr(
        try_open_uri_async,
        "_yarn_pnp_zip_original",
        try_open_uri_async,
    )
    _patch_lsp_callable(session_class, "try_open_uri_async", _try_open_uri_async)

    if callable(open_basic_file):
        _ORIGINAL_LSP_OPEN_BASIC_FILE = getattr(
            open_basic_file,
            "_yarn_pnp_zip_original",
            open_basic_file,
        )
        _patch_lsp_callable(locationpicker, "open_basic_file", _open_basic_file)


def _patch_lsp_callable(owner, name, wrapper):
    original = getattr(owner, name)
    wrapper._yarn_pnp_zip_wrapper = True
    wrapper._yarn_pnp_zip_original = getattr(original, "_yarn_pnp_zip_original", original)
    setattr(owner, name, wrapper)


def _remove_lsp_integration():
    global _ORIGINAL_LSP_TRY_OPEN_URI_ASYNC
    global _ORIGINAL_LSP_OPEN_BASIC_FILE

    try:
        sessions = import_module("LSP.plugin.core.sessions")
    except ImportError:
        return

    session_class = getattr(sessions, "Session", None)
    if _ORIGINAL_LSP_TRY_OPEN_URI_ASYNC is not None and session_class is not None:
        sessions_current = getattr(session_class, "try_open_uri_async", None)
        if getattr(sessions_current, "_yarn_pnp_zip_wrapper", False):
            session_class.try_open_uri_async = _ORIGINAL_LSP_TRY_OPEN_URI_ASYNC

    try:
        locationpicker = import_module("LSP.plugin.locationpicker")
    except ImportError:
        locationpicker = None

    if _ORIGINAL_LSP_OPEN_BASIC_FILE is not None and locationpicker is not None:
        picker_current = getattr(locationpicker, "open_basic_file", None)
        if getattr(picker_current, "_yarn_pnp_zip_wrapper", False):
            locationpicker.open_basic_file = _ORIGINAL_LSP_OPEN_BASIC_FILE

    _ORIGINAL_LSP_TRY_OPEN_URI_ASYNC = None
    _ORIGINAL_LSP_OPEN_BASIC_FILE = None


def _try_open_uri_async(session, uri, *args, **kwargs):
    return _ORIGINAL_LSP_TRY_OPEN_URI_ASYNC(session, _rewrite_lsp_uri(uri), *args, **kwargs)


def _open_basic_file(session, uri, *args, **kwargs):
    return _ORIGINAL_LSP_OPEN_BASIC_FILE(session, _rewrite_lsp_uri(uri), *args, **kwargs)


def _rewrite_lsp_uri(uri):
    if not yarn_pnp_zip_core.is_zip_uri(uri):
        return uri

    try:
        settings = sublime.load_settings(SETTINGS_FILE)
        max_file_size = int(settings.get("max_file_size", 50 * 1024 * 1024))
        dependency_depth = int(settings.get("dependency_depth", 1))
        max_cache_size = int(settings.get("max_cache_size", 0))
        return yarn_pnp_zip_core.resolve_zip_uri_to_file_uri(
            uri,
            _cache_root(),
            max_file_size=max_file_size,
            dependency_depth=dependency_depth,
            max_cache_size=max_cache_size,
        )
    except Exception as error:
        _log_lsp_rewrite_failure(error)
        return uri


def _log_lsp_rewrite_failure(error):
    global _LSP_REWRITE_FAILURE_LOGGED

    if _LSP_REWRITE_FAILURE_LOGGED:
        return

    _LSP_REWRITE_FAILURE_LOGGED = True
    print(
        "YarnPnpZip: failed to rewrite an LSP zip URI; falling back to LSP's original opener. {} {}".format(
            LSP_INTEGRATION_NOTE,
            error,
        )
    )
