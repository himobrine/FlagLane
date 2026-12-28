#!/usr/bin/env python3
"""Shared helpers for the CTF skill scripts.

Only the standard library is used: the pack must keep working on a bare Kali box.
"""
from __future__ import annotations

import copy
import json
import os
import re
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "ctf.config.json"

FACT_TYPES = ("host", "service", "cred", "vuln", "loot", "flag", "note")
CONF_LEVELS = ("high", "medium", "low")
CONF_BASES = ("direct_exec", "external", "inference")
STATUSES = ("active", "invalidated", "superseded", "needs_recheck")

DEFAULTS = {
    "solves_dir": "solves",
    "timebox_min": {
        "tactical": 10,
        "second_lane": 20,
        "strong_model": 30,
        "park": 45,
        "second_rollback_park": 30,
    },
    "strong_model_uses": [
        "vuln_confirm",
        "rev_path",
        "crypto_params",
        "rollback_rebase",
    ],
    "state_max_lines": 150,
    "facts_max_active": 60,
    "family_brief_max": 5,
    "fact_doc_max_bytes": 4096,
}


def _merge(base: dict, user: dict) -> dict:
    for k, v in user.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _merge(base[k], v)
        else:
            base[k] = v
    return base


def load_config() -> dict:
    cfg = copy.deepcopy(DEFAULTS)
    if CONFIG_PATH.is_file():
        try:
            user = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise SystemExit(f"[FAIL] {CONFIG_PATH} 不是合法 JSON：{exc}")
        if not isinstance(user, dict):
            raise SystemExit(f"[FAIL] {CONFIG_PATH} 顶层必须是 object")
        _merge(cfg, user)
    return cfg


def solves_root() -> Path:
    env = os.environ.get("CTF_SOLVES_ROOT")
    if env:
        return Path(env).expanduser().resolve()
    return (ROOT / str(load_config().get("solves_dir", "solves"))).resolve()


def resolve_solve(arg: str) -> Path:
    """Resolve a solve argument to an absolute path (does not require existence)."""
    p = Path(arg).expanduser()
    if p.is_absolute():
        return p.resolve()
    if p.is_dir():
        return p.resolve()
    candidate = ROOT / p
    if candidate.is_dir():
        return candidate.resolve()
    return (solves_root() / p).resolve()


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def stamp() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def unique_path(directory: Path, prefix: str, suffix: str = ".md") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{prefix}{suffix}"
    if not path.exists():
        return path
    n = 2
    while (directory / f"{prefix}-{n}{suffix}").exists():
        n += 1
    return directory / f"{prefix}-{n}{suffix}"


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def write_json(path: Path, obj) -> None:
    atomic_write_text(path, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def split_values(values) -> list[str]:
    """Flatten argparse lists and comma-separated values, drop empties."""
    out: list[str] = []
    for item in values or []:
        for part in str(item).replace("，", ",").split(","):
            part = part.strip()
            if part:
                out.append(part)
    return out


def parse_iso(value: str) -> datetime | None:
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def is_fact_id(value: str) -> bool:
    return bool(re.match(r"^(host|service|cred|vuln|loot|flag|note)-\d{3,}$", value or ""))