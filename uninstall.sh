#!/usr/bin/env bash
set -euo pipefail

DEFAULT_CONFIG_DIR="${HOME}/.gemini/config"
CONFIG_DIR="${DEFAULT_CONFIG_DIR}"
SKIP_MCP=0

usage() {
  cat <<'EOF'
Usage: ./uninstall.sh [options]

Removes the Antigravity Hybrid Advisor files from ~/.gemini/config
(or a custom directory via --config-dir) and unregisters the `advisor` MCP server.

Options:
  --config-dir <path>  Target Antigravity config directory (default: ~/.gemini/config)
  --skip-mcp           Remove files only without modifying mcp_config.json
  -h, --help           Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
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

remove_path() {
  local target="$1"
  if [[ -e "$target" || -L "$target" ]]; then
    rm -rf "$target"
    echo "Removed: $target"
  fi
}

remove_path "${CONFIG_DIR}/mcp/advisor_server.py"
remove_path "${CONFIG_DIR}/skills/advisor"
remove_path "${CONFIG_DIR}/agents/advisor-researcher"
remove_path "${CONFIG_DIR}/agents/advisor-worker"

if [[ "$SKIP_MCP" -eq 0 ]]; then
  if [[ "$CONFIG_DIR" == "$DEFAULT_CONFIG_DIR" ]] && command -v agy >/dev/null 2>&1; then
    agy mcp remove advisor 2>/dev/null || true
  else
    MCP_JSON="${CONFIG_DIR}/mcp_config.json"
    if [[ -f "${MCP_JSON}" ]]; then
      python3 - "${MCP_JSON}" <<'PY'
import json
import pathlib
import sys

cfg_path = pathlib.Path(sys.argv[1])
raw = cfg_path.read_text(encoding="utf-8").strip()
if not raw:
    raise SystemExit(0)
data = json.loads(raw)
if isinstance(data, dict) and isinstance(data.get("mcpServers"), dict):
    if "advisor" in data["mcpServers"]:
        del data["mcpServers"]["advisor"]
        cfg_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        print(f"Removed 'advisor' from {cfg_path}")
PY
    fi
  fi
fi

echo ""
echo "Uninstall complete. Restart Antigravity or start a new session to unload the MCP server."
