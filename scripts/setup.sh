#!/usr/bin/env bash
# Bootstrap a CTF workspace for opencode 1.x or 2.x.
#
#   bash scripts/setup.sh              # detect version, write .opencode/opencode.json
#   bash scripts/setup.sh --force      # overwrite an existing config
#   bash scripts/setup.sh --dry-run    # show what would be written
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
FORCE=0
DRY=0
for arg in "$@"; do
  case "$arg" in
    --force) FORCE=1 ;;
    --dry-run) DRY=1 ;;
    -h|--help) sed -n '2,8p' "$0"; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

if ! command -v opencode >/dev/null 2>&1; then
  echo "[FAIL] 找不到 opencode，请先安装并确认在 PATH 中" >&2
  exit 1
fi

VERSION="$(opencode --version 2>/dev/null | head -1 | tr -d '[:space:]')"
MAJOR="${VERSION%%.*}"
MAJOR="${MAJOR//[!0-9]/}"

if [ -z "$MAJOR" ]; then
  echo "[FAIL] 无法解析 opencode 版本：'$VERSION'" >&2
  exit 1
fi

if [ "$MAJOR" -ge 2 ]; then
  MODE="v2"
else
  MODE="v1"
fi

echo "opencode $VERSION  →  配置语法 $MODE"

CONFIG="$ROOT/.opencode/opencode.json"
if [ -f "$CONFIG" ] && [ "$FORCE" -ne 1 ]; then
  echo "[SKIP] $CONFIG 已存在（加 --force 覆盖）"
else
  if [ "$MODE" = "v2" ]; then
    BODY='{
  "$schema": "https://opencode.ai/config.json",
  "default_agent": "ctf-leader",
  "permissions": [
    { "action": "skill",    "resource": "*",     "effect": "ask"   },
    { "action": "skill",    "resource": "ctf-*", "effect": "allow" },
    { "action": "subagent", "resource": "ctf-*", "effect": "allow" },
    { "action": "read", "resource": "*.env",             "effect": "deny" },
    { "action": "read", "resource": "*.env.*",           "effect": "deny" },
    { "action": "read", "resource": "**/.env",           "effect": "deny" },
    { "action": "read", "resource": "**/.env.*",         "effect": "deny" },
    { "action": "read", "resource": "**/auth.json",      "effect": "deny" },
    { "action": "read", "resource": "**/service.json",   "effect": "deny" },
    { "action": "read", "resource": "**/*.enc.json",     "effect": "deny" },
    { "action": "edit", "resource": "*.env",             "effect": "deny" },
    { "action": "edit", "resource": "*.env.*",           "effect": "deny" },
    { "action": "edit", "resource": "**/.env",           "effect": "deny" },
    { "action": "edit", "resource": "**/.env.*",         "effect": "deny" },
    { "action": "edit", "resource": "**/auth.json",      "effect": "deny" },
    { "action": "edit", "resource": "**/service.json",   "effect": "deny" },
    { "action": "edit", "resource": "**/*.enc.json",     "effect": "deny" }
  ],
  "mcp": {
    "servers": {
      "firefox-browser": {
        "type": "local",
        "command": ["env", "-u", "XDG_RUNTIME_DIR", "DISPLAY=:0", "HOME=/root",
                    "npx", "-y", "@playwright/mcp@0.0.88",
                    "--browser", "firefox",
                    "--user-data-dir", "/root/.ctf-tools/firefox-mcp-profile",
                    "--viewport-size", "1280x800", "--no-sandbox",
                    "--output-dir", "/tmp/opencode/playwright-mcp"],
        "enabled": true
      }
    }
  },
  "experimental": { "subagent_depth": 1 }
}'
  else
    BODY='{
  "$schema": "https://opencode.ai/config.json",
  "default_agent": "ctf-leader",
  "permission": {
    "skill": { "*": "ask", "ctf-*": "allow" },
    "task":  { "ctf-*": "allow" },
    "read":  { "*": "allow", "*.env": "deny", "*.env.*": "deny", "**/.env": "deny", "**/auth.json": "deny", "**/service.json": "deny", "**/*.enc.json": "deny" },
    "edit":  { "*": "allow", "*.env": "deny", "*.env.*": "deny", "**/.env": "deny", "**/auth.json": "deny", "**/service.json": "deny", "**/*.enc.json": "deny" }
  },
  "mcp": {
    "firefox-browser": {
      "type": "local",
      "command": ["env", "-u", "XDG_RUNTIME_DIR", "DISPLAY=:0", "HOME=/root",
                  "npx", "-y", "@playwright/mcp@0.0.88",
                  "--browser", "firefox",
                  "--user-data-dir", "/root/.ctf-tools/firefox-mcp-profile",
                  "--viewport-size", "1280x800", "--no-sandbox",
                  "--output-dir", "/tmp/opencode/playwright-mcp"],
      "enabled": true
    }
  }
}'
  fi

  if [ "$DRY" -eq 1 ]; then
    echo "--- would write $CONFIG ---"
    printf '%s\n' "$BODY"
  else
    mkdir -p "$ROOT/.opencode"
    printf '%s\n' "$BODY" > "$CONFIG"
    echo "[OK] 写入 $CONFIG"
  fi
fi

mkdir -p "$ROOT/solves"
chmod +x "$ROOT"/scripts/*.py "$ROOT"/scripts/*.sh 2>/dev/null || true

if [ -f "$ROOT/scripts/vendor_sync.py" ] && [ -d "$ROOT/vendor/ctf-skills-main" ]; then
  python3 "$ROOT/scripts/vendor_sync.py" verify || echo "[WARN] vendor 知识库校验未通过，见 vendor/VENDOR.md"
fi

echo
echo "下一步："
echo "  1) python3 scripts/pick_model.py        # 读出快档 / 慢档"
echo "  2) 把结果写进 AGENTS.md 的「本次运行参数」"
echo "  3) opencode 重启后确认 default_agent = ctf-leader"
echo "  4) python3 scripts/new_solve.py \"<题目>\" --src <附件>"
