"""Offline unit and stdio protocol tests for mcp/advisor_server.py.

Runs with Python's built-in unittest (no external dependencies, zero API calls):
    python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
SERVER_PATH = REPO_ROOT / "mcp" / "advisor_server.py"


def _load_server_module():
    spec = importlib.util.spec_from_file_location("advisor_server", SERVER_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _frame_lsp(obj: dict, extra_header: str = "") -> bytes:
    body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    header = f"{extra_header}Content-Length: {len(body)}\r\n\r\n".encode("ascii")
    return header + body


class AdvisorServerUnitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mod = _load_server_module()

    def test_normalize_str_list(self) -> None:
        self.assertEqual(self.mod._normalize_str_list(None), [])
        self.assertEqual(self.mod._normalize_str_list(""), [])
        self.assertEqual(self.mod._normalize_str_list("  auth.py  "), ["auth.py"])
        self.assertEqual(
            self.mod._normalize_str_list(["a.py", " ", 123, " b.py "]),
            ["a.py", "b.py"],
        )
        self.assertEqual(self.mod._normalize_str_list(42), [])

    def test_truncate_chars_respects_budget_strictly(self) -> None:
        text = "x" * 500
        out = self.mod._truncate_chars(text, 80, label="file")
        self.assertLessEqual(len(out), 80)
        self.assertIn("truncated", out)
        self.assertEqual(self.mod._truncate_chars("abc", 10), "abc")
        self.assertEqual(self.mod._truncate_chars("abcdef", 5), "abcde")
        self.assertEqual(self.mod._truncate_chars("abcdef", 0), "")

    def test_truncate_utf8_bytes_prevents_e2big(self) -> None:
        big = "ação 🚀 " * 20000
        capped = self.mod._truncate_utf8_bytes(big, self.mod.MAX_PROMPT_BYTES)
        self.assertLessEqual(len(capped.encode("utf-8")), self.mod.MAX_PROMPT_BYTES)
        self.assertIn("OS argv byte limit", capped)

    def test_validate_workspace_dir_rejects_invalid_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            resolved, err = self.mod._validate_workspace_dir(tmpdir, required=True)
            self.assertIsNone(err)
            self.assertEqual(resolved, str(pathlib.Path(tmpdir).resolve()))

        bad_path = "/nonexistent/antigravity/advisor/test/path"
        resolved, err = self.mod._validate_workspace_dir(bad_path, required=True)
        self.assertIsNone(resolved)
        self.assertIsNotNone(err)

        resolved_opt, err_opt = self.mod._validate_workspace_dir(bad_path, required=False)
        self.assertIsNone(resolved_opt)
        self.assertIsNotNone(err_opt)

        resolved_missing, err_missing = self.mod._validate_workspace_dir("", required=True)
        self.assertIsNone(resolved_missing)
        self.assertIsNotNone(err_missing)

        resolved_home, err_home = self.mod._validate_workspace_dir(None, required=False)
        self.assertIsNone(err_home)
        self.assertEqual(resolved_home, str(pathlib.Path.home()))

    def test_parse_agy_json_output_variants(self) -> None:
        single = '{"status":"SUCCESS","response":"ok"}'
        self.assertEqual(self.mod._parse_agy_json_output(single)["status"], "SUCCESS")

        pretty = '{\n  "status": "SUCCESS",\n  "response": "multiline"\n}'
        self.assertEqual(self.mod._parse_agy_json_output(pretty)["response"], "multiline")

        prefixed = 'warning: something\n{\n  "status": "SUCCESS",\n  "response": "after log"\n}'
        self.assertEqual(self.mod._parse_agy_json_output(prefixed)["response"], "after log")

        self.assertIsNone(self.mod._parse_agy_json_output("not json at all"))

    def test_collect_review_context_handles_no_head_and_utf8_filenames(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            subprocess.run(["git", "-C", tmpdir, "init", "-q"], check=True)
            staged = pathlib.Path(tmpdir) / "staged.py"
            staged.write_text("def greet():\n    return 'hi'\n", encoding="utf-8")
            subprocess.run(["git", "-C", tmpdir, "add", "staged.py"], check=True)

            accented = pathlib.Path(tmpdir) / "arquivo com espaço ação.py"
            accented.write_text("msg = 'olá'\n", encoding="utf-8")

            ctx = self.mod._collect_review_context(tmpdir)
            self.assertIn("staged (--cached)", ctx)
            self.assertIn("def greet():", ctx)
            self.assertIn("arquivo com espaço ação.py", ctx)
            self.assertIn("msg = 'olá'", ctx)
            self.assertNotIn("[not found", ctx)

    def test_prioritize_review_files_puts_code_before_docs(self) -> None:
        ordered = self.mod._prioritize_review_files(
            untracked_paths=["README.md", "docs/guide.md", "src/app.py", "install.sh", "LICENSE"],
            touched_list=["install.sh"],
            include_all_touched=True,
        )
        self.assertEqual(
            ordered,
            ["install.sh", "src/app.py", "README.md", "docs/guide.md", "LICENSE"],
        )

    def test_terminate_process_group_kills_and_closes_pipes(self) -> None:
        proc = subprocess.Popen(
            ["sleep", "30"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        self.mod._terminate_process_group(proc)
        self.assertIsNotNone(proc.poll())
        assert proc.stdout is not None and proc.stderr is not None
        self.assertTrue(proc.stdout.closed)
        self.assertTrue(proc.stderr.closed)

    def test_translate_path_for_runtime_under_wsl(self) -> None:
        with (
            mock.patch.object(self.mod, "_is_wsl", return_value=True),
            mock.patch.object(self.mod, "_wslpath_to_unix", return_value=None),
        ):
            self.assertEqual(
                self.mod._translate_path_for_runtime(r"C:\Users\Desktop\project"),
                "/mnt/c/Users/Desktop/project",
            )
            self.assertEqual(
                self.mod._translate_path_for_runtime("D:/work/app"),
                "/mnt/d/work/app",
            )
            self.assertEqual(
                self.mod._translate_path_for_runtime("C:"),
                "/mnt/c",
            )
            self.assertEqual(
                self.mod._translate_path_for_runtime(r"\\wsl$\Ubuntu-22.04\home\user\repo"),
                "/home/user/repo",
            )
            self.assertEqual(
                self.mod._translate_path_for_runtime(r"\\wsl.localhost\Ubuntu-22.04\home\user\repo"),
                "/home/user/repo",
            )
            self.assertEqual(
                self.mod._translate_path_for_runtime(r"src\auth\login.py", allow_relative_backslash=True),
                "src/auth/login.py",
            )
            self.assertEqual(
                self.mod._translate_path_for_runtime("/home/user/already-posix"),
                "/home/user/already-posix",
            )

        with (
            mock.patch.object(self.mod, "_is_wsl", return_value=True),
            mock.patch.object(self.mod, "_wslpath_to_unix", return_value="/custom/c/proj"),
        ):
            self.assertEqual(
                self.mod._translate_path_for_runtime(r"C:\proj"),
                "/custom/c/proj",
            )

        with mock.patch.object(self.mod, "_is_wsl", return_value=False):
            self.assertEqual(
                self.mod._translate_path_for_runtime(r"C:\Users\Desktop\project"),
                r"C:\Users\Desktop\project",
            )

    def test_normalize_touched_paths_maps_wsl_abs_to_workspace_relative(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            resolved_tmp = str(pathlib.Path(tmpdir).resolve())
            with (
                mock.patch.object(self.mod, "_is_wsl", return_value=True),
                mock.patch.object(
                    self.mod,
                    "_wslpath_to_unix",
                    side_effect=lambda p: (
                        f"{resolved_tmp}/src/app.py"
                        if p == r"C:\proj\src\app.py"
                        else "/mnt/d/outside.py"
                    ),
                ),
            ):
                normalized = self.mod._normalize_touched_paths(
                    resolved_tmp,
                    [r"C:\proj\src\app.py", r"src\utils.py", r"D:\outside.py"],
                )
                self.assertEqual(
                    normalized,
                    ["src/app.py", "src/utils.py", "/mnt/d/outside.py"],
                )


class AdvisorServerStdioProtocolTests(unittest.TestCase):
    def _run_stdio(self, payload: bytes, env_override: dict[str, str] | None = None) -> list[dict]:
        env = dict(os.environ)
        env.pop("AGY_ADVISOR_CHILD", None)
        if env_override:
            env.update(env_override)
        proc = subprocess.run(
            ["python3", str(SERVER_PATH)],
            input=payload,
            capture_output=True,
            env=env,
            timeout=15,
            check=True,
        )
        return [json.loads(line.decode("utf-8")) for line in proc.stdout.splitlines() if line.strip()]

    def test_ndjson_handshake_and_tools_list(self) -> None:
        payload = "\n".join(
            [
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {"protocolVersion": "2024-11-05"},
                    }
                ),
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
                json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list"}),
                json.dumps({"jsonrpc": "2.0", "id": 4, "method": "resources/list"}),
                json.dumps({"jsonrpc": "2.0", "id": 5, "method": "prompts/list"}),
            ]
        ).encode("utf-8") + b"\n"

        responses = self._run_stdio(payload)
        self.assertEqual(len(responses), 5)
        self.assertEqual(responses[0]["result"]["serverInfo"]["name"], "antigravity-advisor")
        self.assertEqual(responses[1]["result"], {})
        tool_names = [t["name"] for t in responses[2]["result"]["tools"]]
        self.assertEqual(tool_names, ["consult_advisor", "run_reviewer", "run_escalated_worker"])

    def test_recursion_guard_hides_and_blocks_tools(self) -> None:
        payload = "\n".join(
            [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}),
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {"name": "consult_advisor", "arguments": {}},
                    }
                ),
            ]
        ).encode("utf-8") + b"\n"

        responses = self._run_stdio(payload, env_override={"AGY_ADVISOR_CHILD": "1"})
        self.assertEqual(responses[0]["result"]["tools"], [])
        self.assertTrue(responses[1]["result"]["isError"])

    def test_byte_accurate_content_length_and_error_codes(self) -> None:
        payload = (
            _frame_lsp(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {"protocolVersion": "2024-11-05", "note": "ação é ótimo 🚀"},
                },
                extra_header="Content-Type: application/vscode-jsonrpc; charset=utf-8\r\n",
            )
            + _frame_lsp({"jsonrpc": "2.0", "id": 2, "method": "ping"})
            + b"Content-Length: invalid\r\n\r\n"
            + (json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": []}) + "\n").encode("utf-8")
            + (
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 4,
                        "method": "tools/call",
                        "params": {"name": "consult_advisor", "arguments": "not-an-object"},
                    }
                )
                + "\n"
            ).encode("utf-8")
            + (
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 5,
                        "method": "tools/call",
                        "params": {
                            "name": "consult_advisor",
                            "arguments": {
                                "phase": "unknown",
                                "goal": "g",
                                "context_summary": "c",
                                "question": "q",
                            },
                        },
                    }
                )
                + "\n"
            ).encode("utf-8")
            + (
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 6,
                        "method": "tools/call",
                        "params": {
                            "name": "run_reviewer",
                            "arguments": {"goal": "g", "workspace_path": "/nonexistent/path/xyz"},
                        },
                    }
                )
                + "\n"
            ).encode("utf-8")
        )

        responses = self._run_stdio(payload)
        self.assertEqual(responses[0]["id"], 1)
        self.assertEqual(responses[1]["id"], 2)
        self.assertEqual(responses[2]["error"]["code"], -32700)
        self.assertEqual(responses[3]["error"]["code"], -32602)
        self.assertEqual(responses[4]["error"]["code"], -32602)
        self.assertTrue(responses[5]["result"]["isError"])
        self.assertTrue(responses[6]["result"]["isError"])
        self.assertIn("does not exist", responses[6]["result"]["content"][0]["text"])


if __name__ == "__main__":
    unittest.main()
