"""Exercise the footer through newline-delimited MCP requests against disposable repos."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

HERE = Path(__file__).resolve().parent
ITEMS = ["project-name", "git-branch", "model-with-reasoning", "five-hour-limit",
         "branch-changes", "context-remaining", "weekly-limit"]


def leaves(node, color=None):
    if isinstance(node, str):
        yield node.strip(), color
    elif isinstance(node, list):
        for child in node:
            yield from leaves(child, color)
    else:
        yield from leaves(node["children"], node.get("props", {}).get("color", color))


class FooterTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(dir=HERE)
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.repo = self.root / "LocalProject"
        self.cwd = self.repo / "Subfolder"
        self.cwd.mkdir(parents=True)
        self.env = dict(PATH=os.environ["PATH"], HOME=scratch.name,
                        GIT_CONFIG_NOSYSTEM="1", GIT_CEILING_DIRECTORIES=scratch.name)
        tool = self.exchange("tools/list", {})["tools"][0]
        self.uri = tool["_meta"]["openai/ui"]["entrypoints"][0]["resourceUri"]

    def exchange(self, method, params):
        init = {"protocolVersion": "2025-06-18", "capabilities": {},
                "clientInfo": {"name": "footer-test", "version": "1"}}
        requests = [{"id": 1, "method": "initialize", "params": init},
                    {"method": "notifications/initialized"},
                    {"id": 2, "method": method, "params": params}]
        data = "".join(json.dumps(dict(req, jsonrpc="2.0")) + "\n" for req in requests)
        output = subprocess.check_output(
            [sys.executable, "-I", "-B", HERE / "footer.py"], cwd=self.root,
            env=self.env, input=data, text=True, timeout=10)
        hello, reply = map(json.loads, output.splitlines())
        self.assertIn("resources", hello["result"]["capabilities"])
        self.assertEqual(reply["id"], 2)
        return reply["result"]

    def render(self, **thread):
        state = {
            "thread": {**thread, "workspace": {"cwd": str(self.cwd)},
                       "model": {"display_name": "SampleModel", "reasoning_level": "high"},
                       "usage": {"context": {"used_percentage": 52}}},
            "account": {"rate_limits": [{"limit_id": "codex", "secondary_limit": {
                "window_minutes": 10080, "used_percent": 14}}]},
            "config": {"statusline_items": ITEMS},
        }
        params = {"uri": self.uri, "_meta": {"com.openai/codex-statusline-state": state}}
        result = self.exchange("resources/read", params)
        self.assertNotIn("example-secret", json.dumps(result))
        row = json.loads(result["contents"][0]["text"])
        self.assertEqual(row["type"], "row")
        self.parts = list(leaves(row))
        return " ".join(text for text, _ in self.parts if text)

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.repo, env=self.env, check=True, timeout=5)

    def test_plain_folder(self):
        text = self.render()
        for label in ("Subfolder", "SampleModel high", "Context 48% left", "weekly 86% left"):
            self.assertIn(label, text)
        self.assertNotIn("No changes", text)
        self.assertNotIn("Main [default]", text)

    def test_fallback_remote_and_detached_head(self):
        self.git("init", "-q", "--template=", "-b", "local")
        self.git("remote", "add", "upstream", "git@example.invalid:team/OnlyRemote.git")
        self.assertIn("OnlyRemote", self.render())
        self.git("remote", "add", "origin", "git@example.invalid:team/Preferred.git")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "commit", "-qm", "empty", "--allow-empty")
        self.git("checkout", "--quiet", "--detach")
        ref = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"],
                                      cwd=self.repo, env=self.env, text=True).strip()
        result = self.render()
        self.assertIn("Preferred", result)
        self.assertNotIn("OnlyRemote", result)
        self.assertIn(ref, result)

    def test_repository(self):
        self.git("init", "-q", "--template=", "-b", "sample-branch")
        tracked = self.repo / "tracked.txt"
        tracked.write_text("before\nold\n")
        self.git("add", "tracked.txt")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "base")
        clean = self.render()
        for label in ("LocalProject", "sample-branch", "No changes"):
            self.assertIn(label, clean)
        self.git("remote", "add", "origin", "https://example-secret@example.invalid/team/CaseRepo.git")
        (self.repo / "staged.txt").write_text("one\ntwo\n")
        self.git("add", "staged.txt")
        tracked.write_text("after\n")
        (self.cwd / "untracked.txt").write_text("ignore\n")
        changed = self.render()
        self.assertIn("CaseRepo", changed)
        self.assertNotIn(".git", changed)
        self.assertIn(("+3", "green"), self.parts)
        self.assertIn(("-2", "red"), self.parts)

    def test_crossflow_agents(self):
        folder = self.root / "agents"
        folder.mkdir()
        self.env["CROSSFLOW_STATE_DIR"] = str(folder)
        now = int(time.time() * 1000)
        run = dict(pid=os.getpid(), target=str(self.repo), session=None, thread="owner", providers=["claude"],
                   startedAt=now - 80_000, endedAt=None, total=5, done=2, failed=1)

        def shown(**changes):
            (folder / "run.json").write_text(json.dumps({**run, **changes}))
            return self.render(id="owner")

        self.assertRegex(shown(), r"^\S Claude 2/5 ✗1 1:2\d ·")
        self.assertIn("Claude + Codex 2/5", shown(providers=["codex", "claude"]))
        self.assertIn("Claude", shown(target=str(self.root / "Elsewhere")))
        self.assertIn("Claude", self.render(thread_id="owner"))
        self.assertIn("✗ Claude 2/5", shown(endedAt=now))
        for hidden in (dict(endedAt=now - 60_000), dict(pid=999_999), dict(pid="x"), dict(session="a claude chat"),
                       dict(providers=["unknown"]), dict(pid=-1), dict(done=99), dict(thread="other"), dict(thread=None), dict(thread=""), dict(total=None)):
            self.assertNotIn("Claude", shown(**hidden), hidden)
        (folder / "other.json").write_text(json.dumps({
            **run, "thread": "other", "providers": ["agy", "codex"], "total": 2, "done": 0, "failed": 0}))
        self.assertIn("Claude 2/5", shown(endedAt=now))
        self.assertNotIn("Agy", self.render(id="owner"))
        self.assertIn("Agy + Codex 0/2", self.render(id="other"))
        for thread in ({}, {"id": ""}, {"id": "idle"}):
            self.assertNotIn("0/2", self.render(**thread))
            self.assertNotIn("2/5", self.render(**thread))
        (folder / "run.json").write_text("{half a fi")
        self.assertNotIn("Claude", self.render(id="owner"))


if __name__ == "__main__":
    unittest.main()
