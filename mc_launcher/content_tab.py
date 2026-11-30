"""Backwards-compatible content tab facade forwarding to ``mc_launcher.ui``."""

from __future__ import annotations

from .ui.dialogs import CurseForgeKeyDialog, CurseForgeKeyDialog as _CurseForgeKeyDialog
from .ui.pages import ContentPage, ContentPage as ContentTab

__all__ = [
    "ContentPage",
    "ContentTab",
    "CurseForgeKeyDialog",
    "_CurseForgeKeyDialog",
]
