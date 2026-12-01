"""Modal dialogs for Minecraft Launcher UI."""

from .cache_dialog import CacheDialog
from .cf_key import CurseForgeKeyDialog
from .crash_dialog import CrashDiagnosticsDialog
from .java_links import JavaLinksDialog
from .java_runtime import JavaRuntimeDialog
from .ms_login import MicrosoftLoginDialog
from .update_dialog import UpdateDialog
from .version_manager import VersionManagerDialog
from .version_profile import VersionProfileDialog

__all__ = [
    "CacheDialog",
    "CrashDiagnosticsDialog",
    "CurseForgeKeyDialog",
    "JavaLinksDialog",
    "JavaRuntimeDialog",
    "MicrosoftLoginDialog",
    "UpdateDialog",
    "VersionManagerDialog",
    "VersionProfileDialog",
]
