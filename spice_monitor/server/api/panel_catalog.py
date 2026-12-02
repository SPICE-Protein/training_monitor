# SPDX-License-Identifier: AGPL-3.0-or-later

"""Panel catalogue and presets."""
from __future__ import annotations
from fastapi import APIRouter, Depends
from ...auth import rbac
from .. import panels
from .access import principal

router = APIRouter()

# ------------------------------------------------------------------ panels
@router.get("/panels")
async def panel_catalog(who: rbac.Principal = Depends(principal)):
    return {"panels": panels.catalog()}


@router.get("/panels/presets")
async def panel_presets(who: rbac.Principal = Depends(principal)):
    """The dashboard presets a new project can start from."""
    return {"presets": panels.presets()}
