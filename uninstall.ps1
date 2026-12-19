<#
.SYNOPSIS
Uninstalls Antigravity Hybrid Advisor from Windows and WSL.

.PARAMETER Distro
Target WSL distribution name. Auto-detects from mcp_config.json or installed distros if omitted.

.PARAMETER ConfigDir
Custom Windows Antigravity config directory (default: `%USERPROFILE%\.gemini\config`).

.PARAMETER SkipMcp
Remove files only without modifying `mcp_config.json`.

.PARAMETER WindowsOnly
Uninstall only from the Windows config directory, leaving WSL untouched.

.PARAMETER Help
Display usage information.
#>
[CmdletBinding()]
param(
    [string]$Distro = "",
    [string]$ConfigDir = "",
    [switch]$SkipMcp,
    [switch]$WindowsOnly,
    [switch]$Help
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

function Show-Usage {
    @"
Usage: .\uninstall.ps1 [options]

Removes the Antigravity Hybrid Advisor files from Windows (%USERPROFILE%\.gemini\config)
and WSL (~/.gemini/config), and unregisters the 'advisor' MCP server.

Options:
  -Distro <name>     Target WSL distro (default: detected from mcp_config.json or WSL)
  -ConfigDir <path>  Custom Windows config directory (default: %USERPROFILE%\.gemini\config)
  -SkipMcp           Remove files only without modifying mcp_config.json
  -WindowsOnly       Remove only Windows files/config, leaving WSL untouched
  -Help              Show this help message
"@
}

if ($Help) {
    Show-Usage
    exit 0
}

if ([string]::IsNullOrWhiteSpace($ConfigDir)) {
    $ConfigDir = Join-Path $env:USERPROFILE ".gemini\config"
}

function Write-Utf8NoBom {
    param(
        [string]$Path,
        [string]$Content
    )
    $encoding = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($Path, $Content, $encoding)
}

function Remove-IfExists {
    param([string]$TargetPath)
    if (Test-Path -LiteralPath $TargetPath) {
        Remove-Item -LiteralPath $TargetPath -Recurse -Force
        Write-Host "Removed (Windows): $TargetPath"
    }
}

$winMcpJson = Join-Path $ConfigDir "mcp_config.json"

# Try to detect configured WSL distro from Windows mcp_config.json before removing it
if ([string]::IsNullOrWhiteSpace($Distro) -and (Test-Path -LiteralPath $winMcpJson)) {
    try {
        $raw = Get-Content -LiteralPath $winMcpJson -Raw -Encoding UTF8
        if (-not [string]::IsNullOrWhiteSpace($raw)) {
            $parsed = $raw | ConvertFrom-Json
            if ($parsed.mcpServers -and $parsed.mcpServers.advisor -and $parsed.mcpServers.advisor.args) {
                $argsArr = @($parsed.mcpServers.advisor.args)
                for ($i = 0; $i -lt $argsArr.Count - 1; $i++) {
                    if ($argsArr[$i] -eq "-d") {
                        $Distro = [string]$argsArr[$i + 1]
                        break
                    }
                }
            }
        }
    } catch {
        # Best-effort distro detection
    }
}

# 1. Remove Windows files
Remove-IfExists (Join-Path $ConfigDir "mcp\advisor_server.py")
Remove-IfExists (Join-Path $ConfigDir "skills\advisor")
Remove-IfExists (Join-Path $ConfigDir "agents\advisor-researcher")
Remove-IfExists (Join-Path $ConfigDir "agents\advisor-worker")

if (-not $SkipMcp -and (Test-Path -LiteralPath $winMcpJson)) {
    $raw = Get-Content -LiteralPath $winMcpJson -Raw -Encoding UTF8
    if (-not [string]::IsNullOrWhiteSpace($raw)) {
        $parsed = $raw | ConvertFrom-Json
        $root = [ordered]@{}
        foreach ($prop in $parsed.PSObject.Properties) {
            $root[$prop.Name] = $prop.Value
        }
        if ($root.Contains("mcpServers") -and $null -ne $root["mcpServers"]) {
            $servers = [ordered]@{}
            $removed = $false
            foreach ($prop in $root["mcpServers"].PSObject.Properties) {
                if ($prop.Name -eq "advisor") {
                    $removed = $true
                } else {
                    $servers[$prop.Name] = $prop.Value
                }
            }
            if ($removed) {
                $root["mcpServers"] = $servers
                $json = ($root | ConvertTo-Json -Depth 10) + "`n"
                Write-Utf8NoBom -Path $winMcpJson -Content $json
                Write-Host "Removed 'advisor' from (Windows): $winMcpJson"
            }
        }
    }
}

# 2. Remove WSL files unless -WindowsOnly
if (-not $WindowsOnly -and (Get-Command wsl.exe -ErrorAction SilentlyContinue)) {
    if ([string]::IsNullOrWhiteSpace($Distro)) {
        $rawList = & wsl.exe -l -q 2>&1
        if ($LASTEXITCODE -eq 0) {
            $installed = @($rawList | ForEach-Object { ($_ -replace "`0", "").Trim() } | Where-Object { $_ })
            $nonDocker = @($installed | Where-Object { $_ -notmatch '^docker-desktop(-data)?$' })
            if ($nonDocker.Count -gt 0) {
                $Distro = $nonDocker[0]
            } elseif ($installed.Count -gt 0) {
                $Distro = $installed[0]
            }
        }
    }

    if (-not [string]::IsNullOrWhiteSpace($Distro)) {
        $wslCleanup = @'
set -euo pipefail
SKIP_MCP="$1"
CONFIG_DIR="${HOME}/.gemini/config"

for rel in mcp/advisor_server.py skills/advisor agents/advisor-researcher agents/advisor-worker; do
  target="${CONFIG_DIR}/${rel}"
  if [[ -e "$target" || -L "$target" ]]; then
    rm -rf "$target"
    echo "Removed (WSL): $target"
  fi
done

if [[ "$SKIP_MCP" -eq 0 && -f "${CONFIG_DIR}/mcp_config.json" ]]; then
  python3 - "${CONFIG_DIR}/mcp_config.json" <<'PY'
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
        print(f"Removed 'advisor' from (WSL): {cfg_path}")
PY
fi
'@
        $lfScript = $wslCleanup -replace "`r`n", "`n"
        $b64 = [Convert]::ToBase64String([System.Text.Encoding]::UTF8.GetBytes($lfScript))
        $skipFlag = if ($SkipMcp) { "1" } else { "0" }
        & wsl.exe -d $Distro -- bash -c "printf '%s' '$b64' | base64 -d | bash -s -- '$skipFlag'"
    }
}

Write-Host ""
Write-Host "Uninstall complete. Restart Antigravity or start a new session to unload the MCP server."
