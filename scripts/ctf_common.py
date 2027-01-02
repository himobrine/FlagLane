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

FACT_TYPES = ("host", "service", "cred", "vuln", "loot", "flag", "note", "submission_result")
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
    "scheduler": {
        "max_lanes_total": 4,
        "max_hypothesis_lanes": 3,
        "default_task_timeout_min": 20,
        "default_lane_timeout_min": 3,
        "max_retries": 1,
        "cooldown_seconds": 60,
        "default_direction_quota": 2,
        "direction_quota": {
            "web": 2,
            "pwn": 2,
            "reverse": 2,
            "crypto": 2,
            "forensics": 2,
            "misc": 2,
        },
        "poll_seconds": 0.2,
        "command_template": "",
        "env_slots": 1,
        "attachment_slots": 4,
        "env_slots_source": "default",
        "lane_ttl_min": 20,
        "throttle_max_lanes": 1,
        "parallelism": {
            "mode": "auto",
            "load_sampler": {
                "interval_seconds": 5,
                "window_seconds": 30,
            },
            "attachment_load_thresholds": {
                "cpu_percent": 85,
                "memory_percent": 80,
            },
            "resume_margin_percent": 10,
            "cooldown_seconds": 30,
            "heartbeat_seconds": 30,
            "summary_max_tokens": 200,
        },
        "human_gate": {
            "triggers": ["stall", "loop", "resource", "human_verify", "human_info"],
            "max_per_problem": 1,
            "timeout_minutes": 15,
            "timeout_action": "park",
        },
        "drift": {
            "no_new_fact_progress_events": 5,
            "loop_repeat_threshold": 3,
            "oscillation_rounds": 2,
            "resource_multiplier": 2.0,
            "baseline": "default_lane_timeout_min",
            "missing_report_seconds": 90,
            "silent_lane_seconds": 120,
            "reread_threshold": 3,
        },
    },
    "model_probe": {
        "candidates": [],
        "cooldown_base_seconds": 60,
        "cooldown_max_seconds": 900,
        "timeout_seconds": 10,
    },
    "auto_submit": {
        "enabled": False,
        "mode": "confirm",
        "platform_whitelist": ["ctfd"],
        "require_check_solve_pass": True,
        "min_confidence": "high",
        "allowed_basis": ["direct_exec", "external"],
        "max_attempts_per_challenge": 1,
        "max_retries": 1,
        "cooldown_seconds": 60,
        "idempotency_key": "challenge_id+flag_hash",
        "rate_limit": {"per_minute": 6},
        "audit": True,
    },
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
    validate_scheduler_config(cfg)
    return cfg


ENV_SLOTS_SOURCES = ("default", "human_confirmed", "auto_suggested")
GATE_TRIGGERS = ("stall", "loop", "resource", "confidence", "human_verify", "human_info")
GATE_TIMEOUT_ACTIONS = ("park", "continue", "abort")


def validate_scheduler_config(cfg: dict) -> dict:
    """Validate the scheduler block; raise SystemExit on invalid values."""
    sched = cfg.get("scheduler")
    if not isinstance(sched, dict):
        raise SystemExit("[FAIL] ctf.config.json scheduler 必须是 object")
    errors: list[str] = []

    def _num(value, name, lo=None, hi=None):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            errors.append(f"{name} 必须是数字")
            return
        if lo is not None and value < lo:
            errors.append(f"{name} 必须 >= {lo}")
        if hi is not None and value > hi:
            errors.append(f"{name} 必须 <= {hi}")

    if sched.get("env_slots_source") not in ENV_SLOTS_SOURCES:
        errors.append(f"env_slots_source 必须是 {'/'.join(ENV_SLOTS_SOURCES)}")
    _num(sched.get("env_slots"), "env_slots", lo=1)
    _num(sched.get("attachment_slots"), "attachment_slots", lo=1)
    _num(sched.get("lane_ttl_min"), "lane_ttl_min", lo=0.1)
    _num(sched.get("throttle_max_lanes"), "throttle_max_lanes", lo=1)

    para = sched.get("parallelism")
    if not isinstance(para, dict):
        errors.append("parallelism 必须是 object")
    else:
        sampler = para.get("load_sampler")
        if not isinstance(sampler, dict):
            errors.append("parallelism.load_sampler 必须是 object")
        else:
            _num(sampler.get("interval_seconds"), "parallelism.load_sampler.interval_seconds", lo=0.1)
            _num(sampler.get("window_seconds"), "parallelism.load_sampler.window_seconds", lo=0.1)
        thresholds = para.get("attachment_load_thresholds")
        if not isinstance(thresholds, dict):
            errors.append("parallelism.attachment_load_thresholds 必须是 object")
        else:
            _num(thresholds.get("cpu_percent"), "attachment_load_thresholds.cpu_percent", lo=1, hi=100)
            _num(thresholds.get("memory_percent"), "attachment_load_thresholds.memory_percent", lo=1, hi=100)
        _num(para.get("resume_margin_percent"), "parallelism.resume_margin_percent", lo=0, hi=100)
        _num(para.get("cooldown_seconds"), "parallelism.cooldown_seconds", lo=0)
        _num(para.get("summary_max_tokens"), "parallelism.summary_max_tokens", lo=20)

    gate = sched.get("human_gate")
    if not isinstance(gate, dict):
        errors.append("human_gate 必须是 object")
    else:
        triggers = gate.get("triggers")
        if not isinstance(triggers, list) or not triggers or any(t not in GATE_TRIGGERS for t in triggers):
            errors.append(f"human_gate.triggers 必须是 {'/'.join(GATE_TRIGGERS)} 的非空子集")
        _num(gate.get("max_per_problem"), "human_gate.max_per_problem", lo=0)
        _num(gate.get("timeout_minutes"), "human_gate.timeout_minutes", lo=0)
        if gate.get("timeout_action") not in GATE_TIMEOUT_ACTIONS:
            errors.append(f"human_gate.timeout_action 必须是 {'/'.join(GATE_TIMEOUT_ACTIONS)}")

    drift = sched.get("drift")
    if not isinstance(drift, dict):
        errors.append("drift 必须是 object")
    else:
        _num(drift.get("no_new_fact_progress_events"), "drift.no_new_fact_progress_events", lo=1)
        _num(drift.get("loop_repeat_threshold"), "drift.loop_repeat_threshold", lo=2)
        _num(drift.get("oscillation_rounds"), "drift.oscillation_rounds", lo=1)
        _num(drift.get("resource_multiplier"), "drift.resource_multiplier", lo=1)
        _num(drift.get("missing_report_seconds"), "drift.missing_report_seconds", lo=1)
        _num(drift.get("silent_lane_seconds"), "drift.silent_lane_seconds", lo=1)
        _num(drift.get("reread_threshold"), "drift.reread_threshold", lo=2)

    if errors:
        raise SystemExit("[FAIL] ctf.config.json scheduler 配置非法：" + "; ".join(errors))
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
    return bool(re.match(r"^(host|service|cred|vuln|loot|flag|note|submission_result)-\d{3,}$", value or ""))


_FLAG_FORMAT_RE = re.compile(r"^\s*[-*]?\s*flag\s*格式\s*[:：]\s*(.*)$", re.IGNORECASE)
UNKNOWN_FLAG_FORMATS = {"", "unknown", "未知", "?", "待定", "n/a", "none", "unknown/待定"}


def parse_flag_format(brief_text: str) -> str | None:
    """Return the value after `- flag 格式：` in 00-brief.md, or None."""
    for line in (brief_text or "").splitlines():
        m = _FLAG_FORMAT_RE.match(line)
        if m:
            return m.group(1).strip().strip("`'\"").strip()
    return None


def _format_is_unknown(fmt: str | None) -> bool:
    if fmt is None:
        return True
    low = fmt.strip().lower()
    if low in UNKNOWN_FLAG_FORMATS:
        return True
    if low.startswith("unknown") or low.startswith("未知"):
        return True
    return False


def check_flag_format(fmt: str | None, candidate: str) -> tuple[str, str]:
    """Validate a candidate flag against the declared brief format.

    Returns (status, message):
      match      candidate matches the declared template
      mismatch   candidate violates prefix/brace/separator shape
      unchecked  format missing or unknown
      unverified format present but not a recognizable `PREFIX{...}` template
    """
    candidate = (candidate or "").strip()
    if _format_is_unknown(fmt):
        return "unchecked", f"flag 格式未填/unknown（{fmt or 'missing'}），无法校验答案形状"
    fmt = (fmt or "").strip()
    if "{" not in fmt or "}" not in fmt:
        return "unverified", f"flag 格式不是 PREFIX{{...}} 模板：{fmt}"
    prefix = fmt.split("{", 1)[0].strip()
    inner_fmt = fmt.split("{", 1)[1].split("}", 1)[0]
    if not prefix:
        return "unverified", f"flag 格式缺少前缀：{fmt}"
    if not (candidate.startswith(prefix + "{") and candidate.endswith("}")):
        return "mismatch", f"候选与格式 {fmt} 不匹配（期望前缀 {prefix}{{...}}）"
    inner = candidate[len(prefix) + 1 : -1]
    if any(ch in inner for ch in "{}"):
        return "mismatch", f"候选花括号形状非法（{fmt}）"
    for sep in ("#", "|", "/"):
        expected = inner_fmt.count(sep)
        if expected and inner.count(sep) != expected:
            return "mismatch", f"候选缺少/多出分隔符 {sep!r}（格式 {fmt}）"
    return "match", f"候选匹配 flag 格式 {fmt}"