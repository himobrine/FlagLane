"""Generic environment/target adapters for every platform (including custom ones).

There is deliberately no platform whitelist: `platform` is a free-form string.
Known platforms only provide discovery hints (start / destroy controls, common
API shapes, verification ideas). Unknown/custom platforms fall back to the
generic browser-MCP recipe stored in `state/targets.json`.

The adapter never reads, stores or returns credentials. Browser auth stays in
Firefox MCP's persistent profile; shell auth stays in the caller's environment.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass


@dataclass(frozen=True)
class EnvAdapter:
    name: str
    display_name: str
    auth_mode: str
    auto_destroy: bool
    start_hints: tuple[str, ...]
    destroy_hints: tuple[str, ...]
    verify_hints: tuple[str, ...]
    notes: str

    def to_dict(self) -> dict:
        data = asdict(self)
        for key in ("start_hints", "destroy_hints", "verify_hints"):
            data[key] = list(data[key])
        return data


GENERIC_START_HINTS = (
    "开启环境", "启动环境", "启动靶机", "创建实例", "打开环境",
    "Start Target", "Start Environment", "Launch", "Deploy",
    "Create Instance", "New Instance", "Start",
)
GENERIC_DESTROY_HINTS = (
    "关闭环境", "停止环境", "销毁环境", "销毁靶机", "停止靶机",
    "释放环境", "删除实例", "结束实例",
    "Stop Target", "Stop Environment", "Destroy", "Stop",
    "Terminate", "Delete Instance", "Release", "Shutdown",
)
GENERIC_VERIFY_HINTS = (
    "page_state", "url_probe", "list_response",
)

GENERIC = EnvAdapter(
    name="generic",
    display_name="Generic / custom platform (browser discovery)",
    auth_mode="browser_mcp",
    auto_destroy=True,
    start_hints=GENERIC_START_HINTS,
    destroy_hints=GENERIC_DESTROY_HINTS,
    verify_hints=GENERIC_VERIFY_HINTS,
    notes=(
        "No platform assumptions: inspect the challenge page with Firefox MCP, "
        "click the semantic start control (or observe the page's own request), "
        "record the cleanup recipe (page URL + destroy control/endpoint/command), "
        "and verify destruction on the page/list/URL. Never store cookies or tokens."
    ),
)

ENV_ADAPTERS: dict[str, EnvAdapter] = {
    "generic": GENERIC,
    "ctf2": EnvAdapter(
        name="ctf2",
        display_name="CTF² / DASCTF practice ground",
        auth_mode="browser_mcp",
        auto_destroy=True,
        start_hints=("Start Target", "GET/POST /api/v1/practice/<pid>/challenges/<cid>/target/"),
        destroy_hints=(
            "Destroy target (Target Management)",
            "DELETE /api/v1/targets/<target_id>/",
        ),
        verify_hints=(
            "GET /api/v1/targets/my/non-competition/?status=running",
            "url_probe",
        ),
        notes=(
            "Call browser-context fetch via Firefox MCP; read the token from the "
            "page only inside browser_evaluate and never print/store it. "
            "Start endpoint may return 202 pending or 429; wait and poll the running list."
        ),
    ),
    "dasctf": "ctf2",  # alias resolved in get_env_adapter
    "nssctf": EnvAdapter(
        name="nssctf",
        display_name="NSSCTF",
        auth_mode="browser_mcp",
        auto_destroy=True,
        start_hints=("开启环境", "启动靶机", "Start"),
        destroy_hints=("关闭环境", "停止环境", "销毁环境", "释放环境"),
        verify_hints=("page_state", "url_probe", "list_response"),
        notes=(
            "Use the existing Firefox MCP login flow (no rtoken/API login). "
            "Prefer page controls; if the page uses an API, observe it in the page context."
        ),
    ),
    "ctfd": EnvAdapter(
        name="ctfd",
        display_name="CTFd (container plugin optional)",
        auth_mode="token_or_browser",
        auto_destroy=True,
        start_hints=("Start Instance", "Launch", "Deploy", "创建实例"),
        destroy_hints=("Stop Instance", "Destroy", "Delete", "停止实例"),
        verify_hints=("page_state", "url_probe", "list_response"),
        notes=(
            "Standard CTFd has no dynamic target API: mark env capability absent and "
            "treat external URLs as source=existing/user_provided. If a container "
            "plugin is present, discover its UI/request from the challenge page."
        ),
    ),
    "xctf": EnvAdapter(
        name="xctf",
        display_name="XCTF / 攻防世界 practice environment",
        auth_mode="browser_mcp",
        auto_destroy=True,
        start_hints=("开启实例", "启动环境", "Start Instance", "创建实例"),
        destroy_hints=("关闭实例", "销毁实例", "停止实例", "Release", "Destroy"),
        verify_hints=("page_state", "url_probe", "list_response"),
        notes="Use Firefox MCP; if the platform only auto-expires instances, record that evidence explicitly.",
    ),
    "buuctf": EnvAdapter(
        name="buuctf",
        display_name="BUUCTF",
        auth_mode="browser_mcp",
        auto_destroy=True,
        start_hints=("打开题目", "开启环境", "Start"),
        destroy_hints=("关闭环境", "停止环境", "销毁环境"),
        verify_hints=("page_state", "url_probe", "list_response"),
        notes=(
            "If the platform gives no controllable destroy entry, record "
            "cleanup.kind=manual and status=manual_cleanup_required instead of "
            "claiming the target was destroyed."
        ),
    ),
    "local": EnvAdapter(
        name="local",
        display_name="Local Docker / VM / process started by the agent",
        auth_mode="none",
        auto_destroy=True,
        start_hints=("docker run", "docker compose up", "qemu-system-*", "local process"),
        destroy_hints=("docker rm -f / compose down", "kill process", "stop VM"),
        verify_hints=("url_probe", "process check", "container list"),
        notes="Record the exact inverse command in cleanup.command and verify the port/process is gone.",
    ),
}


def normalize_platform(platform: str | None) -> str:
    key = (platform or "").strip().lower()
    if not key:
        return "generic"
    alias = ENV_ADAPTERS.get(key)
    while isinstance(alias, str):
        key = alias
        alias = ENV_ADAPTERS.get(key)
    return key if isinstance(alias, EnvAdapter) else "generic"


def get_env_adapter(platform: str | None) -> EnvAdapter:
    """Return the adapter for platform; unknown/custom platforms get generic."""
    return ENV_ADAPTERS[normalize_platform(platform)]


def list_env_adapters() -> list[EnvAdapter]:
    """Return concrete adapters (aliases removed), generic last."""
    out: list[EnvAdapter] = []
    seen: set[str] = set()
    for key, val in ENV_ADAPTERS.items():
        if isinstance(val, EnvAdapter) and val.name not in seen:
            seen.add(val.name)
            out.append(val)
    return out


def platform_info(platform: str | None = None) -> dict:
    """Structured hints for the leader (no credentials involved)."""
    if platform:
        adapter = get_env_adapter(platform)
        data = adapter.to_dict()
        data["requested_platform"] = platform
        data["resolved_adapter"] = adapter.name
        return data
    return {
        "adapters": [a.to_dict() for a in list_env_adapters()],
        "note": "unknown/custom platforms fall back to generic; platform field is free-form",
    }
