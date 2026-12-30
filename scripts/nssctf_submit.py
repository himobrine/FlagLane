#!/usr/bin/env python3
"""NSSCTF 提交候选 flag 的人工脚本（确定性；仅由人显式触发）。

用法:
    python3 scripts/nssctf_submit.py <solve> [--pid PID] [--flag-file PATH] [--yes] [--dry-run]

契约:
    - 默认需要人工确认（--yes 或交互 y）；--dry-run 只打印不提交。
    - 可由人从仓库根目录运行；agent/leader 不得自动执行本脚本，也不得读取 token。
    - 凭据只从 ~/.ctf-tools/nssctf_rtoken / NSSCTF_RTOKEN / --token-file 读取；
      缺失时才允许回退到 ~/.ctf-tools/nssctf_cred.json 或 NSSCTF_USERNAME/PASSWORD
      登录并换取 cookie。凭据永不打印、永不写入 solve/日志/事实。
    - 结果写 state/events.jsonl 的 submit_result 事件、submission_result fact、
      journal.md 四字段块。不写 solve flag.txt。
"""
from __future__ import annotations

import argparse
import hashlib
import http.cookiejar
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
ROOT = SCRIPTS_DIR.parent
sys.path.insert(0, str(SCRIPTS_DIR))

import events as events_mod  # noqa: E402
import factgraph  # noqa: E402

DEFAULT_BASE_URL = "https://www.nssctf.cn"
DEFAULT_TOKEN_FILE = Path.home() / ".ctf-tools" / "nssctf_rtoken"
DEFAULT_CRED_FILE = Path.home() / ".ctf-tools" / "nssctf_cred.json"
CODE_LABEL = {
    200: "accepted",
    203: "already_solved",
    204: "rejected",
    202: "not_submittable",
    429: "rate_limited",
    201: "unauthorized",
}


class SubmitError(RuntimeError):
    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


def _redact(text: str, secrets: list[str]) -> str:
    out = str(text or "")
    for secret in secrets:
        if secret:
            out = out.replace(secret, "***")
    return out


def resolve_solve(p: str) -> Path:
    cand = Path(p)
    if cand.is_dir():
        return cand.resolve()
    cand = ROOT / "solves" / p
    if cand.is_dir():
        return cand.resolve()
    return cand


def resolve_pid(solve: Path, cli: str | None) -> int:
    if cli:
        return int(re.sub(r"\D", "", cli) or cli)
    meta = solve / "state" / "platform.json"
    if meta.is_file():
        try:
            m = json.loads(meta.read_text(encoding="utf-8"))
            if m.get("problem_id"):
                return int(m["problem_id"])
        except Exception:
            pass
    m = re.match(r"^nssctf-(\d+)-", solve.name)
    if m:
        return int(m.group(1))
    raise SystemExit(f"无法确定题号，请用 --pid：{solve}")


def append_journal(solve: Path, *, phenomenon: str, judgement: str, action: str, result: str) -> None:
    path = solve / "journal.md"
    block = (f"现象：{phenomenon}\n判断：{judgement}\n动作：{action}\n结果：{result}\n")
    old = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
    if old and not old.endswith("\n"):
        old += "\n"
    if old and not old.endswith("\n\n"):
        old += "\n"
    path.write_text(old + block, encoding="utf-8")


class NssSession:
    """Minimal stdlib HTTP client used only by the human-run submit script."""

    def __init__(self, base_url: str = DEFAULT_BASE_URL, *, timeout: float = 20.0):
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self.timeout = float(timeout)
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))
        self._secrets: list[str] = []

    def add_secret(self, value: str | None) -> None:
        if value and value not in self._secrets:
            self._secrets.append(str(value))

    def redact(self, text: str) -> str:
        return _redact(text, self._secrets)

    def set_cookie(self, value: str) -> None:
        """Seed both historical cookie names used by NSSCTF deployments."""
        if not value:
            return
        self.add_secret(value)
        for name in ("token", "rtoken"):
            cookie = http.cookiejar.Cookie(
                version=0, name=name, value=value, port=None, port_specified=False,
                domain=urllib.parse.urlparse(self.base_url).hostname or "",
                domain_specified=False, domain_initial_dot=False,
                path="/", path_specified=True, secure=self.base_url.startswith("https://"),
                expires=None, discard=True, comment=None, comment_url=None,
                rest={}, rfc2109=False,
            )
            self.jar.set_cookie(cookie)

    def cookie_value(self) -> str | None:
        for cookie in self.jar:
            if cookie.name in ("rtoken", "token") and cookie.value:
                return cookie.value
        return None

    def request(self, path: str, *, method: str = "GET", json_body: dict | None = None,
                form_body: dict | None = None, extra_headers: dict | None = None) -> dict:
        url = f"{self.base_url}{path}"
        headers = {
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) nssctf_submit/1.0",
            "Referer": f"{self.base_url}/",
            "Origin": self.base_url,
        }
        data = None
        if json_body is not None:
            data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        elif form_body is not None:
            data = urllib.parse.urlencode(form_body).encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        headers.update(extra_headers or {})
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with self.opener.open(req, timeout=self.timeout) as resp:
                raw = resp.read(1_000_000).decode("utf-8", errors="replace")
                status = int(resp.status)
        except urllib.error.HTTPError as exc:
            try:
                raw = exc.read(200_000).decode("utf-8", errors="replace")
            except Exception:
                raw = ""
            status = int(exc.code)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise SubmitError(self.redact(f"network error: {exc}"), code=None) from exc
        try:
            obj = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError:
            obj = {"raw": raw[:200]}
        code = status
        if isinstance(obj, dict):
            api_code = obj.get("code")
            if isinstance(api_code, int) and api_code != 200:
                code = api_code
            elif status == 200 and isinstance(api_code, int):
                code = api_code
        if status >= 400 or (isinstance(obj, dict) and obj.get("code") not in (None, 200)):
            message = ""
            if isinstance(obj, dict):
                message = str(obj.get("message") or obj.get("msg") or "")
            if not message:
                message = raw[:200]
            raise SubmitError(self.redact(message or f"http {status}"), code=code)
        return obj if isinstance(obj, dict) else {"data": obj}

    def login(self, username: str, password: str) -> str:
        self.add_secret(username)
        self.add_secret(password)
        obj = self.request(
            "/api/user/login/",
            method="POST",
            form_body={"username": username, "password": password},
        )
        data = obj.get("data") if isinstance(obj.get("data"), dict) else {}
        token = str(data.get("token") or data.get("rtoken") or obj.get("token") or "")
        if token:
            self.set_cookie(token)
        else:
            token = self.cookie_value() or ""
        if not token:
            raise SubmitError("登录成功响应中未找到 token/cookie")
        return token


def _read_token_file(path: Path) -> str:
    if path.is_file():
        return path.read_text(encoding="utf-8", errors="replace").strip()
    return ""


def _cred_from_file(path: Path) -> tuple[str, str]:
    if not path.is_file():
        return "", ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SubmitError(f"凭据文件不可读：{exc}") from exc
    if not isinstance(data, dict):
        return "", ""
    return str(data.get("username") or ""), str(data.get("password") or "")


def _persist_token(path: Path, token: str) -> None:
    if not token or not path:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(token + "\n", encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except OSError:
        pass


def connect(a) -> NssSession:
    """Create an authenticated session without ever echoing credentials."""
    base_url = (a.base_url or os.environ.get("NSSCTF_BASE_URL") or DEFAULT_BASE_URL).strip()
    session = NssSession(base_url, timeout=a.timeout)
    token = (os.environ.get("NSSCTF_RTOKEN") or "").strip()
    source = "env" if token else ""
    token_file = Path(a.token_file).expanduser() if a.token_file else DEFAULT_TOKEN_FILE
    if not token:
        token = _read_token_file(token_file)
        source = "token_file" if token else ""
    if token:
        session.set_cookie(token)
        return session

    username = (os.environ.get("NSSCTF_USERNAME") or "").strip()
    password = os.environ.get("NSSCTF_PASSWORD") or ""
    if not username or not password:
        cred_file = Path(a.cred_file).expanduser() if a.cred_file else DEFAULT_CRED_FILE
        username, password = _cred_from_file(cred_file)
    if not username or not password:
        raise SubmitError(
            "缺少 NSSCTF 凭据：请设置 NSSCTF_RTOKEN、写入 ~/.ctf-tools/nssctf_rtoken，"
            "或提供 ~/.ctf-tools/nssctf_cred.json（username/password）"
        )
    token = session.login(username, password)
    session.add_secret(token)
    _persist_token(token_file, token)
    return session


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("solve")
    ap.add_argument("--pid", default=None)
    ap.add_argument("--flag-file", default=None)
    ap.add_argument("--yes", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--open", action="store_true", help="提交前先 POST /api/problem/docker/<pid>/open/ 开启题目/环境")
    ap.add_argument("--base-url", default=None, help="平台基址（默认 https://www.nssctf.cn）")
    ap.add_argument("--token-file", default=None, help="rtoken 文件（默认 ~/.ctf-tools/nssctf_rtoken）")
    ap.add_argument("--cred-file", default=None, help="用户名/密码 JSON（默认 ~/.ctf-tools/nssctf_cred.json）")
    ap.add_argument("--timeout", type=float, default=20.0)
    a = ap.parse_args()

    solve = resolve_solve(a.solve)
    if not solve.is_dir():
        print(f"[FAIL] 目录不存在：{solve}")
        return 1
    pid = resolve_pid(solve, a.pid)
    flag_file = Path(a.flag_file) if a.flag_file else solve / "flag.txt"
    if not flag_file.is_file():
        print(f"[FAIL] flag 文件不存在：{flag_file}")
        return 1
    flag = flag_file.read_text(encoding="utf-8", errors="replace").strip()
    if not flag:
        print("[FAIL] flag 为空")
        return 1

    if a.dry_run:
        print(f"[dry-run] 将提交 solve={solve.name} pid={pid} flag_len={len(flag)}")
        return 0
    if not a.yes:
        if sys.stdin.isatty():
            ans = input(f"提交 {solve.name} -> NSSCTF {pid} flag？[y/N] ").strip().lower()
            if ans not in ("y", "yes"):
                print("已取消：未提交。")
                return 2
        else:
            print("需要人工确认：非交互环境请显式加 --yes。未提交。")
            return 2

    try:
        session = connect(a)
    except SubmitError as exc:
        print(f"登入失败：{exc}")
        return 1

    if a.open:
        try:
            detail = session.request(f"/api/problem/v2/{pid}/").get("data") or {}
            price = ((detail.get("open_quote") or {}).get("price")) if isinstance(detail, dict) else 0
            session.request(
                f"/api/problem/docker/{pid}/open/",
                method="POST",
                json_body={"type": 0, "expected_price": price or 0},
            )
            print(f"opened pid={pid} expected_price={price or 0}")
        except SubmitError as exc:
            print(f"[warn] 开启题目失败：{session.redact(str(exc))[:200]}")

    result = "error"
    summary = ""
    try:
        obj = session.request(
            f"/api/problem/submit/{pid}/",
            method="POST",
            json_body={"flag": flag},
        )
        result = "accepted"
        data = obj.get("data")
        summary = session.redact(json.dumps(data if data is not None else obj, ensure_ascii=False))[:200]
    except SubmitError as exc:
        code = exc.code
        result = CODE_LABEL.get(code, f"error_code_{code}") if code is not None else "error"
        if code == 203:
            result = "already_solved"
        summary = session.redact(str(exc))[:200]

    rotated = session.cookie_value()
    if rotated and (a.token_file or not os.environ.get("NSSCTF_RTOKEN")):
        token_file = Path(a.token_file).expanduser() if a.token_file else DEFAULT_TOKEN_FILE
        _persist_token(token_file, rotated)

    flag_hash = hashlib.sha256(flag.encode()).hexdigest()[:16]
    print(f"submit pid={pid} result={result} flag_len={len(flag)} flag_hash={flag_hash}")
    print(f"response: {summary}")

    try:
        events_mod.emit_event(
            solve, "submit_result", actor="nssctf_submit",
            payload={"platform": "nssctf", "problem_id": pid, "result": result,
                     "flag_hash": flag_hash, "flag_len": len(flag),
                     "response_summary": summary},
            status="ok" if result in ("accepted", "already_solved") else "error",
        )
    except Exception:
        pass
    try:
        factgraph.add_fact(
            solve, "submission_result",
            f"submit:nssctf:{pid} -> {result}",
            f"platform=nssctf problem_id={pid} result={result} flag_hash={flag_hash} response_summary={summary}",
            tags=["platform:nssctf", f"result:{result}", f"challenge:{pid}"],
            confidence="high", basis="external", by="nssctf_submit",
        )
    except Exception as exc:
        print(f"[warn] fact 写入失败：{exc}")
    append_journal(
        solve,
        phenomenon=f"向 NSSCTF 提交 flag（pid={pid}, flag_hash={flag_hash}）",
        judgement=f"提交结果 {result}",
        action="python3 scripts/nssctf_submit.py ... --yes（由人工 shell 显式执行）",
        result=f"{result}; {summary}",
    )
    return 0 if result in ("accepted", "already_solved") else 1


if __name__ == "__main__":
    sys.exit(main())
