"""Modal dialogs for Minecraft Launcher UI."""

from .cache_dialog import CacheDialog
from .crash_dialog import CrashDiagnosticsDialog
from .dependency_install import DependencyInstallDialog
from .java_runtime import JavaRuntimeDialog
from .ms_login import MicrosoftLoginDialog
from .update_dialog import UpdateDialog
from .version_manager import VersionManagerDialog
from .version_profile import VersionProfileDialog

__all__ = [
    "CacheDialog",
    "CrashDiagnosticsDialog",
    "DependencyInstallDialog",
    "JavaRuntimeDialog",
    "MicrosoftLoginDialog",
    "UpdateDialog",
    "VersionManagerDialog",
    "VersionProfileDialog",
]
