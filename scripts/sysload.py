#!/usr/bin/env python3
"""System load sampler + hysteresis gate for attachment lanes.

CPU percent = 1-minute loadavg / logical cpu count * 100
Memory percent = (MemTotal - MemAvailable) / MemTotal * 100

Pure stdlib; reader and clock are injectable for tests.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

PROC_LOADAVG = Path("/proc/loadavg")
PROC_MEMINFO = Path("/proc/meminfo")


def read_system() -> dict:
    """Read host load values from /proc (stdlib only).

    ``CTF_SYSLOAD_FILE`` may point at a JSON file with the same keys; it is a
    deterministic test hook (never used unless explicitly set).
    """
    override = os.environ.get("CTF_SYSLOAD_FILE")
    if override:
        try:
            data = json.loads(Path(override).expanduser().read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return {
                    "loadavg1": float(data.get("loadavg1", 0.0)),
                    "cpu_count": max(1, int(data.get("cpu_count", os.cpu_count() or 1))),
                    "mem_total_kb": int(data.get("mem_total_kb", 0)),
                    "mem_available_kb": int(
                        data.get("mem_available_kb", data.get("mem_total_kb", 0))
                    ),
                }
        except Exception:
            pass
    try:
        load1 = float(PROC_LOADAVG.read_text(encoding="utf-8").split()[0])
    except (OSError, ValueError, IndexError):
        load1 = 0.0
    cpu_count = os.cpu_count() or 1
    total_kb = available_kb = 0
    try:
        for line in PROC_MEMINFO.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("MemTotal:"):
                total_kb = int(line.split()[1])
            elif line.startswith("MemAvailable:"):
                available_kb = int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return {
        "loadavg1": load1,
        "cpu_count": max(1, int(cpu_count)),
        "mem_total_kb": total_kb,
        "mem_available_kb": available_kb,
    }


def sample(reader=None, now: float | None = None) -> dict:
    """Take one normalized sample: {"ts", "cpu_percent", "memory_percent"}."""
    raw = (reader or read_system)()
    cpu_count = max(1, int(raw.get("cpu_count") or 1))
    cpu = float(raw.get("loadavg1") or 0.0) / cpu_count * 100.0
    total = float(raw.get("mem_total_kb") or 0.0)
    avail = float(raw.get("mem_available_kb") or 0.0)
    mem = 0.0 if total <= 0 else max(0.0, (total - avail) / total * 100.0)
    ts = float(now if now is not None else time.time())
    return {
        "ts": ts,
        "cpu_percent": round(min(100.0, max(0.0, cpu)), 2),
        "memory_percent": round(min(100.0, max(0.0, mem)), 2),
    }


def prune(samples: list[dict], now: float, window_seconds: float) -> list[dict]:
    return [s for s in samples if now - float(s.get("ts", 0.0)) <= float(window_seconds) + 1e-9]


def evaluate(
    samples: list[dict],
    now: float,
    cfg: dict,
    blocked_since: float | None = None,
) -> dict:
    """Decide whether a new attachment lane may be granted.

    cfg is the scheduler.parallelism block. Returns:
        {"allowed": bool, "wait_reason": str|None, "blocked_since": float|None,
         "cpu_percent": float, "memory_percent": float, "retry_after_seconds": float}
    """
    sampler_cfg = cfg.get("load_sampler") or {}
    window = float(sampler_cfg.get("window_seconds", 30))
    recent = prune(samples, now, window)
    if not recent:
        recent = samples[-1:]
    if not recent:
        return {
            "allowed": True,
            "wait_reason": None,
            "blocked_since": blocked_since,
            "cpu_percent": 0.0,
            "memory_percent": 0.0,
            "retry_after_seconds": 0.0,
        }
    cpu = max(float(s.get("cpu_percent", 0.0)) for s in recent)
    mem = max(float(s.get("memory_percent", 0.0)) for s in recent)
    th = cfg.get("attachment_load_thresholds") or {}
    cpu_th = float(th.get("cpu_percent", 85))
    mem_th = float(th.get("memory_percent", 80))
    margin = float(cfg.get("resume_margin_percent", 10))
    cooldown = float(cfg.get("cooldown_seconds", 30))

    if cpu >= cpu_th or mem >= mem_th:
        return {
            "allowed": False,
            "wait_reason": "load_high",
            "blocked_since": blocked_since if blocked_since is not None else now,
            "cpu_percent": cpu,
            "memory_percent": mem,
            "retry_after_seconds": 0.0,
        }
    if blocked_since is not None:
        recovered = cpu < cpu_th - margin and mem < mem_th - margin
        remaining = cooldown - (now - blocked_since)
        if not recovered or remaining > 0:
            return {
                "allowed": False,
                "wait_reason": "load_high",
                "blocked_since": blocked_since,
                "cpu_percent": cpu,
                "memory_percent": mem,
                "retry_after_seconds": max(0.0, remaining) if recovered else 0.0,
            }
    return {
        "allowed": True,
        "wait_reason": None,
        "blocked_since": None,
        "cpu_percent": cpu,
        "memory_percent": mem,
        "retry_after_seconds": 0.0,
    }
