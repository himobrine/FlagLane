#!/usr/bin/env bash
# 激活 CTF 工具虚拟环境（pip 安装的 pwntools / angr / qiling / frida 等都在这里）。
#   source scripts/ctf_env.sh
# 注意：本文件必须用 source 执行，直接 bash 执行不会影响当前 shell。
CTF_VENV="${CTF_VENV:-$HOME/.ctf-tools/venv}"

if [ -d "$CTF_VENV" ]; then
  # shellcheck disable=SC1091
  source "$CTF_VENV/bin/activate"
  echo "[ctf] venv: $CTF_VENV"
else
  echo "[ctf] 找不到 $CTF_VENV，先跑 vendor/ctf-skills-main/scripts/install_ctf_tools.sh python" >&2
  return 1 2>/dev/null || exit 1
fi
