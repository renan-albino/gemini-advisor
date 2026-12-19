<#
.SYNOPSIS
Installs Antigravity Hybrid Advisor on Windows using WSL for Python, Git, and the Antigravity CLI (`agy`).

.DESCRIPTION
Installs the `/advisor` skill and native subagents into the Windows Antigravity config directory
(`%USERPROFILE%\.gemini\config` by default), installs all advisor files and runtime dependencies
(`python3`, `git`, `curl`, and `agy` CLI) inside WSL, and configures Windows `mcp_config.json` to
run `mcp/advisor_server.py` through `wsl.exe`.

.PARAMETER Distro
Target WSL distribution name (e.g., Ubuntu-22.04). Auto-selects the first installed Linux distribution if omitted.

.PARAMETER Force
Overwrite existing advisor files in both Windows and WSL target directories.

.PARAMETER Link
Use symlinks inside WSL (dev mode). Windows skill/agent files are copied.

.PARAMETER SkipDeps
Skip automatic dependency installation (`python3`, `git`, `curl`, `agy`) inside WSL.

.PARAMETER SkipMcp
Install files only without modifying `mcp_config.json` on Windows or WSL.

.PARAMETER ConfigDir
Custom Windows Antigravity config directory (default: `%USERPROFILE%\.gemini\config`).

.PARAMETER Help
Display usage information.
#>
[CmdletBinding()]
param(
    [string]$Distro = "",
    [switch]$Force,
    [switch]$Link,
    [switch]$SkipDeps,
    [switch]$SkipMcp,
    [string]$ConfigDir = "",
    [switch]$Help
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

function Show-Usage {
    @"
Usage: .\install.ps1 [options]

Installs the Antigravity Hybrid Advisor on Windows via WSL:
  - Installs /advisor skill & subagents to %USERPROFILE%\.gemini\config
  - Ensures python3 (3.10+), git, curl, and agy CLI are installed inside WSL
  - Installs advisor files & MCP server inside WSL (~/.gemini/config)
  - Registers the 'advisor' MCP server in Windows mcp_config.json via wsl.exe

Options:
  -Distro <name>     Target WSL distro (default: auto-detected Linux distro)
  -Force             Overwrite existing advisor files
  -Link              Symlink files inside WSL (dev mode)
  -SkipDeps          Do not install missing dependencies in WSL
  -SkipMcp           Install files only without modifying mcp_config.json
  -ConfigDir <path>  Custom Windows config directory (default: %USERPROFILE%\.gemini\config)
  -Help              Show this help message
"@
}

if ($Help) {
    Show-Usage
    exit 0
}

$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
if ([string]::IsNullOrWhiteSpace($ConfigDir)) {
    $ConfigDir = Join-Path $env:USERPROFILE ".gemini\config"
}

function Get-WslDistros {
    if (-not (Get-Command wsl.exe -ErrorAction SilentlyContinue)) {
        throw "WSL (wsl.exe) was not found. Install WSL first with: wsl --install -d Ubuntu"
    }
    $raw = & wsl.exe -l -q 2>&1
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to list WSL distributions: $($raw -join ' ')"
    }
    $distros = @()
    foreach ($line in $raw) {
        $cleaned = ($line -replace "`0", "").Trim()
        if ($cleaned) {
            $distros += $cleaned
        }
    }
    return $distros
}

function Resolve-WslDistro {
    param([string]$Requested)
    $installed = @(Get-WslDistros)
    if ($installed.Count -eq 0) {
        throw "No WSL Linux distributions are installed. Install one first with: wsl --install -d Ubuntu"
    }
    if (-not [string]::IsNullOrWhiteSpace($Requested)) {
        if ($installed -notcontains $Requested) {
            throw "WSL distro '$Requested' was not found. Installed distros: $($installed -join ', ')"
        }
        return $Requested
    }
    $nonDocker = @($installed | Where-Object { $_ -notmatch '^docker-desktop(-data)?$' })
    if ($nonDocker.Count -gt 0) {
        return $nonDocker[0]
    }
    return $installed[0]
}

function Invoke-WslBash {
    param(
        [string]$DistroName,
        [string]$ScriptText,
        [string[]]$Arguments = @()
    )
    $lfScript = $ScriptText -replace "`r`n", "`n"
    $b64 = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($lfScript))
    $escapedArgs = ($Arguments | ForEach-Object { "'" + ($_ -replace "'", "'`"'`"'") + "'" }) -join " "
    $cmd = "printf '%s' '$b64' | base64 -d | bash -s -- $escapedArgs"
    & wsl.exe -d $DistroName -- bash -c $cmd
    if ($LASTEXITCODE -ne 0) {
        throw "WSL command failed in distro '$DistroName' with exit code $LASTEXITCODE."
    }
}

function Copy-AdvisorFile {
    param(
        [string]$Source,
        [string]$Destination,
        [bool]$AllowOverwrite
    )
    $parent = Split-Path -Parent $Destination
    if (-not (Test-Path -LiteralPath $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    if (Test-Path -LiteralPath $Destination) {
        if (-not $AllowOverwrite) {
            throw "Target already exists: $Destination (re-run with -Force to overwrite)"
        }
        Remove-Item -LiteralPath $Destination -Force
    }
    Copy-Item -LiteralPath $Source -Destination $Destination -Force
    Write-Host "Copied (Windows): $Destination"
}

function Write-Utf8NoBom {
    param(
        [string]$Path,
        [string]$Content
    )
    $parent = Split-Path -Parent $Path
    if (-not (Test-Path -LiteralPath $parent)) {
        New-Item -ItemType Directory -Path $parent -Force | Out-Null
    }
    $encoding = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($Path, $Content, $encoding)
}

function Update-WindowsMcpConfig {
    param(
        [string]$McpJsonPath,
        [string]$DistroName,
        [string]$WslServerPath
    )
    $root = [ordered]@{}
    if (Test-Path -LiteralPath $McpJsonPath) {
        $raw = (Get-Content -LiteralPath $McpJsonPath -Raw -Encoding UTF8)
        if (-not [string]::IsNullOrWhiteSpace($raw)) {
            $parsed = $raw | ConvertFrom-Json
            foreach ($prop in $parsed.PSObject.Properties) {
                $root[$prop.Name] = $prop.Value
            }
        }
    }

    $servers = [ordered]@{}
    if ($root.Contains("mcpServers") -and $null -ne $root["mcpServers"]) {
        foreach ($prop in $root["mcpServers"].PSObject.Properties) {
            $servers[$prop.Name] = $prop.Value
        }
    }

    $servers["advisor"] = [ordered]@{
        command  = "wsl.exe"
        args     = @("-d", $DistroName, "--", "python3", $WslServerPath)
        disabled = $false
    }
    $root["mcpServers"] = $servers

    $json = ($root | ConvertTo-Json -Depth 10) + "`n"
    Write-Utf8NoBom -Path $McpJsonPath -Content $json
    Write-Host "Updated MCP config (Windows): $McpJsonPath"
}

$TargetDistro = Resolve-WslDistro -Requested $Distro
Write-Host "Using WSL distribution: $TargetDistro"

# 1. Install dependencies and files inside WSL
$wslScript = @'
set -euo pipefail
REPO_WIN="$1"
MODE="$2"
FORCE="$3"
SKIP_DEPS="$4"
SKIP_MCP="$5"

REPO_WSL="$(wslpath -u "$REPO_WIN")"
CONFIG_DIR="${HOME}/.gemini/config"
export PATH="${HOME}/.local/bin:${PATH}"

if [[ "$SKIP_DEPS" -eq 0 ]]; then
  missing=()
  if ! command -v python3 >/dev/null 2>&1; then missing+=("python3"); fi
  if ! command -v git >/dev/null 2>&1; then missing+=("git"); fi
  if ! command -v curl >/dev/null 2>&1; then missing+=("curl"); fi
  if [[ ${#missing[@]} -gt 0 ]]; then
    echo "Installing missing WSL packages: ${missing[*]}"
    prefix=()
    if [[ "${EUID:-$(id -u)}" -ne 0 ]]; then
      if command -v sudo >/dev/null 2>&1; then
        prefix=(sudo)
      else
        echo "Error: missing packages (${missing[*]}) and 'sudo' is unavailable." >&2
        exit 1
      fi
    fi
    if command -v apt-get >/dev/null 2>&1; then
      "${prefix[@]}" apt-get update -qq
      "${prefix[@]}" apt-get install -y "${missing[@]}"
    elif command -v dnf >/dev/null 2>&1; then
      "${prefix[@]}" dnf install -y "${missing[@]}"
    elif command -v pacman >/dev/null 2>&1; then
      "${prefix[@]}" pacman -Sy --noconfirm "${missing[@]}"
    else
      echo "Error: unsupported Linux package manager. Please install: ${missing[*]}" >&2
      exit 1
    fi
  fi

  if [[ -L "${HOME}/.local/bin/agy" && ! -e "${HOME}/.local/bin/agy" ]]; then
    echo "Removing broken symlink: ${HOME}/.local/bin/agy"
    rm -f "${HOME}/.local/bin/agy"
  fi
  if ! command -v agy >/dev/null 2>&1; then
    echo "Installing Antigravity CLI (agy) inside WSL..."
    curl -fsSL https://antigravity.google/cli/install.sh | bash
    export PATH="${HOME}/.local/bin:${PATH}"
  fi
  for rc in "${HOME}/.bashrc" "${HOME}/.zshrc"; do
    if [[ -f "$rc" ]] && ! grep -q '\.local/bin' "$rc"; then
      printf '\nexport PATH="$HOME/.local/bin:$PATH"\n' >> "$rc"
    fi
  done
fi

if ! command -v python3 >/dev/null 2>&1; then
  echo "Error: python3 (3.10+) is required inside WSL." >&2
  exit 1
fi

python3 - <<'PY'
import sys
if sys.version_info < (3, 10):
    sys.exit(f"Error: Python 3.10+ is required in WSL, found {sys.version.split()[0]}")
PY

install_file() {
  local src="$1"
  local dst="$2"
  mkdir -p "$(dirname "$dst")"
  if [[ -e "$dst" || -L "$dst" ]]; then
    if [[ "$FORCE" -ne 1 ]]; then
      echo "Error: WSL target already exists: $dst (re-run with -Force to overwrite)" >&2
      exit 1
    fi
    rm -rf "$dst"
  fi
  if [[ "$MODE" == "link" ]]; then
    ln -s "$src" "$dst"
    echo "Linked (WSL): $dst -> $src"
  else
    cp "$src" "$dst"
    sed -i 's/\r$//' "$dst"
    echo "Copied (WSL): $dst"
  fi
}

MCP_DST="${CONFIG_DIR}/mcp/advisor_server.py"
install_file "${REPO_WSL}/mcp/advisor_server.py" "${MCP_DST}"
if [[ "$MODE" == "copy" ]]; then
  chmod +x "${MCP_DST}"
fi
install_file "${REPO_WSL}/skills/advisor/SKILL.md" "${CONFIG_DIR}/skills/advisor/SKILL.md"
install_file "${REPO_WSL}/agents/advisor-researcher/agent.md" "${CONFIG_DIR}/agents/advisor-researcher/agent.md"
install_file "${REPO_WSL}/agents/advisor-worker/agent.md" "${CONFIG_DIR}/agents/advisor-worker/agent.md"

if [[ "$SKIP_MCP" -eq 0 ]]; then
  MCP_SERVER_ABS="$(python3 -c 'import os, sys; print(os.path.abspath(sys.argv[1]))' "${MCP_DST}")"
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
print(f"Updated MCP config (WSL): {cfg_path}")
PY
fi

echo "WSL_SERVER_PATH=${MCP_DST}"
'@

$wslMode = if ($Link) { "link" } else { "copy" }
$wslForce = if ($Force) { "1" } else { "0" }
$wslSkipDeps = if ($SkipDeps) { "1" } else { "0" }
$wslSkipMcp = if ($SkipMcp) { "1" } else { "0" }

$wslOutput = Invoke-WslBash -DistroName $TargetDistro -ScriptText $wslScript -Arguments @(
    $ScriptDir, $wslMode, $wslForce, $wslSkipDeps, $wslSkipMcp
)
$wslServerPath = ""
foreach ($line in $wslOutput) {
    if ($line -match '^WSL_SERVER_PATH=(.+)$') {
        $wslServerPath = $Matches[1].Trim()
    } else {
        Write-Host $line
    }
}

if ([string]::IsNullOrWhiteSpace($wslServerPath)) {
    throw "Could not determine installed WSL advisor_server.py path."
}

# 2. Install Windows skill, subagents, and reference server copy
Copy-AdvisorFile -Source (Join-Path $ScriptDir "skills\advisor\SKILL.md") `
                 -Destination (Join-Path $ConfigDir "skills\advisor\SKILL.md") `
                 -AllowOverwrite $Force.IsPresent
Copy-AdvisorFile -Source (Join-Path $ScriptDir "agents\advisor-researcher\agent.md") `
                 -Destination (Join-Path $ConfigDir "agents\advisor-researcher\agent.md") `
                 -AllowOverwrite $Force.IsPresent
Copy-AdvisorFile -Source (Join-Path $ScriptDir "agents\advisor-worker\agent.md") `
                 -Destination (Join-Path $ConfigDir "agents\advisor-worker\agent.md") `
                 -AllowOverwrite $Force.IsPresent
Copy-AdvisorFile -Source (Join-Path $ScriptDir "mcp\advisor_server.py") `
                 -Destination (Join-Path $ConfigDir "mcp\advisor_server.py") `
                 -AllowOverwrite $Force.IsPresent

# 3. Register WSL-backed MCP server in Windows mcp_config.json
if (-not $SkipMcp) {
    $winMcpJson = Join-Path $ConfigDir "mcp_config.json"
    Update-WindowsMcpConfig -McpJsonPath $winMcpJson -DistroName $TargetDistro -WslServerPath $wslServerPath
}

Write-Host ""
Write-Host "Installation complete (Windows -> WSL distro '$TargetDistro')."
Write-Host "Next steps:"
Write-Host "  1. If you haven't authenticated 'agy' inside WSL yet, run once:"
Write-Host "       wsl -d $TargetDistro -- ~/.local/bin/agy"
Write-Host "     and complete 'Continue with Google' sign-in (then press Ctrl+D twice to exit)."
Write-Host "  2. Restart Antigravity (App/IDE) or start a new conversation to load the WSL-backed 'advisor' MCP server."
Write-Host "  3. Invoke in chat (recommended main model: Gemini 4 Hydrogen Medium/High): /advisor <your task>"
