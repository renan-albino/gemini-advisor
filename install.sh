#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEFAULT_CONFIG_DIR="${HOME}/.gemini/config"
CONFIG_DIR="${DEFAULT_CONFIG_DIR}"
MODE="copy"
FORCE=0
SKIP_MCP=0

usage() {
  cat <<'EOF'
Usage: ./install.sh [options]

Installs the Antigravity Hybrid Advisor (MCP server, /advisor skill, and subagents)
into ~/.gemini/config (or a custom directory via --config-dir).

Options:
  --link               Symlink files from this repository instead of copying (dev mode)
  --force              Overwrite existing advisor files/links in the target directory
  --config-dir <path>  Target Antigravity config directory (default: ~/.gemini/config)
  --skip-mcp           Install files only without modifying mcp_config.json
  -h, --help           Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --link)
      MODE="link"
      shift
      ;;
    --force)
      FORCE=1
      shift
      ;;
    --config-dir)
      if [[ $# -lt 2 || -z "${2:-}" ]]; then
        echo "Error: --config-dir requires a path argument." >&2
        exit 1
      fi
      CONFIG_DIR="$2"
      shift 2
      ;;
    --skip-mcp)
      SKIP_MCP=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Error: unknown option '$1'" >&2
      usage >&2
      exit 1
      ;;
  esac
done

if ! command -v python3 >/dev/null 2>&1; then
  echo "Error: python3 is required (3.10+)." >&2
  exit 1
fi

python3 - <<'PY'
import sys
if sys.version_info < (3, 10):
    sys.exit(f"Error: Python 3.10+ is required, found {sys.version.split()[0]}")
PY

install_file() {
  local src="$1"
  local dst="$2"
  local dst_dir
  dst_dir="$(dirname "$dst")"
  mkdir -p "$dst_dir"

  if [[ -e "$dst" || -L "$dst" ]]; then
    if [[ "$FORCE" -ne 1 ]]; then
      echo "Error: target already exists: $dst (re-run with --force to overwrite)" >&2
      exit 1
    fi
    rm -rf "$dst"
  fi

  if [[ "$MODE" == "link" ]]; then
    ln -s "$src" "$dst"
    echo "Linked: $dst -> $src"
  else
    cp "$src" "$dst"
    echo "Copied: $dst"
  fi
}

MCP_DST="${CONFIG_DIR}/mcp/advisor_server.py"
SKILL_DST="${CONFIG_DIR}/skills/advisor/SKILL.md"
RESEARCHER_DST="${CONFIG_DIR}/agents/advisor-researcher/agent.md"
WORKER_DST="${CONFIG_DIR}/agents/advisor-worker/agent.md"

install_file "${SCRIPT_DIR}/mcp/advisor_server.py" "${MCP_DST}"
if [[ "$MODE" == "copy" ]]; then
  chmod +x "${MCP_DST}"
fi
install_file "${SCRIPT_DIR}/skills/advisor/SKILL.md" "${SKILL_DST}"
install_file "${SCRIPT_DIR}/agents/advisor-researcher/agent.md" "${RESEARCHER_DST}"
install_file "${SCRIPT_DIR}/agents/advisor-worker/agent.md" "${WORKER_DST}"

if [[ "$SKIP_MCP" -eq 0 ]]; then
  MCP_SERVER_ABS="$(python3 -c 'import os, sys; print(os.path.abspath(sys.argv[1]))' "${MCP_DST}")"
  if [[ "$CONFIG_DIR" == "$DEFAULT_CONFIG_DIR" ]] && command -v agy >/dev/null 2>&1; then
    agy mcp add advisor python3 "${MCP_SERVER_ABS}"
  else
    MCP_JSON="${CONFIG_DIR}/mcp_config.json"
    python3 - "${MCP_JSON}" "${MCP_SERVER_ABS}" <<'PY'
import json
import pathlib
import sys

cfg_path = pathlib.Path(sys.argv[1])
server_path = sys.argv[2]
cfg_path.parent.mkdir(parents=True, exist_ok=True)

data = {}
if cfg_path.exists():
    raw = cfg_path.read_text(encoding="utf-8").strip()
    if raw:
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise SystemExit(f"Error: {cfg_path} does not contain a JSON object.")

servers = data.get("mcpServers")
if servers is None:
    servers = {}
elif not isinstance(servers, dict):
    raise SystemExit(f"Error: `mcpServers` in {cfg_path} is not a JSON object.")

servers["advisor"] = {
    "command": "python3",
    "args": [server_path],
    "disabled": False,
}
data["mcpServers"] = servers
cfg_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
print(f"Updated MCP config: {cfg_path}")
PY
    if [[ "$CONFIG_DIR" == "$DEFAULT_CONFIG_DIR" ]]; then
      echo "Note: 'agy' was not found in PATH. Make sure 'agy' is installed and authenticated before using /advisor." >&2
    fi
  fi
fi

echo ""
echo "Installation complete (${MODE} mode)."
echo "Next steps:"
echo "  1. Restart Antigravity (App/IDE) or start a new 'agy' session to load the MCP server and subagents."
echo "  2. In a conversation (recommended main model: Gemini 4 Hydrogen Medium/High), invoke: /advisor <your task>"
