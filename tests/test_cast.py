import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from unittest.mock import patch

import cast


SCRIPT = Path(cast.__file__).resolve()


class AgentCastTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.config = self.root / "config"
        self.cache = self.root / "cache"
        self.config_file = self.config / "config.json"
        self.profiles = self.config / "profiles.json"
        self.env = dict(os.environ, AGENT_CAST_CONFIG_DIR=str(self.config),
                        AGENT_CAST_CACHE_DIR=str(self.cache), PYTHONUTF8="1")
        self.env.pop("PI_CODING_AGENT_DIR", None)
        self.discovery = {"piModelsFiles": [], "agy": False}
        cast.write_json(self.config_file, {"sources": self.discovery})

    def cli(self, *args, stdin=None, ok=True):
        result = subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], env=self.env,
                                cwd=self.root, input=stdin, capture_output=True,
                                encoding="utf-8", timeout=10)
        if ok:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def script(self, name, source):
        path = self.root / name
        path.write_text(textwrap.dedent(source), encoding="utf-8")
        return path

    def repo(self):
        if not shutil.which("git"):
            self.skipTest("git is required for the workspace tests")
        path = self.root / "repo"
        path.mkdir()

        def git(*cmd):
            subprocess.run(["git", "-c", "user.name=Cast Test", "-c", "user.email=cast@example.com",
                            "-c", "commit.gpgsign=false", *cmd], cwd=path, check=True, capture_output=True)

        git("init", "-q")
        (path / "example.txt").write_text("committed\n", encoding="utf-8")
        git("add", "example.txt")
        git("commit", "-qm", "initial")
        return path

    def test_jsonc_and_pi_discovery(self):
        text = r'''
            {
              "providers": {
                "provider": {
                  "baseUrl": "https://example.com/a/*keep*/?q=//keep",
                  "note": "embedded \"quote\", } and \\ // keep",
                  "models": [ {"id": "test-one",}, /* block
                  comment */ {"id": "test-two"}, ], // line comment
                },
              },
            }
        '''
        data = cast.parse_jsonc(text)["providers"]["provider"]
        self.assertEqual(data["baseUrl"], "https://example.com/a/*keep*/?q=//keep")
        self.assertEqual(data["note"], 'embedded "quote", } and \\ // keep')
        models = self.script("models.json", text)
        paths = [models, self.root / ".." / self.root.name / "models.json"]
        self.assertEqual(list(cast.pi_models({"piModelsFiles": paths})),
                         ["provider/test-one", "provider/test-two"])
        with patch.dict(os.environ, {"PI_CODING_AGENT_DIR": str(self.root), "HOME": str(self.root),
                                     "USERPROFILE": str(self.root)}):
            default = self.root / ".pi" / "agent-headless" / "models.json"
            cast.write_json(default, {"providers": {"headless": {"models": [{"id": "headless-model"}]}}})
            self.assertEqual(list(cast.pi_models({})),
                             ["provider/test-one", "provider/test-two", "headless/headless-model"])

    def test_agy_output_and_cache(self):
        raw = (b"Fetching available models...\n"
               b"\x1b[33mloading\x1b[0m\r\x1b[2Kgemini-4-neon-high\tGemini 4 Neon\r\n"
               b"claude-opus-5-5-high Claude Opus\n"
               b"gpt-4.1 GPT 4.1\n"
               b"gemini-4-neon-high Duplicate\n"
               b"not-a-model!\n")
        expected = ["gemini-4-neon-high", "claude-opus-5-5-high", "gpt-4.1"]
        cache = self.cache / "agy-models.json"
        self.assertEqual(cast.parse_agy_models(raw.decode()), expected)
        with patch.object(cast.shutil, "which", return_value="/the/agy"), \
                patch.object(cast.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, raw)) as probe:
            self.assertEqual(cast.agy_models(cache, False), expected)
            probe.assert_called_once_with(["/the/agy", "models"], capture_output=True, check=True, timeout=15)
            self.assertEqual(json.loads(cache.read_text(encoding="utf-8")), expected)
            self.assertEqual(cast.agy_models(cache, False), expected)
            self.assertEqual(probe.call_count, 1)
            self.assertEqual(cast.agy_models(cache, True), expected)
            self.assertEqual(probe.call_count, 2)
            expired = time.time() - cast.CACHE_TTL - 60
            os.utime(cache, (expired, expired))
            probe.side_effect = FileNotFoundError()
            self.assertEqual(cast.agy_models(cache, False), [])
            self.assertEqual(probe.call_count, 3)

    def test_profile_join_and_show(self):
        cast.write_json(self.profiles, {"models": [
            {"label": "B first", "match": "(^|/)b-", "strengths": "B strength"},
            {"label": "A", "match": ["/a-", "^b-"], "caution": "A caution"},
            {"label": "Stale", "match": "^missing"},
        ]})
        pi_file = self.root / "pi-models.json"
        cast.write_json(pi_file, {"providers": {"provider": {"models": [{"id": "b-pi"}, {"id": "u-pi"}]}}})
        cast.write_json(self.cache / "agy-models.json", ["b-var-high", "b-var-low", "b-var-xhigh", "u-high", "u-low"])
        extra_ids = [f"b-{i:02d}" for i in range(13)] + ["b-only-high", "b-var-high"]
        cast.write_json(self.config_file, {
            "sources": {"piModelsFiles": [str(pi_file)], "agy": True},
            "extraModels": ["bare-id", *extra_ids],
            "members": {
                "example": {"type": "agy", "cmd": ["agy"], "model": "pi/A-1"},
                "dup": {"type": "agy", "cmd": ["agy"], "model": "b-var-high"},
            },
        })
        data = json.loads(self.cli("roster", "--json").stdout)
        expected_b_extra = [f"b-{i:02d}" for i in range(13)] + ["b-only-high"]
        expected_b_agy = ["b-var-high", "b-var-low", "b-var-xhigh"]
        self.assertEqual(data["models"], [
            {
                "label": "B first",
                "strengths": "B strength",
                "bySource": {"pi": ["provider/b-pi"], "agy": expected_b_agy, "extra": expected_b_extra},
                "ids": sorted(["provider/b-pi", *expected_b_agy, *expected_b_extra]),
            },
            {
                "label": "A",
                "caution": "A caution",
                "bySource": {"member": ["pi/A-1"]},
                "ids": ["pi/A-1"],
            },
        ])
        self.assertEqual(data["unprofiled"], ["bare-id", "provider/u-pi", "u-high", "u-low"])
        self.assertEqual(data["unprofiledBySource"], {
            "pi": ["provider/u-pi"],
            "agy": ["u-high", "u-low"],
            "extra": ["bare-id"],
        })
        self.assertIn("example", data["members"])
        output = self.cli("show").stdout
        self.assertIn(
            f"B first：[pi] provider/b-pi | [agy] b-var-{{low,high,xhigh}} | [extra] {', '.join(f'b-{i:02d}' for i in range(13))}, b-only-high",
            output,
        )
        self.assertIn("A：[member] pi/A-1", output)
        self.assertNotIn("more)", output)
        self.assertNotIn("Stale", output)
        self.assertIn("其他可用（未标注）：[pi] provider/u-pi | [agy] u-{low,high} | [extra] bare-id", output)

    def test_show_without_profiles_or_members(self):
        output = self.cli("show").stdout
        self.assertIn("profiles.example.json", output)
        self.assertNotIn("回退成员", output)

    def test_config_dir_prefers_skill_directory_when_present(self):
        skill = self.root / "skill"
        skill.mkdir()
        with patch.object(cast, "SCRIPT_DIR", skill), patch.dict(os.environ, {}, clear=False):
            os.environ.pop("AGENT_CAST_CONFIG_DIR", None)
            self.assertEqual(cast.config_dir(), Path("~/.config/agent-cast").expanduser())
            (skill / "profiles.json").write_text('{"models": []}', encoding="utf-8")
            self.assertEqual(cast.config_dir(), skill)
            os.environ["AGENT_CAST_CONFIG_DIR"] = str(self.config)
            self.assertEqual(cast.config_dir(), self.config)

    def test_scene_override_sorting_and_rounds(self):
        scenes = self.config / "scenes"
        scenes.mkdir()
        (scenes / "review.md").write_text(textwrap.dedent('''\
            ---
            no: 1
            name: 我的审查
            access: read
            gist: A: B
            task: Your task
            after: Check notes
            ---
            First prompt

            === 再来一轮 ===
            Follow-up prompt
        '''), encoding="utf-8")
        (scenes / "extra.md").write_text("---\nname: Extra\naccess: write\n---\nBody\n", encoding="utf-8")
        data = json.loads(self.cli("show", "--json").stdout)
        self.assertEqual([s["id"] for s in data["scenes"]], ["plan", "review", "check", "work", "ask", "extra"])
        self.assertEqual(data["scenes"][1], {"id": "review", "name": "我的审查", "access": "read", "gist": "A: B"})
        self.assertIn("First prompt", self.cli("scene", "review").stdout)
        output = self.cli("scene", "我的审查", "--round", 2).stdout
        for field in ("我的审查", "read", "Your task", "Check notes", "Follow-up prompt"):
            self.assertIn(field, output)
        self.assertNotIn("First prompt", output)
        self.assertIn("没有第二轮", self.cli("scene", "extra", "--round", 2, ok=False).stderr)

    def test_member_crud(self):
        self.cli("member", "example", "acp", "--", "my-tool", "--keep-this", "value with spaces",
                 "--effort", "low", "--model", "test-model")
        def read_config():
            return json.loads(self.config_file.read_text(encoding="utf-8"))

        self.assertEqual(read_config()["members"]["example"], {
            "type": "acp", "cmd": ["my-tool", "--keep-this", "value with spaces"],
            "model": "test-model", "effort": "low",
        })
        self.assertIn("example (acp): my-tool", self.cli("member", "--list").stdout)
        self.cli("member", "example", "agy", "agy")
        self.assertEqual(read_config()["members"]["example"], {"type": "agy", "cmd": ["agy"]})
        self.cli("member", "--remove", "example")
        self.assertEqual(self.cli("member", "--list").stdout, "")
        self.assertEqual(read_config(), {"sources": self.discovery, "members": {}})
        self.cli("member", "example", "agy", ok=False)

    def test_acp_readonly_permission_warning_and_guardrail(self):
        repo = self.repo()
        # Keep the same status code before and after to exercise dirty-file changes.
        (repo / "example.txt").write_text("already dirty\n", encoding="utf-8")
        cast.write_json(self.profiles, {"models": [{"label": "Test", "match": "test-model",
                                                   "caution": "Verify every claim."}]})
        mock = self.script("mock_acp.py", '''\
            import json
            import pathlib
            import sys

            def expect(method):
                req = json.loads(sys.stdin.readline())
                assert req["jsonrpc"] == "2.0" and req["method"] == method, req
                return req

            def send(**msg):
                print(json.dumps({"jsonrpc": "2.0", **msg}), flush=True)

            req = expect("initialize")
            assert req["params"]["protocolVersion"] == 1
            send(id=req["id"], result={"protocolVersion": 1})
            req = expect("session/new")
            assert pathlib.Path(req["params"]["cwd"]) == pathlib.Path.cwd()
            send(id=req["id"], result={"sessionId": "mock-session", "configOptions": [
                {"id": "model", "currentValue": "old"},
                {"id": "thought_level", "currentValue": "low"},
            ]})
            for key, value in [("model", "test-model"), ("thought_level", "high")]:
                req = expect("session/set_config_option")
                assert req["params"] == {"sessionId": "mock-session", "configId": key, "value": value}
                send(id=req["id"], result={})
            req = expect("session/prompt")
            prompt = req["params"]["prompt"][0]["text"]
            assert "只读" in prompt and "不得执行" in prompt and "inspect this" in prompt
            for kind, expected in [("edit", "no"), ("execute", "no"), ("read", "yes")]:
                send(id="permission", method="session/request_permission", params={
                    "sessionId": "mock-session", "toolCall": {"kind": kind}, "options": [
                        {"kind": "allow_once", "optionId": "yes"}, {"kind": "reject_once", "optionId": "no"}]})
                reply = json.loads(sys.stdin.readline())
                assert reply["id"] == "permission"
                assert reply["result"]["outcome"] == {"outcome": "selected", "optionId": expected}, reply
            pathlib.Path("example.txt").write_text("changed again")
            for part in ["mock ", "response"]:
                send(method="session/update", params={"sessionId": "mock-session", "update": {
                    "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": part}}})
            send(id=req["id"], result={"stopReason": "end_turn"})
        ''')
        self.cli("member", "reviewer", "acp", sys.executable, mock, "--model", "test-model")
        result = self.cli("run", "review", "--to", "reviewer", "--cwd", repo, "--task", "inspect this",
                          "--timeout", 5)
        for field in ("reviewer", "test-model", "mock-session", "mock response", "回收要点", "Verify every claim."):
            self.assertIn(field, result.stdout)
        self.assertIn("只读警告", result.stderr)

    def test_acp_resume_load_fallback(self):
        mock = self.script("resume_acp.py", '''\
            import json
            import sys

            methods = ["initialize", "session/resume", "session/load", "session/prompt"]
            for method in methods:
                req = json.loads(sys.stdin.readline())
                assert req["method"] == method, req
                reply = {"jsonrpc": "2.0", "id": req["id"]}
                if method != "initialize":
                    assert req["params"]["sessionId"] == "old-id", req
                if method == "session/resume":
                    reply["error"] = {"code": -32601, "message": "not supported"}
                else:
                    reply["result"] = {}
                print(json.dumps(reply), flush=True)
        ''')
        self.cli("member", "agent", "acp", sys.executable, mock)
        self.assertIn("old-id", self.cli("run", "ask", "--to", "agent", "--task", "q", "--resume", "old-id").stdout)

    def test_acp_timeout(self):
        mock = self.script("hang.py", "import time\ntime.sleep(30)\n")
        self.cli("member", "slow", "acp", sys.executable, mock)
        result = self.cli("run", "ask", "--to", "slow", "--task", "q", "--timeout", 0.2, ok=False)
        self.assertIn("执行超时", result.stderr)

    def test_agy_resume_and_bounded_git_attachment(self):
        repo = self.repo()
        (repo / "example.txt").write_text("changed line\n" * 7000, encoding="utf-8")
        mock = self.script("mock_agy.py", '''\
            import json
            import sys

            args = sys.argv[1:]
            assert args[0] == "-p", args
            prompt = args[1]
            assert args[2:] == ["--output-format", "json", "--model", "override-model", "--effort", "low",
                                "--conversation", "existing-id"], args[2:]
            assert "只读" in prompt and "不得执行" in prompt and "task from stdin" in prompt
            assert "只做轻量复核" in prompt  # Review's second round.
            attachment = prompt[prompt.index("\\n\\ngit status --short:"):]
            assert " M example.txt" in attachment
            assert "git diff:" in attachment and "+changed line" in attachment
            assert len(attachment.encode("utf-8")) <= 60 * 1024 and "[git output truncated]" in attachment
            print(json.dumps({"response": "AGY answer", "conversation_id": "existing-id"}))
        ''')
        self.cli("member", "reviewer", "agy", sys.executable, mock, "--model", "default-model")
        result = self.cli("run", "review", "--round", 2, "--to", "reviewer", "--cwd", repo, "--task", "-",
                          "--model", "override-model", "--effort", "low", "--resume", "existing-id",
                          stdin="task from stdin\n")
        self.assertIn("override-model", result.stdout)
        self.assertIn("existing-id", result.stdout)
        self.assertIn("AGY answer", result.stdout)
        self.assertEqual(result.stderr, "")

    def test_codex_events_and_claude_json(self):
        codex = self.script("mock_codex.py", '''\
            import json
            import pathlib
            import sys

            assert sys.argv[1:-1] == ["exec", "--json", "--cd", str(pathlib.Path.cwd()),
                                     "-m", "codex-model", "resume", "codex-id"]
            print(json.dumps({"type": "thread.started", "thread_id": "codex-id"}))
            for kind, text in [("agent_message", "not final"), ("reasoning", "internal"),
                               ("agent_message", "final text")]:
                print(json.dumps({"type": "item.completed", "item": {"type": kind, "text": text}}))
        ''')
        claude = self.script("mock_claude.py", '''\
            import json
            import sys

            assert sys.argv[1] == "-p" and sys.argv[3:] == ["--output-format", "json", "--model", "claude-model",
                                                            "--resume", "claude-id"]
            print(json.dumps({"result": "final text", "session_id": "claude-id"}))
        ''')
        for kind, mock in [("codex", codex), ("claude", claude)]:
            with self.subTest(kind=kind):
                self.cli("member", kind, kind, sys.executable, mock, "--model", f"{kind}-model")
                result = self.cli("run", "ask", "--to", kind, "--task", "q", "--resume", f"{kind}-id")
                self.assertIn(f"{kind}-id", result.stdout)
                self.assertIn("final text", result.stdout)
                self.assertNotIn("not final", result.stdout)
                self.assertNotIn("internal", result.stdout)


if __name__ == "__main__":
    unittest.main()
