# SPDX-License-Identifier: AGPL-3.0-or-later

"""Adapters installed by an administrator.

A plugin is one Python file in `<data dir>/plugins/adapters/`. It must define

    META = {"name": "x", "label": "X", "description": "...",
            "fields": [{"name": ..., "label": ..., "type": ...}]}

    class Adapter:
        def __init__(self, config: dict): ...
        def push(self, spec) -> str: ...
        def status(self, external_id: str) -> str: ...
        def output(self, external_id: str, pattern: str, dest: str) -> list[str]: ...
        def logs(self, external_id: str) -> str: ...
        def cancel(self, external_id: str) -> None: ...

The file is imported into the server process, so it runs with the server's
privileges; only administrators can install one, and the Admin page says so.
Nothing here is a sandbox.
"""
from __future__ import annotations

import importlib.util
import os
import re
import sys
import threading

from .base import AdapterError

RESERVED = ("none", "kaggle", "local", "slurm")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,39}$")
METHODS = ("push", "status", "output", "logs", "cancel")
MAX_BYTES = 256 * 1024

_lock = threading.RLock()
_root = ""
_loaded: dict[str, dict] = {}


def configure(path: str) -> list[dict]:
    """Point the loader at `path` and read every plugin already there."""
    global _root
    with _lock:
        _root = path
        return rescan()


def plugin_dir() -> str:
    return _root


def _normalize(meta: dict) -> dict:
    name = meta.get("name")
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise ValueError("META.name must be 2-40 chars of lowercase letters, "
                         "digits, dot, dash or underscore")
    if name in RESERVED:
        raise ValueError(f"{name!r} is a built-in adapter name")
    label = meta.get("label")
    if not isinstance(label, str) or not label.strip():
        raise ValueError("META.label is required")
    fields = []
    for raw in meta.get("fields") or []:
        if not isinstance(raw, dict) or not raw.get("name"):
            raise ValueError("every META.fields entry needs a name")
        fields.append({
            "name": str(raw["name"]),
            "label": str(raw.get("label") or raw["name"]),
            "type": str(raw.get("type") or "text"),
            "default": raw.get("default", ""),
            "placeholder": str(raw.get("placeholder") or ""),
            "help": str(raw.get("help") or ""),
            "required": bool(raw.get("required")),
        })
    return {"name": name, "label": label.strip(),
            "description": str(meta.get("description") or "").strip(),
            "fields": fields, "custom": True}


def _load_file(path: str) -> dict:
    stem = os.path.splitext(os.path.basename(path))[0]
    module_name = "spice_adapter_" + re.sub(r"\W", "_", stem)
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise ValueError("could not read the file as Python")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:  # noqa: BLE001 - report any import-time failure
        sys.modules.pop(module_name, None)
        raise ValueError(f"{type(exc).__name__}: {exc}") from exc
    meta = getattr(module, "META", None)
    if not isinstance(meta, dict):
        raise ValueError("META dict is required")
    cls = getattr(module, "Adapter", None)
    if not isinstance(cls, type):
        raise ValueError("an Adapter class is required")
    missing = [method for method in METHODS
               if not callable(getattr(cls, method, None))]
    if missing:
        raise ValueError("Adapter is missing " + ", ".join(missing))
    entry = _normalize(meta)
    entry.update({"file": os.path.basename(path), "error": "", "module": module})
    return entry


def _broken(name: str, filename: str, error: str) -> dict:
    return {"name": name, "label": name, "description": "", "fields": [],
            "custom": True, "file": filename, "error": error, "module": None}


def rescan() -> list[dict]:
    with _lock:
        found: dict[str, dict] = {}
        if _root and os.path.isdir(_root):
            for filename in sorted(os.listdir(_root)):
                if not filename.endswith(".py") or filename.startswith("_"):
                    continue
                path = os.path.join(_root, filename)
                try:
                    entry = _load_file(path)
                except Exception as exc:  # noqa: BLE001 - one bad file, not all
                    stem = os.path.splitext(filename)[0]
                    found[stem] = _broken(stem, filename, str(exc))
                    continue
                found[entry["name"]] = entry
        _loaded.clear()
        _loaded.update(found)
        return catalog()


def catalog() -> list[dict]:
    """Every plugin, including ones that failed to import."""
    with _lock:
        return [_public(entry) for entry in _loaded.values()]


def usable() -> list[dict]:
    """Plugins that loaded cleanly, in the shape the adapter list expects."""
    with _lock:
        return [_public(entry) for entry in _loaded.values() if not entry["error"]]


def _public(entry: dict) -> dict:
    return {key: entry[key] for key in
            ("name", "label", "description", "fields", "custom", "file", "error")}


def install(filename: str, source: str) -> dict:
    """Verify `source`, write it next to the other plugins and load it.

    A plugin that does not import is refused and never lands on disk, so the
    adapter list keeps working while someone fixes their file.
    """
    filename = os.path.basename(filename or "").strip()
    if not filename.endswith(".py"):
        raise ValueError("upload a single .py file")
    if len(source.encode("utf-8")) > MAX_BYTES:
        raise ValueError("the adapter file is larger than 256 kB")
    stem = re.sub(r"\W", "_", os.path.splitext(filename)[0]) or "adapter"
    if not _root:
        raise ValueError("the plugin directory is not configured")
    os.makedirs(_root, exist_ok=True)
    target = os.path.join(_root, stem + ".py")
    try:
        compile(source, target, "exec")
    except SyntaxError as exc:
        raise ValueError(f"syntax error on line {exc.lineno}: {exc.msg}") from exc

    temporary = target + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        handle.write(source)
    os.replace(temporary, target)
    rescan()
    with _lock:
        entry = next((item for item in _loaded.values()
                      if item["file"] == stem + ".py"), None)
        if entry is not None and not entry["error"]:
            return _public(entry)
    # Did not load: take it back out so the installed set stays runnable.
    try:
        os.remove(target)
    except FileNotFoundError:
        pass
    rescan()
    detail = entry["error"] if entry else "the file did not register an adapter"
    raise ValueError(f"rejected: {detail}")


def remove(name: str) -> bool:
    with _lock:
        entry = _loaded.get(name)
        if not entry:
            return False
        path = os.path.join(_root, entry["file"])
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        rescan()
        return True


def build(name: str, config: dict):
    """An instance of an installed adapter, or None when no plugin owns `name`."""
    with _lock:
        entry = _loaded.get(name)
        if not entry or entry["error"]:
            return None
        try:
            return entry["module"].Adapter(dict(config or {}))
        except Exception as exc:  # noqa: BLE001 - surface as an adapter error
            raise AdapterError(f"adapter {name!r} failed to start: {exc}") from exc