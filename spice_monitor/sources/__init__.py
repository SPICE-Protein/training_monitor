# SPDX-License-Identifier: AGPL-3.0-or-later

"""Where metrics come from: watched directories, importers, HTTP ingest."""
from .manager import SourceManager, source_for

__all__ = ["SourceManager", "source_for"]
