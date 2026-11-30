"""Backwards-compatible GUI facade forwarding to ``mc_launcher.ui``."""

from __future__ import annotations

from . import APP_NAME, APP_VERSION
from .content_tab import ContentTab
from .ui import LauncherApp, main, resource_path
from .ui.dialogs import (
    CacheDialog as _CacheDialog,
    CurseForgeKeyDialog as _CurseForgeKeyDialog,
    JavaLinksDialog as _JavaLinksDialog,
    JavaRuntimeDialog as _JavaRuntimeDialog,
    MicrosoftLoginDialog as _MicrosoftLoginDialog,
    VersionManagerDialog as _VersionManagerDialog,
    VersionProfileDialog as _VersionProfileDialog,
)

__all__ = [
    "APP_NAME",
    "APP_VERSION",
    "ContentTab",
    "LauncherApp",
    "main",
    "resource_path",
    "_CacheDialog",
    "_CurseForgeKeyDialog",
    "_JavaLinksDialog",
    "_JavaRuntimeDialog",
    "_MicrosoftLoginDialog",
    "_VersionManagerDialog",
    "_VersionProfileDialog",
]
