# BEYONDEE Skills

BEYONDEE Skills is a shared agent-skill plugin that works in both **Codex** and **Claude Code** from one repository.

| Item | Value |
|---|---|
| Plugin name | `common-skills` |
| Repository | `BEYONDEE-DEV/common-skills` |
| Marketplace name | `beyondee` |
| Codex manifest | `.codex-plugin/plugin.json`, `.agents/plugins/marketplace.json` |
| Claude Code manifest | `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json` |
| Skills | `skills/<skill-name>/SKILL.md` (shared by both hosts) |

## Included Skills

| Skill | Codex | Claude Code | 하는 일 |
|---|---|---|---|
| Task | `$common-skills:task` | `/common-skills:task` | 작업마다 여러 레포 worktree 폴더 만들기·상태·머지 후 정리 |
| PR | `$common-skills:pr` | `/common-skills:pr` | 사람이 읽을 PR 본문을 diff 와 대조해 검사하고 PR 생성·갱신 |
| Orchestrate | `$common-skills:orchestrate` | `/common-skills:orchestrate` | herdr·Ovis 안에서만: 오케스트레이터 워크스페이스가 요청을 작업 워크스페이스 에이전트에게 넘기고, 작업 탭은 다른 에이전트를 새 탭으로 띄움 |

Task and PR run `scripts/task.py`, which reads the project rules from `.task.toml` at the project root. Orchestrate applies only inside herdr (`HERDR_ENV=1`) or Ovis (`HC_TERMINAL_ID` set) and reads `[herdr]` from the same file. See [USAGE.ko.md](./USAGE.ko.md).

Requirements: Python 3.11+, `git`, and an authenticated `gh` CLI.

With YouTrack configured, the agent offers to set up personal field preferences the first time you choose automatic issue creation. You can also ask to review the project's current fields and change those preferences at any time. See [YouTrack personal field settings](./USAGE.ko.md#youtrack-개인-필드-설정).

## Install in Codex

From a local clone:

```bash
git clone git@github.com:BEYONDEE-DEV/common-skills.git
cd common-skills
codex plugin marketplace add "$(pwd)"
codex plugin add common-skills@beyondee
```

Directly from Git:

```bash
codex plugin marketplace add git@github.com:BEYONDEE-DEV/common-skills.git --ref main
codex plugin add common-skills@beyondee
```

Verify with `codex plugin list`; you should see `common-skills@beyondee  installed, enabled`. Start a new Codex thread after installing or updating.

## Install in Claude Code

From a local clone:

```bash
claude plugin marketplace add "$(pwd)"
claude plugin install common-skills@beyondee
```

Directly from GitHub:

```bash
claude plugin marketplace add BEYONDEE-DEV/common-skills
claude plugin install common-skills@beyondee
```

Inside an interactive Claude Code session the same steps are `/plugin marketplace add <source>` and `/plugin install common-skills@beyondee`. Restart Claude Code after installing or updating.

## Update

| Host | Local clone | Git marketplace |
|---|---|---|
| Codex | `git pull`, then `codex plugin add common-skills@beyondee` | `codex plugin marketplace upgrade`, then `codex plugin add common-skills@beyondee` |
| Claude Code | `git pull`, then `claude plugin marketplace update beyondee` | `claude plugin marketplace update beyondee` |

## Adding a Skill

1. Create `skills/<skill-name>/SKILL.md` with `name` and `description` frontmatter. Both hosts read this file.
2. Optionally add `skills/<skill-name>/agents/openai.yaml` for Codex display metadata and implicit-invocation policy. Claude Code ignores it; use `disable-model-invocation: true` in the `SKILL.md` frontmatter for explicit-only skills.
3. Resolve bundled files from the skill directory (`<skill-dir>`), never from the session cwd.
4. Avoid host-only tools in the skill body, or describe the equivalent for each host.
5. Bump `version` in both `.codex-plugin/plugin.json` and `.claude-plugin/plugin.json` (kept identical by `tests/test_plugin_marketplace.py`).

## Development

```bash
python3 -m unittest tests/test_*.py
```

## Notes

- Private repository installs require GitHub SSH or HTTPS authentication on the user's machine.
- Git marketplace installs only use content that has been pushed to GitHub.
