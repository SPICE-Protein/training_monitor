# SPDX-License-Identifier: AGPL-3.0-or-later

"""Pipeline profiles and the source types they provide."""
from __future__ import annotations
from fastapi import APIRouter, Depends
from ...auth import rbac
from ...profiles import registry as profiles
from ...sources import registry as sources
from .access import principal

router = APIRouter()


@router.get("/profiles")
async def list_profiles(who: rbac.Principal = Depends(principal)):
    """What each project kind labels, drives and offers in the wizard."""
    return {"profiles": profiles.schema()}


@router.get("/sources")
async def list_sources(who: rbac.Principal = Depends(principal)):
    """Every source type, including the ones a profile contributes."""
    return {"sources": sources.schema()}
