# SPDX-License-Identifier: AGPL-3.0-or-later

"""TensorBoard, VisualDL, MLflow, W&B and SwanLab imports."""
from __future__ import annotations
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession
from ...auth import rbac
from .schemas import ImportIn, MlflowIn
from .access import _project, db, principal

router = APIRouter()

# ----------------------------------------------------------------- import
@router.post("/projects/{pid}/import/tensorboard", status_code=201)
async def import_tensorboard(pid: str, body: ImportIn,
                             who: rbac.Principal = Depends(principal),
                             conn: AsyncSession = Depends(db)):
    """Read event files from a path on the server and store their scalars.

    The path is on the host, so this needs manage rights: a project guest can
    read the dashboard and never the filesystem.
    """
    from ...sources import tensorboard_import

    await _project(conn, who, pid, "manage")
    try:
        return await tensorboard_import.import_path(conn, pid, body.run,
                                                    body.path)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(400, f"cannot import {body.path}: {exc}") from exc


@router.post("/projects/{pid}/import/visualdl", status_code=201)
async def import_visualdl(pid: str, body: ImportIn,
                          who: rbac.Principal = Depends(principal),
                          conn: AsyncSession = Depends(db)):
    """Read vdlrecords files from a path on the server and store their scalars."""
    from ...sources import visualdl_import

    await _project(conn, who, pid, "manage")
    try:
        return await visualdl_import.import_path(conn, pid, body.run,
                                                 body.path)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(400, f"cannot import {body.path}: {exc}") from exc


async def _import_source(conn, who, pid: str, body: MlflowIn,
                         module) -> dict:
    await _project(conn, who, pid, "manage")
    try:
        return await module.import_path(conn, pid, body.path, body.prefix)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(400, f"cannot import {body.path}: {exc}") from exc


@router.post("/projects/{pid}/import/mlflow", status_code=201)
async def import_mlflow(pid: str, body: MlflowIn,
                        who: rbac.Principal = Depends(principal),
                        conn: AsyncSession = Depends(db)):
    """Import an MLflow JSON dump or a file-store directory from the host."""
    from ...sources import mlflow_import

    return await _import_source(conn, who, pid, body, mlflow_import)


@router.post("/projects/{pid}/import/wandb", status_code=201)
async def import_wandb(pid: str, body: MlflowIn,
                        who: rbac.Principal = Depends(principal),
                        conn: AsyncSession = Depends(db)):
    from ...sources import wandb_import

    return await _import_source(conn, who, pid, body, wandb_import)


@router.post("/projects/{pid}/import/swanlab", status_code=201)
async def import_swanlab(pid: str, body: MlflowIn,
                        who: rbac.Principal = Depends(principal),
                        conn: AsyncSession = Depends(db)):
    from ...sources import swanlab_import

    return await _import_source(conn, who, pid, body, swanlab_import)
