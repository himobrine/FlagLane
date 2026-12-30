"""CTFd platform adapter (stdlib only).

Environment contract:
    CTFD_URL    base URL, e.g. https://ctf.example.com
    CTFD_TOKEN  API token (Authorization: Token <token>)

The token is read from the environment in the external submit process and is
never printed, logged, stored in facts, or returned in summaries.
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

from platforms import AdapterError, redact

RESULT_ENUM = ("accepted", "rejected", "duplicate", "rate_limited", "error")

_STATUS_MAP = {
    "correct": "accepted",
    "already_solved": "duplicate",
    "duplicate": "duplicate",
    "incorrect": "rejected",
    "paused": "rate_limited",
    "ratelimited": "rate_limited",
    "rate_limited": "rate_limited",
}


def _retry_after(headers) -> float | None:
    if headers is None:
        return None
    value = headers.get("Retry-After")
    if value is None:
        return None
    try:
        return max(0.0, float(str(value).strip()))
    except ValueError:
        return None


class CTFDAdapter:
    name = "ctfd"
    timeout = 10

    def __init__(self, *, base_url: str | None = None, token: str | None = None,
                 timeout: float | None = None):
        self.base_url = (base_url or os.environ.get("CTFD_URL") or "").strip().rstrip("/")
        self._token = (token if token is not None else os.environ.get("CTFD_TOKEN") or "").strip()
        if timeout is not None:
            self.timeout = float(timeout)
        if not self.base_url:
            raise AdapterError("CTFD_URL 未设置")
        if not self._token:
            raise AdapterError("CTFD_TOKEN 未设置")
        parsed = urllib.parse.urlparse(self.base_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise AdapterError("CTFD_URL 必须是 http(s) URL")

    def _summary(self, text: str, http_status: int | None = None) -> str:
        clean = redact(str(text or ""), [self._token])
        clean = re.sub(r"\s+", " ", clean).strip()
        if len(clean) > 200:
            clean = clean[:197] + "..."
        if http_status is not None and not clean:
            clean = f"http {http_status}"
        return clean

    def submit_flag(self, challenge_id, flag: str) -> dict:
        url = f"{self.base_url}/api/v1/challenges/attempt"
        payload = json.dumps({"challenge_id": challenge_id, "submission": flag}).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=payload,
            method="POST",
            headers={
                "Authorization": f"Token {self._token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                http_status = resp.status
                body = resp.read(4096).decode("utf-8", errors="replace")
                retry_after = _retry_after(resp.headers)
            try:
                obj = json.loads(body)
            except json.JSONDecodeError:
                obj = None
            data = (obj or {}).get("data") if isinstance(obj, dict) else None
            raw_status = str((data or {}).get("status") or "").lower() if isinstance(data, dict) else ""
            result = _STATUS_MAP.get(raw_status)
            if result is None:
                if http_status == 429:
                    result = "rate_limited"
                elif http_status >= 400:
                    result = "error"
                elif isinstance(obj, dict) and obj.get("success") is False:
                    result = "error"
                else:
                    result = "error"
            message = ""
            if isinstance(data, dict):
                message = str(data.get("message") or "")
            if not message and isinstance(obj, dict):
                message = str(obj.get("message") or "")
            if not message and raw_status:
                message = raw_status
            return {
                "result": result,
                "response_summary": self._summary(message or raw_status or body, http_status),
                "http_status": http_status,
                "retry_after": retry_after,
            }
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read(4096).decode("utf-8", errors="replace")
            except Exception:
                body = ""
            finally:
                try:
                    exc.close()
                except Exception:
                    pass
            retry_after = _retry_after(exc.headers)
            if exc.code == 429:
                result = "rate_limited"
            else:
                result = "error"
            summary = ""
            try:
                obj = json.loads(body)
                if isinstance(obj, dict):
                    summary = str(obj.get("message") or json.dumps(obj, ensure_ascii=False))
            except Exception:
                summary = body
            summary = summary or f"http {exc.code}"
            return {
                "result": result,
                "response_summary": self._summary(f"http {exc.code}: {summary}", exc.code),
                "http_status": int(exc.code),
                "retry_after": retry_after,
            }
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return {
                "result": "error",
                "response_summary": self._summary(f"network error: {exc}"),
                "http_status": None,
                "retry_after": None,
            }
