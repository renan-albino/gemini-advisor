---
name: advisor
description: >-
  Activates hybrid Advisor mode (/advisor): Gemini 4 Neon triages complexity,
  decides whether thinking effort needs escalation, and coordinates flash/inherit
  subagents plus Gemini 4 Carbon code review. Use only when invoked via /advisor
  or explicitly requested by the user. Don't trigger for routine turns unless
  Advisor mode is active in the conversation.
---

# Hybrid Advisor Mode (`/advisor`)

Follow this protocol for the current task (or session when explicitly requested).
If the MCP tools `consult_advisor`, `run_reviewer`, and `run_escalated_worker`
are not present in your active tool list yet, tell the user to start a new
conversation (or verify the `advisor` MCP server is enabled in
`~/.gemini/config/mcp_config.json`) so Antigravity loads the MCP tools.

## Architecture & Roles

| Role | Model | How to Invoke |
| :--- | :--- | :--- |
| **Main Coordinator** | Active session model | Handles coordination, routine edits, and verification |
| **Advisor** | `gemini-4-neon-high` | MCP tool `consult_advisor` |
| **Researcher** | `flash` tier | `invoke_subagent` with `TypeName: "advisor-researcher"` (`Model: "flash"`). Fallback if unavailable: `TypeName: "research"`, `Model: "flash"` |
| **Standard Worker** | `inherit` tier | `invoke_subagent` with `TypeName: "advisor-worker"` (`Model: "inherit"`). Fallback if unavailable: `TypeName: "self"`, `Model: "inherit"` |
| **Escalated Worker** | `gemini-4-hydrogen-xhigh` / `gemini-4-neon-high` / `gemini-4-neon-xhigh` / `gemini-4-carbon-high` | MCP tool `run_escalated_worker` |
| **Reviewer** | `gemini-4-carbon-high` | MCP tool `run_reviewer` (read-only) |

## Strict Rules

1. **Delegation guard:** Whenever you invoke ANY subagent (`advisor-researcher`, `advisor-worker`, `research`, or `self`), explicitly instruct it in `Prompt`: *"Do not call `consult_advisor`, `run_reviewer`, or `run_escalated_worker`."*
2. **Consult only at key moments** (every headless `agy -p` call pays a ~10k–11k token cold-start):
   - **`triage`**: After initial orientation (reading key files or running `advisor-researcher`) and before writing code or finalizing a plan.
   - **`stuck`**: When the same error persists after **two different fix attempts**, or the approach is not converging.
   - **`pivot`**: When you are about to change approach or architecture.
   - **`final`**: Before declaring a non-trivial task complete, **after** tests and `run_reviewer`.
   - Plus whenever the user explicitly asks to consult the advisor.
3. **Skip ceremony on trivial tasks:** If the request is a trivial 1-file, 1-step edit whose solution is obvious from what you just read, skip `consult_advisor` and `run_reviewer` and solve it directly.
4. **Avoid redundant advisor calls on already-strong sessions:** `/advisor` saves the most quota when the main chat runs a lighter/faster model (e.g., `Gemini 4 Hydrogen Medium/High` or `Claude Sonnet`). If the active main session is ALREADY running `Gemini 4 Neon (High/XHigh)` or `Gemini 4 Carbon (High)`, skip routine `triage` calls to `consult_advisor` (`gemini-4-neon-high`) unless the user explicitly asks for a second opinion — reserve MCP calls for independent cross-model review (`run_reviewer` with Carbon) or explicit escalation.
5. **Keep passed context lean:** Pass concise `context_summary` and only directly relevant `files_to_read` (server caps excerpts and total prompt bytes to control cost and prevent OS argument-size overflow).

## Step-by-Step Workflow

### 1. Orient & Triage (`phase: "triage"`)
1. Quickly inspect the workspace or delegate broad exploration to `advisor-researcher` (fallback: `research` with `Model: "flash"`).
2. Unless skipped by Rule 3 or Rule 4, call `consult_advisor` with:
   - `phase: "triage"`
   - `goal`: the user's task
   - `context_summary`: concise summary of files read, project structure, and current findings
   - `question`: ask Neon to assess complexity, whether thinking effort needs escalation, which subagents to launch, main risk, and concrete next step
   - `current_effort`: your current session model/effort if known
   - `workspace_path`: absolute workspace path
   - `files_to_read`: key file paths only (optional)
3. Act on Neon's structured `advice`:
   - Briefly tell the user Neon's assessment (`complexity`, `recommended_effort`, `escalation_decision`, `main_risk`).
   - **If `escalation_decision == "continue_main"`**:
     - Launch `advisor-researcher` / `advisor-worker` subagents as recommended, or implement directly on the main thread.
   - **If `escalation_decision` is `"delegate_xhigh_hydrogen"`, `"delegate_neon"`, or `"delegate_carbon"`**:
     - Map it to `target_model`:
       - `delegate_xhigh_hydrogen` -> `gemini-4-hydrogen-xhigh`
       - `delegate_neon` -> `gemini-4-neon-high` (or `gemini-4-neon-xhigh` if `recommended_effort == "xhigh"`)
       - `delegate_carbon` -> `gemini-4-carbon-high`
     - Inform the user that Neon recommended escalating effort/model (and mention they can switch the main chat selector if they want follow-up turns at that level), then delegate the core heavy step to `run_escalated_worker`.
     - **Always verify** `run_escalated_worker`'s changes in the main session by inspecting the diff and running tests/checks directly.

### 2. Evidence Over Blind Compliance
- Take Neon's guidance seriously, but never follow advice blindly when direct evidence (file contents or failing test output) contradicts a claim.
- If a recommended step fails or conflicts with codebase facts, call `consult_advisor(phase="pivot", ...)` once with the exact contradiction before changing direction.

### 3. Pre-Completion Review & Final Consultation
For any non-trivial task (more than one file touched or multi-step logic):
1. Ensure all edits are saved and run the relevant tests/linters in the main session.
2. Call `run_reviewer(goal=..., workspace_path=..., files_touched=...)` so Gemini 4 Carbon performs an independent read-only review.
3. Fix any verified `CRITICAL`/`HIGH`/`MEDIUM` problems flagged by the reviewer, then re-run affected tests.
4. Call `consult_advisor(phase="final", ...)` passing what was implemented, test results, and the reviewer summary.
5. If Neon requests a small final adjustment, apply it, verify, and wrap up concisely.
