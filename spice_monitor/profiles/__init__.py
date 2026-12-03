# SPDX-License-Identifier: AGPL-3.0-or-later

"""Pipeline profiles. Importing this package registers built-in presets."""
from . import registry
from .base import Profile

__all__ = ["Profile", "registry"]
