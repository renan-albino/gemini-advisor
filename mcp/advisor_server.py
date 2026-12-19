#!/usr/bin/env python3
"""Stdio MCP server implementing Antigravity Hybrid Advisor tools.

Exposes three tools backed by pinned Antigravity CLI (`agy -p`) models:
- `consult_advisor`: Gemini 4 Neon (High) strategic triage & advisor
- `run_reviewer`: Gemini 4 Carbon (High) independent read-only diff review
- `run_escalated_worker`: Gemini 4 Hydrogen (XHigh) / Neon / Carbon escalated worker
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any

ADVISOR_MODEL = "gemini-4-neon-high"
REVIEWER_MODEL = "gemini-4-carbon-high"
ESCALATED_MODELS = (
    "gemini-4-hydrogen-xhigh",
    "gemini-4-neon-high",
    "gemini-4-neon-xhigh",
    "gemini-4-carbon-high",
)
VALID_PHASES = ("triage", "stuck", "pivot", "final", "custom")
CHILD_ENV_VAR = "AGY_ADVISOR_CHILD"
# Keep inline `-p` argument safely below OS argv limits (Linux 128 KiB, Windows 32 KiB).
MAX_PROMPT_BYTES = 24 * 1024 if os.name == "nt" else 96 * 1024
_WIN_DRIVE_RE = re.compile(r"^([A-Za-z]):(?:[\\/](.*))?$")
_WSL_UNC_RE = re.compile(r"^(?:\\\\|//)(?:wsl\$|wsl\.localhost)[\\/][^\\/]+(?:[\\/](.*))?$", re.IGNORECASE)

ADVISOR_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "complexity": {
            "type": "string",
            "enum": ["trivial", "standard", "complex", "critical"],
        },
        "recommended_effort": {
            "type": "string",
            "enum": ["low", "medium", "high", "xhigh"],
        },
        "escalation_decision": {
            "type": "string",
            "enum": [
                "continue_main",
                "delegate_xhigh_hydrogen",
                "delegate_neon",
                "delegate_carbon",
            ],
        },
        "subagents_to_launch": {
            "type": "array",
            "items": {
                "type": "string",
                "enum": [
                    "advisor-researcher",
                    "advisor-worker",
                    "run_escalated_worker",
                    "run_reviewer",
                    "none",
                ],
            },
        },
        "main_risk": {"type": "string"},
        "guidance": {"type": "string"},
        "next_step": {"type": "string"},
    },
    "required": [
        "complexity",
        "recommended_effort",
        "escalation_decision",
        "subagents_to_launch",
        "main_risk",
        "guidance",
        "next_step",
    ],
}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "consult_advisor",
        "description": (
            "Consults Gemini 4 Neon (gemini-4-neon-high) for strategic guidance, "
            "thinking-effort triage, escalation decisions, and subagent selection. "
            "Call at key moments: initial orientation/triage, when stuck after 2 failed "
            "attempts, before changing approach, and after code review before finishing."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "phase": {
                    "type": "string",
                    "enum": list(VALID_PHASES),
                    "description": "Why the advisor is being consulted.",
                },
                "goal": {
                    "type": "string",
                    "description": "The user's original goal or request.",
                },
                "context_summary": {
                    "type": "string",
                    "description": (
                        "Concise summary of files inspected, findings, attempted fixes, "
                        "errors encountered, or reviewer output."
                    ),
                },
                "question": {
                    "type": "string",
                    "description": "Specific decision or question for the advisor.",
                },
                "current_effort": {
                    "type": "string",
                    "description": "Current main session model/effort (e.g. hydrogen-medium).",
                },
                "workspace_path": {
                    "type": "string",
                    "description": "Absolute path to the active workspace directory.",
                },
                "files_to_read": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional file paths (relative to workspace or absolute) to include as bounded excerpts.",
                },
            },
            "required": ["phase", "goal", "context_summary", "question"],
        },
    },
    {
        "name": "run_reviewer",
        "description": (
            "Runs an independent, read-only code review using Gemini 4 Carbon "
            "(gemini-4-carbon-high). Collects git status, git diff, and untracked/touched "
            "files and returns verified issues ordered by severity with file:line."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "goal": {
                    "type": "string",
                    "description": "What the changes were supposed to accomplish.",
                },
                "workspace_path": {
                    "type": "string",
                    "description": "Absolute path to the workspace directory.",
                },
                "files_touched": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "List of modified or created files (helpful for non-git workspaces or untracked files).",
                },
                "base_ref": {
                    "type": "string",
                    "description": "Git base ref to diff against (defaults to HEAD).",
                },
            },
            "required": ["goal", "workspace_path"],
        },
    },
    {
        "name": "run_escalated_worker",
        "description": (
            "Delegates a complex subtask to an escalated model/thinking-effort worker "
            "(default gemini-4-hydrogen-xhigh; also supports gemini-4-neon-high, "
            "gemini-4-neon-xhigh, gemini-4-carbon-high) when consult_advisor recommends "
            "increasing effort or escalating."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "task": {
                    "type": "string",
                    "description": "Clear, scoped instructions, target files, and verification criteria.",
                },
                "workspace_path": {
                    "type": "string",
                    "description": "Absolute path to the workspace directory.",
                },
                "target_model": {
                    "type": "string",
                    "enum": list(ESCALATED_MODELS),
                    "description": "Pinned escalated model slug (default: gemini-4-hydrogen-xhigh).",
                },
                "mode": {
                    "type": "string",
                    "enum": ["accept-edits", "plan"],
                    "description": "Execution mode: accept-edits (default, edits workspace files) or plan (read-only analysis/patch plan).",
                },
                "files_to_read": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional file paths to include in the worker prompt.",
                },
            },
            "required": ["task", "workspace_path"],
        },
    },
]


def _is_wsl() -> bool:
    """Return True when running inside Windows Subsystem for Linux (WSL)."""
    if os.name != "posix":
        return False
    if os.environ.get("WSL_DISTRO_NAME") or os.environ.get("WSL_INTEROP"):
        return True
    try:
        proc_version = Path("/proc/version").read_text(encoding="utf-8", errors="ignore")
        return "microsoft" in proc_version.lower()
    except OSError:
        return False


def _wslpath_to_unix(raw_path: str) -> str | None:
    """Translate a Windows path to a WSL POSIX path using `wslpath -u` when available."""
    wslpath_bin = shutil.which("wslpath")
    if not wslpath_bin:
        return None
    try:
        proc = subprocess.run(
            [wslpath_bin, "-u", raw_path],
            stdin=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=5,
            check=False,
        )
        if proc.returncode == 0:
            translated = proc.stdout.strip()
            if translated:
                return translated
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def _translate_path_for_runtime(
    raw_path: str, *, allow_relative_backslash: bool = False
) -> str:
    """Translate Windows host paths to Linux paths when running inside WSL."""
    cleaned = raw_path.strip()
    if not cleaned or not _is_wsl():
        return cleaned

    unc_match = _WSL_UNC_RE.match(cleaned)
    if unc_match:
        converted = _wslpath_to_unix(cleaned)
        if converted:
            return converted
        rest = (unc_match.group(1) or "").replace("\\", "/").lstrip("/")
        return "/" + rest

    drive_match = _WIN_DRIVE_RE.match(cleaned)
    if drive_match:
        converted = _wslpath_to_unix(cleaned)
        if converted:
            return converted
        drive = drive_match.group(1).lower()
        rest = (drive_match.group(2) or "").replace("\\", "/").lstrip("/")
        return f"/mnt/{drive}/{rest}" if rest else f"/mnt/{drive}"

    if allow_relative_backslash and "\\" in cleaned and not cleaned.startswith("/"):
        if not Path(cleaned).exists():
            return cleaned.replace("\\", "/")

    return cleaned


def _resolve_agy_bin() -> str:
    """Locate the `agy` CLI executable."""
    found = shutil.which("agy")
    if found:
        return found
    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA")
        win_candidates: list[Path] = []
        if local_app_data:
            win_candidates.extend(
                [
                    Path(local_app_data) / "agy" / "bin" / "agy.exe",
                    Path(local_app_data) / "agy" / "bin" / "agy.cmd",
                ]
            )
        win_candidates.extend(
            [
                Path.home() / "AppData" / "Local" / "agy" / "bin" / "agy.exe",
                Path.home() / ".local" / "bin" / "agy.exe",
                Path.home() / ".local" / "bin" / "agy.cmd",
            ]
        )
        for candidate in win_candidates:
            if candidate.is_file():
                return str(candidate)
        return "agy"
    fallback = Path.home() / ".local" / "bin" / "agy"
    if fallback.is_file() and os.access(fallback, os.X_OK):
        return str(fallback)
    return "agy"


def _validate_workspace_dir(
    workspace_path: Any, required: bool
) -> tuple[str | None, str | None]:
    """Validate and resolve `workspace_path` without silent fallback on invalid paths."""
    if workspace_path is None or (isinstance(workspace_path, str) and not workspace_path.strip()):
        if required:
            return None, "Error: `workspace_path` is required and must be an existing directory."
        return str(Path.home()), None
    if not isinstance(workspace_path, str):
        return None, "Error: `workspace_path` must be a string path."
    translated = _translate_path_for_runtime(workspace_path)
    candidate = Path(translated).expanduser()
    if not candidate.is_dir():
        return None, f"Error: `workspace_path` does not exist or is not a directory: {candidate}"
    return str(candidate.resolve()), None


def _normalize_str_list(value: Any) -> list[str]:
    """Normalize an optional list-of-strings argument safely."""
    if value is None:
        return []
    if isinstance(value, str):
        stripped = value.strip()
        return [stripped] if stripped else []
    if isinstance(value, list):
        return [str(item).strip() for item in value if isinstance(item, str) and item.strip()]
    return []


def _truncate_chars(text: str, max_chars: int, label: str = "content") -> str:
    """Truncate `text` so the returned string (including footer) fits within `max_chars`."""
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    footer = f"\n... [{label} truncated]"
    if max_chars <= len(footer):
        return text[:max_chars]
    return text[: max_chars - len(footer)] + footer


def _truncate_utf8_bytes(text: str, max_bytes: int) -> str:
    """Enforce a hard UTF-8 byte ceiling so `-p` never hits Linux MAX_ARG_STRLEN (E2BIG)."""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    footer = "\n\n... [prompt truncated to stay within OS argv byte limit]"
    footer_bytes = footer.encode("utf-8")
    keep = max(0, max_bytes - len(footer_bytes))
    truncated = encoded[:keep].decode("utf-8", errors="ignore")
    return truncated + footer


def _safe_read_file(path: Path, max_chars: int) -> str:
    """Read a UTF-8 text file safely up to `max_chars`, skipping binaries."""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return f"[unreadable: {exc}]"
    if b"\x00" in raw[:8192]:
        return "[binary file omitted]"
    text = raw.decode("utf-8", errors="replace")
    return _truncate_chars(text, max_chars, label="file")


def _read_file_excerpts(
    workspace_dir: str,
    file_paths: list[str] | None,
    max_per_file: int = 15000,
    max_total: int = 35000,
) -> str:
    """Format bounded file excerpts for inclusion in a headless prompt."""
    normalized = _normalize_str_list(file_paths)
    if not normalized:
        return ""
    base = Path(workspace_dir)
    chunks: list[str] = []
    remaining = max_total
    for raw_path in normalized:
        if remaining <= 0:
            chunks.append("... [remaining files omitted due to context budget]")
            break
        translated = _translate_path_for_runtime(raw_path, allow_relative_backslash=True)
        target = Path(translated).expanduser()
        if not target.is_absolute():
            target = base / target
        if not target.is_file():
            chunks.append(f"### {raw_path}\n[not found or not a regular file]")
            continue
        budget = min(max_per_file, remaining)
        content = _safe_read_file(target, budget)
        chunks.append(f"### {target}\n```\n{content}\n```")
        remaining -= len(content)
    return "\n\n".join(chunks)


def _run_git(cwd: str, args: list[str], timeout: int = 15) -> tuple[int, str, str]:
    """Run a read-only git command inside `cwd` with unquoted UTF-8 paths."""
    try:
        proc = subprocess.run(
            ["git", "-C", cwd, "-c", "core.quotepath=false", *args],
            stdin=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, "", str(exc)


def _parse_porcelain_z(status_raw: str) -> tuple[list[str], list[str]]:
    """Parse `git status --porcelain=v1 -uall -z` without filename quoting issues."""
    display_lines: list[str] = []
    untracked_paths: list[str] = []
    entries = status_raw.split("\0")
    idx = 0
    while idx < len(entries):
        entry = entries[idx]
        idx += 1
        if len(entry) < 4:
            continue
        xy = entry[:2]
        path = entry[3:]
        if "R" in xy or "C" in xy:
            orig_path = entries[idx] if idx < len(entries) else ""
            idx += 1
            display_lines.append(f"{xy} {orig_path} -> {path}")
        else:
            display_lines.append(f"{xy} {path}")
            if xy == "??":
                untracked_paths.append(path)
    return display_lines, untracked_paths


def _is_doc_or_meta_file(path: str) -> bool:
    """Return True for documentation/metadata files that should rank below code in review excerpts."""
    name = Path(path).name.lower()
    suffix = Path(path).suffix.lower()
    return suffix in {".md", ".rst", ".txt"} or name in {"license", "copying", ".gitignore"}


def _prioritize_review_files(
    untracked_paths: list[str],
    touched_list: list[str],
    include_all_touched: bool,
) -> list[str]:
    """Order files for review excerpts: declared touched code/files first, then untracked code, then docs."""
    ordered: list[str] = []
    untracked_set = set(untracked_paths)

    def add_unique(item: str) -> None:
        if item and item not in ordered:
            ordered.append(item)

    for item in touched_list:
        if include_all_touched or item in untracked_set:
            add_unique(item)
    for item in untracked_paths:
        if not _is_doc_or_meta_file(item):
            add_unique(item)
    for item in untracked_paths:
        if _is_doc_or_meta_file(item):
            add_unique(item)
    return ordered


def _normalize_touched_paths(workspace_dir: str, files_touched: list[str] | None) -> list[str]:
    """Translate touched paths for WSL and make in-workspace paths workspace-relative."""
    base = Path(workspace_dir).resolve()
    result: list[str] = []
    for raw_path in _normalize_str_list(files_touched):
        translated = _translate_path_for_runtime(raw_path, allow_relative_backslash=True)
        candidate = Path(translated).expanduser()
        if candidate.is_absolute():
            try:
                rel = candidate.resolve().relative_to(base)
                result.append(rel.as_posix())
                continue
            except ValueError:
                result.append(translated)
                continue
        result.append(translated)
    return result


def _collect_review_context(
    workspace_dir: str,
    base_ref: str = "HEAD",
    files_touched: list[str] | None = None,
) -> str:
    """Collect git status, diff, and untracked/non-diffed touched files for review."""
    touched_list = _normalize_touched_paths(workspace_dir, files_touched)
    sections: list[str] = []
    rc, _, _ = _run_git(workspace_dir, ["rev-parse", "--is-inside-work-tree"])
    in_git = rc == 0

    untracked_paths: list[str] = []
    has_diff = False
    diff_budget = 35000
    diff_used = 0
    if in_git:
        rc_status, status_out, status_err = _run_git(
            workspace_dir, ["status", "--porcelain=v1", "-uall", "-z"]
        )
        if rc_status == 0:
            display_lines, untracked_paths = _parse_porcelain_z(status_out)
            status_summary = "\n".join(display_lines) if display_lines else "(clean)"
        else:
            status_summary = f"[git status error: {status_err.strip()}]"
        sections.append(f"## git status\n```\n{status_summary}\n```")

        ref_to_use = base_ref or "HEAD"
        rc_ref, _, _ = _run_git(workspace_dir, ["rev-parse", "--verify", ref_to_use])
        diff_chunks: list[str] = []
        diff_errors: list[str] = []
        if rc_ref == 0:
            rc_diff, diff_out, diff_err = _run_git(workspace_dir, ["diff", ref_to_use])
            diff_label = f"git diff {ref_to_use}"
            if rc_diff != 0 and diff_err.strip():
                diff_errors.append(diff_err.strip())
            elif diff_out.strip():
                diff_chunks.append(diff_out)
        else:
            diff_label = "git diff (no HEAD commit yet: staged + unstaged)"
            rc_cached, cached_out, cached_err = _run_git(workspace_dir, ["diff", "--cached"])
            if rc_cached != 0 and cached_err.strip():
                diff_errors.append(f"staged: {cached_err.strip()}")
            elif cached_out.strip():
                diff_chunks.append("# --- staged (--cached) ---\n" + cached_out)
            rc_work, work_out, work_err = _run_git(workspace_dir, ["diff"])
            if rc_work != 0 and work_err.strip():
                diff_errors.append(f"unstaged: {work_err.strip()}")
            elif work_out.strip():
                diff_chunks.append("# --- unstaged ---\n" + work_out)

        combined_diff = "\n".join(diff_chunks).strip()
        if combined_diff:
            has_diff = True
            combined_diff = _truncate_chars(combined_diff, diff_budget, label="diff")
            diff_used = len(combined_diff)
            sections.append(f"## {diff_label}\n```diff\n{combined_diff}\n```")
        elif diff_errors:
            sections.append(f"## {diff_label}\n[git diff error: {'; '.join(diff_errors)}]")
        else:
            sections.append(f"## {diff_label}\n(no diff)")

    extra_files = _prioritize_review_files(
        untracked_paths=untracked_paths,
        touched_list=touched_list,
        include_all_touched=(not in_git or not has_diff),
    )
    if in_git and has_diff and touched_list:
        sections.append("## Declared Touched Files\n" + "\n".join(f"- {f}" for f in touched_list))

    if extra_files:
        extra_total_budget = min(55000, 25000 + max(0, diff_budget - diff_used))
        excerpts = _read_file_excerpts(
            workspace_dir, extra_files, max_per_file=15000, max_total=extra_total_budget
        )
        if excerpts:
            sections.append("## Untracked / Touched File Contents\n" + excerpts)

    if not sections:
        return "No git repository or touched file contents were available."
    return "\n\n".join(sections)


def _terminate_process_group(proc: subprocess.Popen[str]) -> None:
    """Terminate an entire process group cleanly and close pipes after timeout."""
    try:
        if os.name == "nt":
            try:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                try:
                    proc.kill()
                except OSError:
                    pass
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass
        else:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except OSError:
                pass
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    pass
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
    finally:
        for stream in (proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass


def _parse_agy_json_output(stdout: str) -> dict[str, Any] | None:
    """Parse JSON envelope emitted by `agy --output-format json` (single or multi-line)."""
    text = stdout.strip()
    if not text:
        return None
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass

    for line in reversed(text.splitlines()):
        candidate = line.strip()
        if candidate.startswith("{") and candidate.endswith("}"):
            try:
                obj = json.loads(candidate)
                if isinstance(obj, dict):
                    return obj
            except json.JSONDecodeError:
                continue

    decoder = json.JSONDecoder()
    pos = len(text)
    while True:
        idx = text.rfind("{", 0, pos)
        if idx == -1:
            return None
        try:
            obj, end_idx = decoder.raw_decode(text, idx)
            if isinstance(obj, dict) and text[end_idx:].strip() == "":
                return obj
        except json.JSONDecodeError:
            pass
        pos = idx


def _extract_response_text(data: dict[str, Any]) -> str:
    """Safely coerce `data['response']` to a stripped string."""
    raw = data.get("response")
    if raw is None:
        return ""
    if isinstance(raw, str):
        return raw.strip()
    return json.dumps(raw, ensure_ascii=False).strip()


def _run_agy(
    prompt: str,
    model: str,
    cwd: str,
    timeout_seconds: int,
    json_schema: dict[str, Any] | None = None,
    mode: str | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Invoke `agy -p` in its own process group with recursion & argv-size protection."""
    safe_prompt = _truncate_utf8_bytes(prompt, MAX_PROMPT_BYTES)
    cmd: list[str] = [
        _resolve_agy_bin(),
        "-p",
        safe_prompt,
        "--model",
        model,
        "--disable-slash-commands",
        "--output-format",
        "json",
        "--print-timeout",
        f"{timeout_seconds}s",
    ]
    if mode:
        cmd.extend(["--mode", mode])
    if json_schema is not None:
        cmd.extend(["--json-schema", json.dumps(json_schema, separators=(",", ":"))])

    env = dict(os.environ)
    env[CHILD_ENV_VAR] = "1"
    if os.name == "posix":
        local_bin = str(Path.home() / ".local" / "bin")
        current_path = env.get("PATH", "")
        path_parts = current_path.split(os.pathsep) if current_path else []
        if local_bin not in path_parts:
            env["PATH"] = f"{local_bin}{os.pathsep}{current_path}" if current_path else local_bin

    popen_kwargs: dict[str, Any] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "cwd": cwd,
        "env": env,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kwargs["start_new_session"] = True

    try:
        proc = subprocess.Popen(cmd, **popen_kwargs)
    except OSError as exc:
        return False, {"error": f"Failed to execute agy: {exc}", "model": model}

    try:
        stdout_raw, stderr_raw = proc.communicate(timeout=timeout_seconds + 15)
    except subprocess.TimeoutExpired:
        _terminate_process_group(proc)
        return False, {"error": f"agy timed out after {timeout_seconds}s", "model": model}

    stdout = (stdout_raw or "").strip()
    stderr = (stderr_raw or "").strip()
    parsed = _parse_agy_json_output(stdout)

    if parsed is None:
        return False, {
            "error": "Could not parse JSON output from agy",
            "returncode": proc.returncode,
            "model": model,
            "stdout": stdout[:4000],
            "stderr": stderr[:2000],
        }

    if proc.returncode != 0 or parsed.get("status") != "SUCCESS":
        return False, {
            "error": parsed.get("error") or f"agy exited with status {parsed.get('status')}",
            "returncode": proc.returncode,
            "model": model,
            "status": parsed.get("status"),
            "stderr": stderr[:2000],
        }

    return True, parsed


def _handle_consult_advisor(args: dict[str, Any]) -> tuple[bool, str]:
    """Execute `consult_advisor` via Gemini 4 Neon (High) in read-only plan mode."""
    phase = str(args.get("phase") or "custom").strip()
    if phase not in VALID_PHASES:
        return False, f"Error: invalid `phase` '{phase}'. Allowed: {VALID_PHASES}"
    goal = str(args.get("goal") or "").strip()
    context_summary = str(args.get("context_summary") or "").strip()
    question = str(args.get("question") or "").strip()
    if not goal or not context_summary or not question:
        return (
            False,
            "Error: `goal`, `context_summary`, and `question` must be non-empty strings.",
        )

    cwd, err = _validate_workspace_dir(args.get("workspace_path"), required=False)
    if err or cwd is None:
        return False, err or "Error: invalid `workspace_path`."

    current_effort = str(args.get("current_effort") or "unknown").strip()
    files_to_read = _normalize_str_list(args.get("files_to_read"))
    excerpts = _read_file_excerpts(cwd, files_to_read, max_per_file=15000, max_total=35000)

    prompt = f"""You are the Advisor (Gemini 4 Neon) in a hybrid multi-model workflow.
STRICT RULES:
- Your job is ONLY to analyze and advise—never modify files and NEVER call any tools (`run_command`, `read_url_content`, `search_web`, file writes, or extra reads). Answer directly in one turn from the information below.
- Keep internal reasoning concise and respond in the same language as the Goal / Question.

## Consultation Phase
{phase}

## Current Main Session Model / Effort
{current_effort}

## Goal
{goal}

## Context Summary
{context_summary}

## Specific Question
{question}
"""
    if excerpts:
        prompt += f"\n## File Excerpts\n{excerpts}\n"

    prompt += """
## Decision Rules
1. Evaluate complexity (`trivial`, `standard`, `complex`, `critical`) and `recommended_effort` (`low`, `medium`, `high`, `xhigh`).
2. Decide `escalation_decision`:
   - `continue_main`: current model/effort is sufficient to coordinate or finish.
   - `delegate_xhigh_hydrogen`: task needs deeper thinking (`xhigh`) on a focused implementation/debugging step via `run_escalated_worker` (`gemini-4-hydrogen-xhigh`).
   - `delegate_neon`: task requires deep architectural/reasoning execution via `run_escalated_worker` (`gemini-4-neon-high` or `gemini-4-neon-xhigh`).
   - `delegate_carbon`: task requires maximum long-horizon rigor via `run_escalated_worker` (`gemini-4-carbon-high`).
3. Choose `subagents_to_launch` from: `advisor-researcher` (read-only flash search), `advisor-worker` (standard delegated work), `run_escalated_worker` (high-effort worker), `run_reviewer` (Carbon pre-finish review), or `none`.
4. Keep `guidance` sharp and concise (~100-150 words), highlighting the `main_risk` and concrete `next_step`.
"""

    ok, data = _run_agy(
        prompt=prompt,
        model=ADVISOR_MODEL,
        cwd=cwd,
        timeout_seconds=120,
        json_schema=ADVISOR_RESPONSE_SCHEMA,
        mode="plan",
    )
    if not ok:
        return False, json.dumps(data, ensure_ascii=False, indent=2)

    structured = data.get("structured_output")
    if structured is None:
        raw_resp = _extract_response_text(data)
        try:
            structured = json.loads(raw_resp)
        except json.JSONDecodeError:
            structured = {"raw_response": raw_resp}

    result = {
        "advisor_model": ADVISOR_MODEL,
        "duration_seconds": data.get("duration_seconds"),
        "usage": data.get("usage"),
        "advice": structured,
    }
    return True, json.dumps(result, ensure_ascii=False, indent=2)


def _handle_run_reviewer(args: dict[str, Any]) -> tuple[bool, str]:
    """Execute `run_reviewer` via Gemini 4 Carbon (High) in read-only plan mode."""
    goal = str(args.get("goal") or "").strip()
    if not goal:
        return False, "Error: `goal` must be a non-empty string."

    cwd, err = _validate_workspace_dir(args.get("workspace_path"), required=True)
    if err or cwd is None:
        return False, err or "Error: invalid `workspace_path`."

    files_touched = _normalize_str_list(args.get("files_touched"))
    base_ref = str(args.get("base_ref") or "HEAD").strip()

    review_context = _collect_review_context(
        workspace_dir=cwd,
        base_ref=base_ref,
        files_touched=files_touched,
    )

    prompt = f"""You are `run_reviewer` (Gemini 4 Carbon), an independent senior code reviewer.
STRICT RULES:
- Do NOT modify any files and NEVER call ANY tools (`run_command`, `read_url_content`, `search_web`, file writes, or extra file reads). Rely strictly on the git status, diff, and file contents provided below so you finish in a single concise turn.
- Keep internal deliberation concise and focus only on high-signal defects.
- Report ONLY real, verified problems ordered by severity (`CRITICAL`, `HIGH`, `MEDIUM`, `LOW`), with `file:line` references.
- Check: correctness against the goal, edge cases, regressions, error handling, security bugs, and missing verification/tests.
- If you find nothing significant, state so concisely and note any residual testing gaps.
- Respond in the same language as the Goal.

## Goal
{goal}

{review_context}
"""

    ok, data = _run_agy(
        prompt=prompt,
        model=REVIEWER_MODEL,
        cwd=cwd,
        timeout_seconds=300,
        mode="plan",
    )
    if not ok:
        return False, json.dumps(data, ensure_ascii=False, indent=2)

    result = {
        "reviewer_model": REVIEWER_MODEL,
        "duration_seconds": data.get("duration_seconds"),
        "usage": data.get("usage"),
        "review": _extract_response_text(data),
    }
    return True, json.dumps(result, ensure_ascii=False, indent=2)


def _handle_run_escalated_worker(args: dict[str, Any]) -> tuple[bool, str]:
    """Execute `run_escalated_worker` via a pinned high-effort/capable model."""
    task = str(args.get("task") or "").strip()
    if not task:
        return False, "Error: `task` must be a non-empty string."

    cwd, err = _validate_workspace_dir(args.get("workspace_path"), required=True)
    if err or cwd is None:
        return False, err or "Error: invalid `workspace_path`."

    target_model = str(args.get("target_model") or "gemini-4-hydrogen-xhigh").strip()
    if target_model not in ESCALATED_MODELS:
        return False, f"Invalid target_model '{target_model}'. Allowed: {ESCALATED_MODELS}"
    mode = str(args.get("mode") or "accept-edits").strip()
    if mode not in ("accept-edits", "plan"):
        return False, f"Invalid mode '{mode}'. Allowed: accept-edits, plan"

    excerpts = _read_file_excerpts(
        cwd, _normalize_str_list(args.get("files_to_read")), max_per_file=15000, max_total=35000
    )

    prompt = f"""You are an escalated specialist worker ({target_model}) running in `{mode}` mode.
STRICT RULES:
1. NEVER call `run_command`, `read_url_content`, `search_web`, `consult_advisor`, `run_reviewer`, or `run_escalated_worker` (headless runs must not block on command/network approvals).
2. Stick strictly to the delegated task and target scope; avoid unrelated edits.
3. If in `plan` mode, do NOT modify files—provide a concrete, verified technical diagnosis or patch plan.
4. If in `accept-edits` mode, apply clean, minimal edits directly to the target files and leave shell/test execution to the main interactive agent.
5. Report concisely: files modified/inspected, exact summary of work done, and exact commands the main agent should run to verify.
6. Respond in the same language as the Task.

## Task
{task}
"""
    if excerpts:
        prompt += f"\n## File Excerpts\n{excerpts}\n"

    ok, data = _run_agy(
        prompt=prompt,
        model=target_model,
        cwd=cwd,
        timeout_seconds=300,
        mode=mode,
    )
    if not ok:
        return False, json.dumps(data, ensure_ascii=False, indent=2)

    result = {
        "worker_model": target_model,
        "mode": mode,
        "duration_seconds": data.get("duration_seconds"),
        "usage": data.get("usage"),
        "output": _extract_response_text(data),
    }
    return True, json.dumps(result, ensure_ascii=False, indent=2)


def _send_response(payload: dict[str, Any]) -> None:
    """Write a single newline-delimited UTF-8 JSON-RPC message to stdout."""
    data = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


def _make_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _handle_request(msg: Any) -> dict[str, Any] | None:
    if not isinstance(msg, dict):
        return _make_error(None, -32600, "Invalid Request: expected a JSON object")

    method = msg.get("method")
    req_id = msg.get("id")
    raw_params = msg.get("params")

    if req_id is None:
        return None

    if not isinstance(method, str):
        return _make_error(req_id, -32600, "Invalid Request: `method` must be a string")

    if raw_params is None:
        params: dict[str, Any] = {}
    elif isinstance(raw_params, dict):
        params = raw_params
    else:
        return _make_error(req_id, -32602, "Invalid params: expected a JSON object")

    if method == "initialize":
        proto = params.get("protocolVersion")
        if not isinstance(proto, str) or not proto.strip():
            proto = "2024-11-05"
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": proto,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "antigravity-advisor", "version": "1.1.0"},
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": []}}

    if method == "prompts/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"prompts": []}}

    if method == "tools/list":
        if os.environ.get(CHILD_ENV_VAR) == "1":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": []}}
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}

    if method == "tools/call":
        if os.environ.get(CHILD_ENV_VAR) == "1":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": "Error: advisor MCP tools are disabled inside nested child sessions.",
                        }
                    ],
                    "isError": True,
                },
            }

        tool_name = params.get("name")
        if not isinstance(tool_name, str) or not tool_name.strip():
            return _make_error(req_id, -32602, "Invalid params: `name` must be a non-empty string")

        raw_arguments = params.get("arguments")
        if raw_arguments is None:
            arguments: dict[str, Any] = {}
        elif isinstance(raw_arguments, dict):
            arguments = raw_arguments
        else:
            return _make_error(req_id, -32602, "Invalid params: `arguments` must be a JSON object")

        if tool_name == "consult_advisor":
            ok, text = _handle_consult_advisor(arguments)
        elif tool_name == "run_reviewer":
            ok, text = _handle_run_reviewer(arguments)
        elif tool_name == "run_escalated_worker":
            ok, text = _handle_run_escalated_worker(arguments)
        else:
            return _make_error(req_id, -32601, f"Unknown tool: {tool_name}")

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "content": [{"type": "text", "text": text}],
                "isError": not ok,
            },
        }

    return _make_error(req_id, -32601, f"Method not found: {method}")


def _read_message() -> Any:
    """Read one JSON-RPC message using byte-accurate Content-Length or NDJSON."""
    stream = sys.stdin.buffer
    while True:
        raw_line = stream.readline()
        if not raw_line:
            return None
        stripped = raw_line.strip()
        if not stripped:
            continue
        if stripped.startswith(b"{") or stripped.startswith(b"["):
            return json.loads(stripped.decode("utf-8"))

        headers: dict[str, str] = {}
        header_line = raw_line
        while header_line and header_line.strip():
            decoded = header_line.decode("ascii", errors="replace").strip()
            if ":" not in decoded:
                raise ValueError(f"Malformed framing header: {decoded!r}")
            key, val = decoded.split(":", 1)
            headers[key.strip().lower()] = val.strip()
            header_line = stream.readline()

        if "content-length" not in headers:
            raise ValueError("Missing Content-Length header")
        length = int(headers["content-length"])
        if length < 0:
            raise ValueError("Negative Content-Length header")
        body = stream.read(length)
        if len(body) < length:
            return None
        return json.loads(body.decode("utf-8"))


def main() -> None:
    while True:
        try:
            msg = _read_message()
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
            _send_response(_make_error(None, -32700, f"Parse error: {exc}"))
            continue
        if msg is None:
            break
        try:
            response = _handle_request(msg)
        except Exception as exc:  # pragma: no cover - defensive stdio guard
            req_id = msg.get("id") if isinstance(msg, dict) else None
            if req_id is not None:
                response = _make_error(req_id, -32603, f"Internal error: {exc}")
            else:
                response = None
        if response is not None:
            _send_response(response)


if __name__ == "__main__":
    main()
