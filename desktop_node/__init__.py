from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from desktop_node.credentials import (
        CredentialStoreError,
        DesktopNodeCredentials,
        clear_credentials,
        default_credentials_path,
        load_credentials,
        save_credentials,
    )
    from desktop_node.installer import (
        DEFAULT_AGENT_DESKTOP_VERSION,
        InstallerError,
        InstallResult,
        install_agent_desktop,
        resolve_release_asset,
    )
    from desktop_node.worker import (
        DesktopNodeWorker,
        PairingError,
        build_ws_url,
        pair_with_server,
    )

_EXPORTS: dict[str, tuple[str, str]] = {
    "CredentialStoreError": ("desktop_node.credentials", "CredentialStoreError"),
    "DEFAULT_AGENT_DESKTOP_VERSION": ("desktop_node.installer", "DEFAULT_AGENT_DESKTOP_VERSION"),
    "DesktopNodeCredentials": ("desktop_node.credentials", "DesktopNodeCredentials"),
    "DesktopNodeWorker": ("desktop_node.worker", "DesktopNodeWorker"),
    "InstallResult": ("desktop_node.installer", "InstallResult"),
    "InstallerError": ("desktop_node.installer", "InstallerError"),
    "PairingError": ("desktop_node.worker", "PairingError"),
    "build_ws_url": ("desktop_node.worker", "build_ws_url"),
    "clear_credentials": ("desktop_node.credentials", "clear_credentials"),
    "default_credentials_path": ("desktop_node.credentials", "default_credentials_path"),
    "install_agent_desktop": ("desktop_node.installer", "install_agent_desktop"),
    "load_credentials": ("desktop_node.credentials", "load_credentials"),
    "pair_with_server": ("desktop_node.worker", "pair_with_server"),
    "resolve_release_asset": ("desktop_node.installer", "resolve_release_asset"),
    "save_credentials": ("desktop_node.credentials", "save_credentials"),
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr_name = target
    value = getattr(import_module(mod_name), attr_name)
    globals()[name] = value
    return value
