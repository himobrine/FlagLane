"""Platform adapters: optional auto-submit adapters + target/env hints.

Env hints (platforms.env) are platform-neutral: any unknown/custom platform
falls back to generic browser-MCP discovery, so no platform whitelist is needed.
Adapters are deterministic stdlib-only code; credentials are never logged or
stored in solve records.
"""
from __future__ import annotations

import importlib

from platforms.env import (
    ENV_ADAPTERS,
    EnvAdapter,
    get_env_adapter,
    list_env_adapters,
    normalize_platform,
    platform_info,
)

ADAPTERS = {
    "ctfd": ("platforms.ctfd", "CTFDAdapter"),
}


class AdapterError(RuntimeError):
    pass


def get_adapter(name: str):
    """Return the adapter class for a platform name, or raise AdapterError."""
    name = (name or "").strip().lower()
    if name not in ADAPTERS:
        raise AdapterError(f"unsupported platform: {name!r}")
    module_name, class_name = ADAPTERS[name]
    module = importlib.import_module(module_name)
    return getattr(module, class_name)


def redact(text: str, secrets: list[str]) -> str:
    """Remove credential values from a string before it is logged or stored."""
    out = str(text or "")
    for secret in secrets:
        if secret:
            out = out.replace(secret, "***")
    return out
