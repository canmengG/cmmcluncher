"""Per-user configuration helpers shared by the UI and the CLI.

The file lives next to the existing launcher config (``config.json``).  It is
deliberately tiny and dependency-free; secrets such as the Microsoft refresh
token are *not* stored here (see :mod:`mc_launcher.core.secure_store`).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from .content.dependencies import (
    DEFAULT_DEP_MAX_DEPTH,
    DEFAULT_DEP_OPTIONAL_MODE,
    DEFAULT_DEP_REQUIRED_MODE,
    DependencyPolicy,
    clamp_dep_max_depth,
    normalize_dep_optional_mode,
    normalize_dep_required_mode,
)
from .profiles import (
    DEFAULT_LAUNCH_PRESET,
    GlobalLaunchSettings,
    normalize_launch_preset,
)
from .storage import app_data_dir

ENV_CLIENT_ID = "MC_LAUNCHER_MS_CLIENT_ID"
CONFIG_NAME = "config.json"


def config_path() -> Path:
    return app_data_dir() / CONFIG_NAME


def load_config() -> dict:
    try:
        with config_path().open("r", encoding="utf-8-sig") as file:
            data = json.load(file)
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def save_config(data: dict) -> None:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def saved_client_id() -> str:
    value = load_config().get("ms_client_id", "")
    return value.strip() if isinstance(value, str) else ""


def save_client_id(client_id: str) -> None:
    data = load_config()
    data["ms_client_id"] = client_id.strip()
    save_config(data)


def resolve_client_id(explicit: str | None = None) -> str:
    """Explicit argument > environment variable > saved config."""
    if explicit and explicit.strip():
        return explicit.strip()
    env = os.environ.get(ENV_CLIENT_ID, "").strip()
    if env:
        return env
    return saved_client_id()


def auto_check_updates_enabled() -> bool:
    """Return whether background update checks on startup are enabled."""
    value = load_config().get("auto_check_updates")
    if isinstance(value, bool):
        return value
    return True


def set_auto_check_updates(enabled: bool) -> None:
    """Persist the background update-check preference in config.json."""
    data = load_config()
    data["auto_check_updates"] = bool(enabled)
    save_config(data)


def ignored_update_version() -> str:
    """Return the version string skipped by the user, if any."""
    value = load_config().get("ignored_update_version", "")
    return value.strip() if isinstance(value, str) else ""


def set_ignored_update_version(version: str) -> None:
    """Persist the skipped release version string in config.json."""
    data = load_config()
    data["ignored_update_version"] = str(version or "").strip()
    save_config(data)


def launch_preset(config: dict | None = None) -> str:
    """Return the persisted global launch preset id."""
    data = config if isinstance(config, dict) else load_config()
    return normalize_launch_preset(data.get("launch_preset", DEFAULT_LAUNCH_PRESET))


def set_launch_preset(preset: str) -> None:
    """Persist the global launch preset id in config.json."""
    data = load_config()
    data["launch_preset"] = normalize_launch_preset(preset)
    save_config(data)


def auto_memory_enabled(config: dict | None = None) -> bool:
    """Return whether automatic game memory allocation is enabled."""
    data = config if isinstance(config, dict) else load_config()
    value = data.get("auto_memory")
    if isinstance(value, bool):
        return value
    return True


def set_auto_memory_enabled(enabled: bool) -> None:
    """Persist the automatic memory toggle in config.json."""
    data = load_config()
    data["auto_memory"] = bool(enabled)
    save_config(data)


def global_jvm_args(config: dict | None = None) -> str:
    """Return persisted global custom JVM args (used when preset is ``custom``)."""
    data = config if isinstance(config, dict) else load_config()
    value = data.get("global_jvm_args", "")
    return value.strip() if isinstance(value, str) else ""


def set_global_jvm_args(raw: str) -> None:
    """Persist global custom JVM args in config.json."""
    data = load_config()
    data["global_jvm_args"] = str(raw or "").strip()
    save_config(data)


def memory_optimize_on_launch_enabled(config: dict | None = None) -> bool:
    """Return whether pre-launch working-set memory optimization is enabled."""
    data = config if isinstance(config, dict) else load_config()
    value = data.get("memory_optimize_on_launch")
    if isinstance(value, bool):
        return value
    return True


def set_memory_optimize_on_launch_enabled(enabled: bool) -> None:
    """Persist the pre-launch memory optimization toggle in config.json."""
    data = load_config()
    data["memory_optimize_on_launch"] = bool(enabled)
    save_config(data)


def auto_java_enabled(config: dict | None = None) -> bool:
    """Return whether automatic per-version Java selection is enabled.

    Seamlessly reads legacy ``java_manual`` when ``auto_java`` is absent.
    """
    data = config if isinstance(config, dict) else load_config()
    value = data.get("auto_java")
    if isinstance(value, bool):
        return value
    legacy_manual = data.get("java_manual")
    if isinstance(legacy_manual, bool):
        return not legacy_manual
    return True


def set_auto_java_enabled(enabled: bool) -> None:
    """Persist ``auto_java`` (and mirror ``java_manual``) in config.json."""
    flag = bool(enabled)
    data = load_config()
    data["auto_java"] = flag
    data["java_manual"] = not flag
    save_config(data)


def load_global_launch_settings(config: dict | None = None) -> GlobalLaunchSettings:
    """Build a :class:`GlobalLaunchSettings` snapshot from ``config.json``."""
    data = config if isinstance(config, dict) else load_config()
    return GlobalLaunchSettings(
        preset=launch_preset(data),
        auto_memory=auto_memory_enabled(data),
        global_jvm_args=global_jvm_args(data),
        memory_optimize_on_launch=memory_optimize_on_launch_enabled(data),
    )


def save_global_launch_settings(settings: GlobalLaunchSettings) -> None:
    """Validate and persist all global launch settings to ``config.json``."""
    cleaned = settings.validated()
    data = load_config()
    data["launch_preset"] = cleaned.preset
    data["auto_memory"] = cleaned.auto_memory
    data["global_jvm_args"] = cleaned.global_jvm_args
    data["memory_optimize_on_launch"] = cleaned.memory_optimize_on_launch
    save_config(data)


def dep_required_mode(config: dict | None = None) -> str:
    """Return required-dependency handling mode (``auto`` or ``skip``)."""
    data = config if isinstance(config, dict) else load_config()
    return normalize_dep_required_mode(
        data.get("dep_required_mode", DEFAULT_DEP_REQUIRED_MODE)
    )


def set_dep_required_mode(mode: str) -> None:
    """Persist required-dependency handling mode in config.json."""
    data = load_config()
    data["dep_required_mode"] = normalize_dep_required_mode(mode)
    save_config(data)


def dep_optional_mode(config: dict | None = None) -> str:
    """Return optional-dependency handling mode (``skip``, ``auto``, or ``ask``)."""
    data = config if isinstance(config, dict) else load_config()
    return normalize_dep_optional_mode(
        data.get("dep_optional_mode", DEFAULT_DEP_OPTIONAL_MODE)
    )


def set_dep_optional_mode(mode: str) -> None:
    """Persist optional-dependency handling mode in config.json."""
    data = load_config()
    data["dep_optional_mode"] = normalize_dep_optional_mode(mode)
    save_config(data)


def auto_select_best_version_enabled(config: dict | None = None) -> bool:
    """Return whether content installs auto-select the best version without a popup."""
    data = config if isinstance(config, dict) else load_config()
    value = data.get("auto_select_best_version")
    if isinstance(value, bool):
        return value
    return True


def set_auto_select_best_version_enabled(enabled: bool) -> None:
    """Persist the auto-select-best-version toggle in config.json."""
    data = load_config()
    data["auto_select_best_version"] = bool(enabled)
    save_config(data)


def dep_max_depth(config: dict | None = None) -> int:
    """Return recursive dependency resolution max depth (1–5, default 3)."""
    data = config if isinstance(config, dict) else load_config()
    return clamp_dep_max_depth(data.get("dep_max_depth", DEFAULT_DEP_MAX_DEPTH))


def set_dep_max_depth(depth: int) -> None:
    """Persist recursive dependency resolution max depth in config.json."""
    data = load_config()
    data["dep_max_depth"] = clamp_dep_max_depth(depth)
    save_config(data)


def load_dependency_policy(config: dict | None = None) -> DependencyPolicy:
    """Build a :class:`DependencyPolicy` from ``config.json``."""
    data = config if isinstance(config, dict) else load_config()
    return DependencyPolicy(
        required_mode=dep_required_mode(data),
        optional_mode=dep_optional_mode(data),
        max_depth=dep_max_depth(data),
    ).validated()
