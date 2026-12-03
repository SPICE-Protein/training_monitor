# SPDX-License-Identifier: AGPL-3.0-or-later

"""The per-project file workspace and the paths inside it.

Every project gets one directory beside the database:

    var/projects/<project id>/files/

Uploads, folder uploads and archives all land here, and a watched directory
or an import can point at any path inside it. Paths travel through the API as
POSIX-style relative paths (`runs/run-a/tb`), so the browser never needs to
know where the data directory lives.

Nothing here follows a symbolic link. A link can point outside the workspace,
so a path with a link component is rejected instead of being resolved and
then checked. That keeps delete and rename from acting on a target outside
the tree the project was given.
"""
from __future__ import annotations

import os
import re
import shutil
import stat
import tempfile
import zipfile

PROJECT_ID = re.compile(r"^[A-Za-z0-9_-]+$")
CHUNK = 1 << 20
UPLOAD_TEMP = ".stm-upload-"


class PathError(ValueError):
    """A relative path that leaves the workspace or names a bad file."""


class TooLarge(ValueError):
    """An upload larger than the caller allows."""


def root_for(db_path: str, project_id: str) -> str:
    if not PROJECT_ID.fullmatch(project_id or ""):
        raise PathError("invalid project id")
    return os.path.join(os.path.dirname(os.path.abspath(db_path)),
                        "projects", project_id, "files")


def normalize(relative: str | None) -> str:
    """Canonical POSIX path relative to the workspace, "" for the root."""
    text = (relative or "").strip()
    if not text:
        return ""
    if any(ord(char) < 32 or ord(char) == 127 for char in text):
        raise PathError("path contains a control character")
    if "\\" in text:
        raise PathError("use forward slashes in paths")
    if text.startswith("/"):
        raise PathError("path must be relative to the workspace")
    parts = [part for part in text.split("/") if part not in ("", ".")]
    if any(part == ".." for part in parts):
        raise PathError("path cannot leave the workspace")
    if any(part.startswith(UPLOAD_TEMP) for part in parts):
        raise PathError("that name is reserved for in-flight uploads")
    return "/".join(parts)


def _no_links(root: str, relative: str) -> None:
    current = root
    for part in relative.split("/") if relative else []:
        current = os.path.join(current, part)
        if os.path.islink(current):
            raise PathError("symbolic links are not managed")


def resolve(root: str, relative: str | None) -> str:
    """Absolute path for a workspace-relative path, or PathError."""
    clean = normalize(relative)
    root = os.path.realpath(root)
    _no_links(root, clean)
    candidate = (os.path.join(root, *clean.split("/")) if clean else root)
    candidate = os.path.realpath(candidate)
    if candidate != root and not candidate.startswith(root + os.sep):
        raise PathError("path leaves the workspace")
    return candidate


def relative(root: str, path: str) -> str:
    root = os.path.realpath(root)
    path = os.path.realpath(path)
    if path == root:
        return ""
    if not path.startswith(root + os.sep):
        raise PathError("path leaves the workspace")
    return os.path.relpath(path, root).replace(os.sep, "/")


def validate_name(name: str) -> str:
    name = (name or "").strip()
    if not name or name in (".", ".."):
        raise PathError("name is empty")
    if "/" in name or "\\" in name or "\x00" in name:
        raise PathError("name cannot contain a path separator")
    if len(name.encode("utf-8")) > 255:
        raise PathError("name is too long")
    return name


def join(base: str, name: str) -> str:
    base = normalize(base)
    return normalize(f"{base}/{validate_name(name)}" if base
                     else validate_name(name))


def parent_of(relative_path: str) -> str:
    clean = normalize(relative_path)
    return clean.rsplit("/", 1)[0] if "/" in clean else ""


def _entry(root: str, path: str, name: str) -> dict | None:
    try:
        info = os.stat(path, follow_symlinks=False)
    except OSError:
        return None
    if stat.S_ISDIR(info.st_mode):
        kind = "dir"
    elif stat.S_ISREG(info.st_mode):
        kind = "file"
    else:
        return None
    return {"name": name, "path": relative(root, path), "kind": kind,
            "size": info.st_size if kind == "file" else 0,
            "mtime": info.st_mtime}


def list_dir(root: str, relative_path: str | None = "") -> dict:
    clean = normalize(relative_path)
    target = resolve(root, clean)
    if not os.path.isdir(target):
        raise FileNotFoundError(clean or "workspace")
    entries = []
    with os.scandir(target) as scan:
        for item in scan:
            if item.is_symlink() or item.name.startswith(UPLOAD_TEMP):
                continue
            entry = _entry(root, item.path, item.name)
            if entry is not None:
                entries.append(entry)
    entries.sort(key=lambda item: (item["kind"] != "dir",
                                   item["name"].casefold(), item["name"]))
    return {"path": clean, "parent": parent_of(clean), "entries": entries}


def create_dir(root: str, relative_path: str) -> dict:
    clean = normalize(relative_path)
    if not clean:
        raise PathError("a folder needs a name")
    target = resolve(root, clean)
    if os.path.exists(target):
        if os.path.isdir(target):
            raise FileExistsError(clean)
        raise PathError("a file has that name")
    os.makedirs(target)
    return _entry(root, target, os.path.basename(target)) or {}


def rename(root: str, relative_path: str, name: str) -> dict:
    clean = normalize(relative_path)
    if not clean:
        raise PathError("the workspace root cannot be renamed")
    source = resolve(root, clean)
    if not os.path.exists(source):
        raise FileNotFoundError(clean)
    target_rel = join(parent_of(clean), name)
    target = resolve(root, target_rel)
    if os.path.lexists(target):
        raise FileExistsError(target_rel)
    os.rename(source, target)
    return _entry(root, target, name) or {}


def delete(root: str, relative_path: str) -> str:
    clean = normalize(relative_path)
    if not clean:
        raise PathError("the workspace root cannot be deleted")
    target = resolve(root, clean)
    if not os.path.lexists(target):
        raise FileNotFoundError(clean)
    if os.path.isdir(target) and not os.path.islink(target):
        shutil.rmtree(target)
    else:
        os.unlink(target)
    return clean


def save_upload(root: str, relative_path: str, source, max_bytes: int,
                overwrite: bool = False) -> tuple[str, int]:
    """Stream one uploaded file into the workspace atomically.

    The bytes go to a temporary file in the destination directory and are
    renamed into place only after the size cap passes, so a dropped upload
    never leaves a short file that a later listing treats as complete.
    """
    clean = normalize(relative_path)
    if not clean:
        raise PathError("upload has no file name")
    target = resolve(root, clean)
    parent = os.path.dirname(target)
    os.makedirs(parent, exist_ok=True)
    if os.path.isdir(target):
        raise PathError("a folder has that name")
    if os.path.lexists(target) and not overwrite:
        raise FileExistsError(clean)
    fd, temp = tempfile.mkstemp(dir=parent, prefix=UPLOAD_TEMP)
    total = 0
    try:
        with os.fdopen(fd, "wb") as handle:
            while True:
                chunk = source.read(CHUNK)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise TooLarge(clean)
                handle.write(chunk)
        if not overwrite and os.path.lexists(target):
            raise FileExistsError(clean)
        os.replace(temp, target)
    except BaseException:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise
    return clean, total


def archive(root: str, relative_path: str,
            temp_dir: str) -> tuple[str, str, str]:
    """Zip one file or folder and return (zip path, temp dir, download name).

    Members are added one at a time and symlinks are skipped, so the archive
    can only contain bytes that were already inside the workspace. The caller
    owns `temp_dir` and removes it after the response finishes.
    """
    clean = normalize(relative_path)
    target = resolve(root, clean)
    if not os.path.lexists(target):
        raise FileNotFoundError(clean or "workspace")
    name = os.path.basename(target) or "workspace"
    os.makedirs(temp_dir, exist_ok=True)
    zip_path = os.path.join(temp_dir, f"{name}.zip")
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED,
                         allowZip64=True) as bundle:
        if os.path.isfile(target) and not os.path.islink(target):
            bundle.write(target, arcname=name)
        else:
            for folder, dirs, names in os.walk(target):
                dirs[:] = [item for item in dirs
                           if not os.path.islink(os.path.join(folder, item))]
                for item in names:
                    path = os.path.join(folder, item)
                    if os.path.islink(path) or item.startswith(UPLOAD_TEMP):
                        continue
                    inside = os.path.relpath(path, target).replace(os.sep, "/")
                    bundle.write(path, arcname=f"{name}/{inside}")
    return zip_path, temp_dir, f"{name}.zip"
