"""Platform adapters for the optional P2 auto-submit capability.

Adapters are deterministic stdlib-only code. They read credentials from the
environment at call time and never log or return the credential value.
"""
from __future__ import annotations

import importlib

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
