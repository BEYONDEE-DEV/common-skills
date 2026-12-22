# .task.toml `[herdr]`

herdr 와 Ovis 가 같은 설정을 쓴다.

```toml
[herdr]
orchestrator = "my-project"
label = "└ {task}"
claude_args = []
codex_args = ["-m", "<모델>", "-c", "model_reasoning_effort=high",
              "-s", "workspace-write", "--add-dir", "{root}",
              "-c", "sandbox_workspace_write.network_access=true"]
```

| 키 | 기본값 | 뜻 |
|---|---|---|
| `orchestrator` | 없음 | 오케스트레이터 워크스페이스 이름. 새 작업은 여기서만 만든다 |
| `label` | `"{task}"` | 작업 워크스페이스 이름 |
| `claude_args` | `[]` | Claude 를 띄울 때 붙일 인자(herdr 는 `herdr agent start` 의 `--` 뒤) |
| `codex_args` | `[]` | Codex 를 띄울 때 붙일 인자(위와 같음). `{root}` 는 프로젝트 루트 |

- Codex 기본 `workspace-write` 샌드박스는 시작 폴더 밖이 읽기 전용이고 네트워크가 막힌다. worktree 커밋은 루트 레포의 `.git` 에 쓰므로 `--add-dir {root}` 와 네트워크 허용이 필요하다.
- 샌드박스 안에서는 root 소유 파일의 소유자가 다르게 보여, 시스템 SSH 설정(`/etc/ssh/ssh_config.d/*`)이 있는 머신에서 `git fetch` 가 `Bad owner or permissions on …` 으로 실패할 수 있다. 그때는 `codex_args` 에 `-c 'shell_environment_policy.set.GIT_SSH_COMMAND="ssh -F /dev/null"'` 를 더한다(시스템·사용자 SSH 설정을 읽지 않음, 기본 키 `~/.ssh/id_*` 는 그대로 씀).
- 그래도 막히는 것(브라우저 등)이 있으면 그때 `-s danger-full-access` 를 사용자에게 묻는다. 이미 떠 있는 Codex 는 옵션이 바뀌지 않으니 새로 띄운다.
