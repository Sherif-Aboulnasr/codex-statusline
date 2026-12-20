# Codex Statusline

![The chat running a review shows two of three agents complete. An idle chat in the same repository has no agent badge.](docs/overview.svg)

See the current branch, staged and unstaged changes, remaining context and account limits below the Codex prompt. When Crossflow is running, its progress appears in the chat that launched it.

## Configure a trusted workspace

Requires Python 3.10+, Git on PATH and a Codex CLI with the experimental status line provider. The provider protocol was exercised with Codex CLI 0.179.0. Other releases may change the settings or payload.

In your Codex configuration merge these entries with existing sections. Replace the absolute paths and keep the workspace as narrow as possible.

```toml
[features]
tui_extensions_statusline = true

[mcp_servers.local-git-footer]
command = "python3"
args = ["-I", "-B", "/absolute/path/to/footer.py"]

[mcp_servers.local-git-footer.env]
FOOTER_ROOT = "/absolute/path/to/trusted/projects"

[tui.status_line_provider]
server = "local-git-footer"
tool = "footer"
```

Reopen the CLI after changing the configuration. To revert, select the default provider in `/statusline` and remove the custom entries. The script never edits your configuration.

## Read the numbers

- Project names come from the last component of a Git remote or the local folder. Detached checkouts show a short commit ID.
- Shortstats add the staged and unstaged layers. Editing the same line twice can count it twice. Untracked files are excluded.
- Git probes are limited to `FOOTER_ROOT`, or the server's initial directory when unset. The footer runs local Git commands and caches their results briefly. Use trusted checkouts only.
- The optional Crossflow segment reads local status records from `~/.claude/crossflow-state` or `CROSSFLOW_STATE_DIR`. Two chats in the same directory see separate counts. A missing thread ID hides the segment. Recent verdicts linger for 45 seconds.

## Test

`python3 -I -B test_footer.py` sends MCP requests over standard input to disposable Git fixtures. No model or network connection is required.
