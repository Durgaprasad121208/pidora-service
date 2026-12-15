"""Detect whether each PDF page is vector (real text) or scanned (image only)."""
from __future__ import annotations

from pidora.core.models.pid import SourceKind


def page_source(pg) -> SourceKind:
    """Vector if the page has a useful amount of real text characters."""
    return SourceKind.vector if len([c for c in pg.chars if c["text"].strip()]) >= 30 else SourceKind.scanned
