"""Read-only local Git footer for Codex CLI. The transport is MCP over stdio."""
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import unquote, urlsplit

URI = "ui://local-git-footer/status"
STATE_KEY = "com.openai/codex-statusline-state"
TOOL = {
    "name": "footer", "title": "Repository and local changes",
    "description": "Display the repository and tracked changes in the Codex footer.",
    "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    "annotations": {"readOnlyHint": True, "openWorldHint": False},
    "_meta": {"openai/ui": {"entrypoints": [{"type": "statusline", "resourceUri": URI}]}},
}
ROOT = Path(os.environ.get("FOOTER_ROOT") or Path.cwd()).resolve()
GIT_ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
GIT_ENV.update(LC_ALL="C", GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0",
               GIT_NO_LAZY_FETCH="1", GIT_CEILING_DIRECTORIES=str(ROOT.parent))
DEFAULT_ITEMS = ("project-name", "git-branch", "model-with-reasoning",
                 "five-hour-limit", "branch-changes", "context-remaining", "weekly-limit")


def label(value):
    # Repo paths and refs are data. Never let them send terminal control sequences.
    return "".join(c for c in str(value) if c.isprintable()).strip()[:128]


def repository_name(remote):
    """Keep only the final path element, including for git@host:owner/repo.git."""
    if not remote:
        return ""
    try:
        path = urlsplit(remote).path if "://" in remote else remote.split("?", 1)[0].split("#", 1)[0]
    except ValueError:
        return ""
    name = unquote(path.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1])
    name = re.sub(r"\.git$", "", name, flags=re.IGNORECASE)
    return "" if name in (".", "..") or "@" in name else label(name)


def git_info(folder):
    """One short budget for all probes. Unknown is different from a clean diff."""
    project, branch = label(folder.name), ""
    # APFS can present the same directory under both Code and code. Verify
    # filesystem identity rather than accepting arbitrary case-folded prefixes.
    if not folder.is_absolute():
        return project, branch, None
    try:
        resolved = folder.resolve()
        prefix = Path(*resolved.parts[:len(ROOT.parts)])
        if str(prefix).casefold() != str(ROOT).casefold() or not prefix.samefile(ROOT):
            return project, branch, None
    except (RuntimeError, OSError, ValueError):
        return project, branch, None
    deadline = time.monotonic() + 2.0

    def git(*args):
        result = subprocess.run(
            ["git", "--no-pager", "-c", "core.fsmonitor=false", *args],
            cwd=folder, env=GIT_ENV, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=max(0.01, deadline - time.monotonic()))
        return result.stdout.decode("utf-8", "replace").rstrip("\n") if result.returncode == 0 else None

    try:
        root = git("rev-parse", "--show-toplevel")
        if not root:
            return project, branch, None
        project = label(Path(root).name)
        branch = label(git("symbolic-ref", "--quiet", "--short", "HEAD")
                       or git("rev-parse", "--short", "HEAD") or "")
        url = git("remote", "get-url", "origin")
        if not url:
            remotes = (git("remote") or "").splitlines()
            if remotes:
                url = git("remote", "get-url", "--", remotes[0])
        project = repository_name(url) or project

        # Intentionally count each layer separately, even changes on the same line.
        added = removed = 0
        for extra in ((), ("--cached",)):
            stat = git("diff", "--shortstat", "--no-ext-diff", "--no-textconv", *extra, "--")
            if stat is None:
                return project, branch, "Diff unavailable"
            for count, kind in re.findall(r"(\d+) (insertion|deletion)", stat):
                if kind == "insertion":
                    added += int(count)
                else:
                    removed += int(count)
        return project, branch, (added, removed)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return project, branch, "Diff unavailable" if branch else None


# Codex can refresh several times a second. Reuse only the same displayed folder.
_cached = None


def current_git(cwd):
    global _cached
    if _cached and cwd == _cached[0] and time.monotonic() < _cached[1]:
        return _cached[2]
    start = time.monotonic()
    info = git_info(Path(cwd))
    elapsed = time.monotonic() - start
    _cached = (cwd, time.monotonic() + min(6, max(1, 15 * elapsed)), info)
    return info


def text(value, color=None):
    node = {"type": "text", "children": [value]}
    if color:
        node["props"] = {"color": color}
    return node


AGENT_STATE = Path(os.environ.get("CROSSFLOW_STATE_DIR") or Path.home() / ".claude" / "crossflow-state")
SPINNER = "⠋⠙⠹⠸⠼⠴⠦⠧"


def alive(pid):
    try:
        os.kill(pid, 0)  # only asks whether it exists
    except PermissionError:
        return True
    except (OSError, TypeError, OverflowError):
        return False
    return True


def crossflow(thread_id):
    """Agents that this chat started through crossflow: '⠹ Claude 2/5 ✗1 1:20', or None."""
    if not isinstance(thread_id, str) or not thread_id.strip():
        return None
    now = time.time()
    total = done = failed = 0
    started, live, names = now, False, set()
    try:
        files = sorted(AGENT_STATE.glob("*.json"))[:200]
    except OSError:
        return None
    for file in files:
        try:
            if file.is_symlink() or not file.is_file() or file.stat().st_size > 65536:
                continue
            run = json.loads(file.read_text())
            # Several chats can share a workspace. Only the launching thread owns the badge.
            if not isinstance(run, dict) or run.get("thread") != thread_id or run.get("session"):
                continue
            if not all(type(run.get(k)) is int and run[k] >= 0 for k in ("total","done","failed","startedAt")):
                continue
            if (not isinstance(run.get("providers"), list)
                    or any(p not in ("claude", "agy", "codex") for p in run["providers"])
                    or run["done"] + run["failed"] > run["total"]
                    or run["startedAt"] > now * 1000 + 1000):
                continue
            if run.get("endedAt") is not None and type(run["endedAt"]) is not int:
                continue
            ended = run["endedAt"]
            if not ended and (type(run.get("pid")) is not int or run["pid"] < 2):
                continue
            if (now - ended / 1000 > 45 if ended else not alive(run["pid"])):
                continue
            total += run["total"]
            done += run["done"]
            failed += run["failed"]
            live = live or not ended
            started = min(started, run["startedAt"] / 1000)
            names.update(label(p).title() for p in run["providers"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
            continue
    if not total:
        return None
    clock = int(now - started)
    icon = SPINNER[int(now) % len(SPINNER)] if live else "✗" if failed else "✓"
    parts = [icon, " + ".join(sorted(names)) or "Agents", f"{done}/{total}"]
    if failed:
        parts.append(f"✗{failed}")
    if live:
        parts.append(f"{clock // 60}:{clock % 60:02d}")
    return text(" ".join(parts), "yellow" if live else "red" if failed else "green")


def remaining(used):
    if isinstance(used, (int, float)) and math.isfinite(used):
        return max(0, min(100, math.floor(100 - used + .5)))
    return None


def render(state):
    thread = state.get("thread") or {}
    cwd = (thread.get("workspace") or {}).get("cwd")
    project, branch, changes = current_git(cwd) if cwd else ("", "", None)
    model = thread.get("model") or {}
    name = label(model.get("display_name") or model.get("id") or "Codex")
    effort = label(model.get("reasoning_level") or "")
    tier = label(model.get("service_tier_display_name") or "")
    combined = " ".join(s for s in (name, effort, tier) if s)
    fields = {
        "model": text(name, "status-model"),
        "model-with-reasoning": text(combined, "status-model"),
    }
    if project:
        fields["project-name"] = text(project, "status-path")
    if branch:
        fields["git-branch"] = text(branch, "status-branch")
    if changes == (0, 0):
        fields["branch-changes"] = text("No changes", "status-metadata")
    elif isinstance(changes, tuple):
        added, removed = changes
        fields["branch-changes"] = {"type": "text", "children": [
            text(f"+{added}", "green"), " ", text(f"-{removed}", "red")]}
    elif changes:
        fields["branch-changes"] = text(changes, "yellow")

    context = (thread.get("usage") or {}).get("context") or {}
    left = remaining(context.get("used_percentage"))
    if left is None and context.get("context_window_size") and context.get("used_tokens") is not None:
        left = remaining(100 * context["used_tokens"] / context["context_window_size"])
    if left is not None:
        fields["context-remaining"] = text(f"Context {left}% left", "status-usage")
    for limit in (state.get("account") or {}).get("rate_limits", []):
        if limit.get("limit_id") != "codex":
            continue
        for key in ("primary_limit", "secondary_limit"):
            window = limit.get(key) or {}
            value = remaining(window.get("used_percent"))
            if value is None:
                continue
            minutes = window.get("window_minutes")
            if minutes == 10080 or (minutes is None and key == "secondary_limit"):
                fields["weekly-limit"] = text(f"weekly {value}% left", "status-limit")
            elif minutes == 300 or (minutes is None and key == "primary_limit"):
                fields["five-hour-limit"] = text(f"5h {value}% left", "status-limit")

    items = (state.get("config") or {}).get("statusline_items") or DEFAULT_ITEMS
    children = []
    for key in items:
        if key in fields:
            if children:
                children.append(text("·", "status-metadata"))
            children.append(fields[key])
    agents = crossflow(thread.get("id") or thread.get("thread_id"))
    if agents:
        children[:0] = [agents, text("·", "status-metadata")] if children else [agents]
    return {"type": "row", "props": {"gap": 1, "wrap": "wrap", "rowGap": 0},
            "children": children} if children else None


def respond(method, params):
    if method == "initialize":
        return {"protocolVersion": "2025-06-18", "serverInfo": {"name": "local-git-footer",
                "version": "1.0.0"}, "capabilities": {"tools": {}, "resources": {}}}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [TOOL]}
    if method == "tools/call" and params.get("name") == TOOL["name"]:
        return {"content": [{"type": "text", "text": "Codex reads this footer as a UI resource."}]}
    if method == "resources/list":
        return {"resources": [{"name": "footer", "uri": URI, "mimeType": "application/json"}]}
    if method == "resources/templates/list":
        return {"resourceTemplates": []}
    if method == "resources/read" and params.get("uri") == URI:
        state = params.get("_meta", {}).get(STATE_KEY, {})
        return {"contents": [{"uri": URI, "mimeType": "application/json",
                              "text": json.dumps(render(state))}]}
    if method in ("tools/call", "resources/read"):
        raise ValueError("Unknown name")
    raise KeyError(method)


def serve():
    for line in sys.stdin.buffer:
        reply = {"jsonrpc": "2.0", "id": None}
        try:
            req = json.loads(line)
            if not isinstance(req, dict) or not isinstance(req.get("method"), str):
                reply["error"] = {"code": -32600, "message": "Invalid request"}
            elif "id" not in req:
                continue
            else:
                reply["id"] = req["id"]
                reply["result"] = respond(req["method"], req.get("params") or {})
        except json.JSONDecodeError:
            reply["error"] = {"code": -32700, "message": "Parse error"}
        except KeyError:
            reply["error"] = {"code": -32601, "message": "Unknown method"}
        except (ValueError, AttributeError, TypeError, RuntimeError, OverflowError, OSError):
            reply["error"] = {"code": -32602, "message": "Invalid parameters"}
        print(json.dumps(reply), flush=True)


if __name__ == "__main__":
    serve()
