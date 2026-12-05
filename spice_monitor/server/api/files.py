# SPDX-License-Identifier: AGPL-3.0-or-later

"""The per-project file workspace."""
from __future__ import annotations
import asyncio
import os
import shutil
import tempfile
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask
from sqlalchemy.ext.asyncio import AsyncSession
from ...auth import rbac
from ...store import audit as audit_store, files as files_store, projects as projects_store
from .schemas import FileFolderIn, FileImportIn, FileRenameIn, FileSourceIn
from .access import _project, db, principal

FILE_MAX_BYTES = 2 * 1024 * 1024 * 1024
FILES_MAX_BYTES = 4 * 1024 * 1024 * 1024
router = APIRouter()

# ------------------------------------------------------------------- files
def _workspace(request: Request, pid: str) -> str:
    return files_store.root_for(request.app.state.db_path, pid)


def _bad_path(exc: Exception) -> HTTPException:
    return HTTPException(400, str(exc))


@router.get("/projects/{pid}/files")
async def list_project_files(pid: str, request: Request, path: str = "",
                             who: rbac.Principal = Depends(principal),
                             conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "manage")
    root = _workspace(request, pid)
    try:
        await asyncio.to_thread(os.makedirs, root, mode=0o777, exist_ok=True)
        return await asyncio.to_thread(files_store.list_dir, root, path)
    except files_store.PathError as exc:
        raise _bad_path(exc) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, "folder not found") from exc
    except NotADirectoryError as exc:
        raise HTTPException(400, "that path is a file") from exc


@router.post("/projects/{pid}/files/upload", status_code=201)
async def upload_project_files(
        pid: str, request: Request,
        files: list[UploadFile] = File(...),
        paths: list[str] = Form(default=[]),
        overwrite: bool = Form(default=False),
        who: rbac.Principal = Depends(principal),
        conn: AsyncSession = Depends(db)):
    """Stream files into the workspace, keeping folder uploads structured.

    `paths[i]` is the relative destination for `files[i]`. A browser folder
    picker sends `folder/sub/file`, so one request recreates the tree. When
    the field is absent the upload's own file name is used.
    """
    await _project(conn, who, pid, "write")
    root = _workspace(request, pid)
    saved = []
    total = 0
    for index, upload in enumerate(files):
        try:
            relative = (paths[index].strip()
                        if index < len(paths) and paths[index].strip()
                        else upload.filename or "")
            if not relative:
                raise files_store.PathError("upload has no file name")
            name, size = await asyncio.to_thread(
                files_store.save_upload, root, relative, upload.file,
                FILE_MAX_BYTES, overwrite)
        except files_store.PathError as exc:
            raise _bad_path(exc) from exc
        except FileExistsError as exc:
            raise HTTPException(
                409, f"{exc.args[0]} already exists; replace it explicitly"
            ) from exc
        except files_store.TooLarge as exc:
            raise HTTPException(
                413, f"{exc.args[0]} is larger than 2 GiB") from exc
        finally:
            await upload.close()
        saved.append(name)
        total += size
        if total > FILES_MAX_BYTES:
            raise HTTPException(413, "this upload batch is larger than 4 GiB")
    if not saved:
        raise HTTPException(400, "no files in the request")
    await audit_store.write(conn, who.user_id, "file.upload", pid,
                            {"files": saved[:50], "count": len(saved),
                             "bytes": total})
    await conn.commit()
    return {"files": saved, "count": len(saved), "bytes": total}


@router.post("/projects/{pid}/files/folder", status_code=201)
async def create_project_folder(pid: str, body: FileFolderIn,
                                request: Request,
                                who: rbac.Principal = Depends(principal),
                                conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "manage")
    root = _workspace(request, pid)
    relative = files_store.join(body.path, body.name)
    try:
        entry = await asyncio.to_thread(files_store.create_dir, root, relative)
    except files_store.PathError as exc:
        raise _bad_path(exc) from exc
    except FileExistsError as exc:
        raise HTTPException(409, f"{relative} already exists") from exc
    await audit_store.write(conn, who.user_id, "file.folder", pid,
                            {"path": relative})
    await conn.commit()
    return {"entry": entry}


@router.post("/projects/{pid}/files/rename")
async def rename_project_file(pid: str, body: FileRenameIn,
                              request: Request,
                              who: rbac.Principal = Depends(principal),
                              conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "manage")
    root = _workspace(request, pid)
    try:
        entry = await asyncio.to_thread(
            files_store.rename, root, body.path, body.name)
    except files_store.PathError as exc:
        raise _bad_path(exc) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, "file not found") from exc
    except FileExistsError as exc:
        raise HTTPException(409, f"{exc.args[0]} already exists") from exc
    await audit_store.write(conn, who.user_id, "file.rename", pid,
                            {"from": body.path, "to": entry.get("path", "")})
    await conn.commit()
    return {"entry": entry}


@router.delete("/projects/{pid}/files")
async def delete_project_file(pid: str, path: str, request: Request,
                              who: rbac.Principal = Depends(principal),
                              conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "manage")
    root = _workspace(request, pid)
    try:
        gone = await asyncio.to_thread(files_store.delete, root, path)
    except files_store.PathError as exc:
        raise _bad_path(exc) from exc
    except FileNotFoundError as exc:
        raise HTTPException(404, "file not found") from exc
    await audit_store.write(conn, who.user_id, "file.delete", pid,
                            {"path": gone})
    await conn.commit()
    return {"ok": True, "path": gone}


@router.get("/projects/{pid}/files/download")
async def download_project_file(pid: str, path: str, request: Request,
                                who: rbac.Principal = Depends(principal),
                                conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "manage")
    root = _workspace(request, pid)
    try:
        target = files_store.resolve(root, path)
    except files_store.PathError as exc:
        raise _bad_path(exc) from exc
    if not os.path.isfile(target):
        raise HTTPException(404, "file not found")
    return FileResponse(target, filename=os.path.basename(target))


@router.get("/projects/{pid}/files/archive")
async def archive_project_file(pid: str, request: Request, path: str = "",
                               who: rbac.Principal = Depends(principal),
                               conn: AsyncSession = Depends(db)):
    await _project(conn, who, pid, "manage")
    root = _workspace(request, pid)
    temp_root = os.path.join(request.app.state.data_dir, "tmp")
    await asyncio.to_thread(os.makedirs, temp_root, mode=0o777,
                            exist_ok=True)
    temp_dir = await asyncio.to_thread(tempfile.mkdtemp, prefix="archive-",
                                       dir=temp_root)
    try:
        zip_path, _, name = await asyncio.to_thread(
            files_store.archive, root, path, temp_dir)
    except files_store.PathError as exc:
        await asyncio.to_thread(shutil.rmtree, temp_dir, True)
        raise _bad_path(exc) from exc
    except FileNotFoundError as exc:
        await asyncio.to_thread(shutil.rmtree, temp_dir, True)
        raise HTTPException(404, "folder not found") from exc
    except BaseException:
        await asyncio.to_thread(shutil.rmtree, temp_dir, True)
        raise
    return FileResponse(
        zip_path, filename=name,
        background=BackgroundTask(shutil.rmtree, temp_dir, True))


@router.post("/projects/{pid}/files/source")
async def set_project_source(pid: str, body: FileSourceIn, request: Request,
                             who: rbac.Principal = Depends(principal),
                             conn: AsyncSession = Depends(db)):
    """Point the project watcher at a workspace folder."""
    project = await _project(conn, who, pid, "manage")
    from ...sources import registry as source_registry
    descriptor = source_registry.get(body.type)
    if descriptor is None:
        raise HTTPException(400, "unknown source type")
    root = _workspace(request, pid)
    try:
        target = files_store.resolve(root, body.path)
    except files_store.PathError as exc:
        raise _bad_path(exc) from exc
    if not os.path.isdir(target):
        raise HTTPException(400, "choose a folder")
    config = dict(project["config"])
    source = dict(config.get("source") or {})
    # The first required field of a source descriptor is the folder it watches.
    folder_field = next((field["name"] for field in descriptor.fields
                         if field.get("required")), "dir")
    for field in descriptor.fields:
        source.pop(field["name"], None)
    source["type"] = body.type
    source[folder_field] = target
    config["source"] = source
    await projects_store.update(conn, pid, config=config)
    await audit_store.write(conn, who.user_id, "project.source", pid,
                            {"type": body.type, "path": body.path})
    await conn.commit()
    return {"project": await _project(conn, who, pid)}


@router.post("/projects/{pid}/files/import", status_code=201)
async def import_project_files(pid: str, body: FileImportIn, request: Request,
                               who: rbac.Principal = Depends(principal),
                               conn: AsyncSession = Depends(db)):
    """Run one of the importers against a path inside the workspace."""
    await _project(conn, who, pid, "write")
    root = _workspace(request, pid)
    try:
        target = files_store.resolve(root, body.path)
    except files_store.PathError as exc:
        raise _bad_path(exc) from exc
    if not os.path.exists(target):
        raise HTTPException(404, "path not found")
    importer = body.importer.strip().lower()
    try:
        if importer in ("tensorboard", "visualdl"):
            from ...sources import tensorboard_import, visualdl_import

            if not body.run.strip():
                raise HTTPException(
                    400, f"a {importer} import needs a run key")
            module = {"tensorboard": tensorboard_import,
                      "visualdl": visualdl_import}[importer]
            out = await module.import_path(
                conn, pid, body.run.strip(), target)
        elif importer in ("mlflow", "wandb", "swanlab"):
            from ...sources import mlflow_import, swanlab_import, wandb_import

            module = {"mlflow": mlflow_import, "wandb": wandb_import,
                      "swanlab": swanlab_import}[importer]
            out = await module.import_path(conn, pid, target, body.prefix)
        else:
            raise HTTPException(400, "unknown importer")
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(400, f"cannot import {body.path}: {exc}") from exc
    await audit_store.write(conn, who.user_id, "file.import", pid,
                            {"importer": importer, "path": body.path})
    await conn.commit()
    return {"importer": importer, "path": body.path, **out}
