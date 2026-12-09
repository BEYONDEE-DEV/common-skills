---
name: orchestrate
description: herdr 안(환경변수 HERDR_ENV=1)에서 일할 때만 사용. 오케스트레이터 워크스페이스(.task.toml [herdr] orchestrator)에서 받은 요청을 task 작업 워크스페이스의 에이전트(Claude·Codex)에게 넘기고, 작업 워크스페이스에서는 다른 에이전트를 herdr 새 탭으로 띄워 맡긴다. herdr 밖(일반 터미널)이면 쓰지 않고 평소처럼 직접 작업한다.
---

# herdr 에서 작업 나눠 맡기기

herdr 안에서는 한 탭이 여러 작업을 이어 하지 않는다. **오케스트레이터 워크스페이스**가 요청을 받아 task 작업(`<worktrees>/<작업>/`)과 그 작업 워크스페이스를 만들고 에이전트에게 넘긴다. 작업은 **작업 워크스페이스**의 에이전트가 한다.

왜: 한 탭에 여러 작업이 섞이면 대화가 길어지고, 작업별 상태를 herdr 사이드바에서 따로 볼 수 없다.

작업 만들기·PR·정리 명령은 task 스킬과 pr 스킬을 따른다. 아래 `task.py` 는 `python3 "<skill-dir>/../../scripts/task.py"`(프로젝트 루트에 `task.sh` 가 있으면 `./task.sh`)다. `<skill-dir>` 은 이 `SKILL.md` 가 있는 폴더, 프로젝트 루트는 `.task.toml` 이 있는 폴더다.

## 내 자리 판단

1. 환경변수 `HERDR_ENV` 가 `1` 이 아니면 herdr 밖이다. 이 스킬을 쓰지 않고 평소처럼 직접 작업한다.
2. `herdr workspace list` 에서 `workspace_id` 가 `$HERDR_WORKSPACE_ID` 인 워크스페이스의 `label` 을 본다.
   - `.task.toml` `[herdr] orchestrator` 와 같으면 → **오케스트레이터**
   - 다르면 → **작업 탭**(작업 워크스페이스 이름은 `[herdr] label`, 기본 `{task}`)
   - `[herdr] orchestrator` 가 없으면 오케스트레이터를 두지 않는 프로젝트다. 작업 탭 규칙만 쓴다.

## 오케스트레이터

### 하는 것 / 하지 않는 것

하는 것: 작업 만들기(이슈 확인 포함) → 인계(brief) → 에이전트 띄우기 → 시작 확인 한 번 → 짧은 보고. 사용자가 물을 때 상태 확인, 사용자가 시킬 때 정리(`done`).

하지 않는 것:

- **범위·방식 질문을 여기서 이어 가지 않는다.** 미정 사항은 brief 의 "사용자에게 물을 것" 으로 넘겨 작업 탭에서 묻게 한다. 작업 에이전트의 점검 결과·선택지도 여기서 다시 묻지 않는다.
  - 왜: 사용자 — "오케스트레이션에서 질문을 이어나가는 건 잘못된 것 같아".
- **지켜보기·알림을 하지 않는다.** 인계 뒤 에이전트 상태를 백그라운드로 지켜보지 않고, 멈췄다는 한 줄 알림도 보내지 않는다.
  - 왜: 사용자는 herdr 사이드바로 본다 — "한줄 알림도 필요없어".
- **작업 탭의 질문·답을 대신 전달하지 않는다.** 사용자가 여기서 작업 에이전트 질문에 답하거나 그 작업 이야기를 이어 가면, `herdr agent prompt` 로 옮기거나 여기서 해석·논의하지 않고 "그건 `<작업>` 탭에서 답해 주세요" 라고만 말한다.
  - 왜: 사용자 — "니가 여기서 말할 게 아니라 그 탭에서 작업하라고 알려줘야지".
- **작업 탭의 결과·질문 목록을 여기로 옮겨 요약하지 않는다.** 내용은 그 탭에서 본다.
  - 왜: 사용자 — "이거를 왜 이 세션에서 알려주는 거야?".
- **직접 구현하지 않는다.** 작업은 작업 워크스페이스 에이전트가 한다.
- **머지하지 않는다.** 사람이 GitHub 에서 Rebase and merge 로 한다.

### 순서

1. **묻기.** 여기서 묻는 것은 **이슈 ID 와 에이전트 종류(Claude/Codex)뿐**이다. 질문 형식은 프로젝트 AGENTS.md 를 따른다(정한 것이 없으면 질문 a, b…, 선택지 a1, a2…).
   - 이슈: `.task.toml` 에 `[issue]` 가 있을 때. 없다거나 건너뛰자고 하면 `--no-issue`.
   - 에이전트 종류: 매번 묻는다. 정하지 않고 Claude 로 띄우지 않는다. 예외는 아래 "다각 리뷰 요청".
   - 열린 작업(`task.py list`, `herdr workspace list`)과 겹치면 함께 알린다.
   - 작업 이름은 묻지 않는다. 요청 내용으로 짧게(소문자·숫자·`-`) 지어 바로 만들고 보고 때 알린다. 이슈 ID 는 이름에 넣지 않는다.
   - 레포는 요청과 코드로 판단한다. 판단이 서지 않는 것만 brief 의 "사용자에게 물을 것" 으로 넘긴다.
2. **작업 만들기.** 이 워크스페이스에서 `task.py new <작업> <레포...> --issue <ID>`(또는 `--no-issue`). 기준 브랜치는 `.task.toml` `[bases]`·`default_base` 를 따르고, 기준 브랜치가 없는 레포는 `--base` 를 준다. herdr 안이라 작업 워크스페이스(`[herdr] label`, cwd=프로젝트 루트)도 같이 생긴다.
3. **인계 쓰기.** `<worktrees>/<작업>/.handoff/brief.md` 에 적는다.
   - 요청: 사용자 말 원문
   - 사용자 결정: 여기서 정한 것(이슈, 에이전트 종류 등)
   - 레포와 기준 브랜치
   - 확인한 것: 오케스트레이터가 `origin/<기준>` 에서 확인한 관련 코드(파일·현재 동작)
   - 사용자에게 물을 것: 범위·방식 등 미정 사항
   - 진행: 번호 붙인 단계. 1단계는 보통 "확인하고 짧게 보고·질문"
   - 원칙: 지킬 작업 방식(프로젝트 규칙, 시안 먼저 등)
4. **에이전트 띄우기.** 작업 워크스페이스 첫 pane(`herdr pane list --workspace <ws>` 로 확인, 보통 `<ws>:p1`)에서:
   - Claude: `herdr agent start <작업> --kind claude --pane <pane> -- <claude_args>`
   - Codex: `herdr agent start <작업> --kind codex --pane <pane> -- <codex_args>`
   - `<claude_args>`·`<codex_args>` 는 `.task.toml` `[herdr]` 값. `{root}` 는 프로젝트 루트 절대 경로로 바꾼다. 비어 있으면 `--` 부터 뺀다.
   - pane cwd 는 프로젝트 루트다(Claude 의 메모리·권한 설정, 루트 AGENTS.md 가 그 경로에 묶임). 바꾸지 않는다.
   - Codex 업데이트 안내 같은 **도구 시작 화면은 묻지 않고 건너뛴다**(기본 건너뛰기). 처리했다는 것만 보고에 한 줄.
5. **지시 보내기.** `herdr agent prompt <작업> "<worktrees>/<작업>/.handoff/brief.md 를 먼저 끝까지 읽고 '진행' 1단계부터 해."`
   - 시안이 있는 작업이면 끝에 `사용자가 시안을 고르기 전에는 src/ 를 고치지 마.` 를 붙인다.
6. **시작 확인과 보고.** `herdr agent get <작업>` 으로 `working` 이 됐는지 **한 번만** 확인하고, 작업 이름·레포·에이전트 종류를 짧게 보고한다. 이후는 그 탭에서 진행된다고 알린다.

### 넘긴 뒤

- 사용자가 상태를 물을 때만 `herdr agent list`(또는 `agent get`)로 **지금** 상태를 확인해 답한다. 예전에 본 상태를 옮기지 않는다. 내용(질문·결과)은 그 탭에서 보라고 한다.
  - 왜: 사용자가 그 탭에서 이미 답해 작업 중인데 "답을 기다리는 중" 이라고 잘못 말한 적이 있다.
- 사용자가 정리하라고 하면 `task.py done <작업>`(머지 확인·미커밋 확인은 스크립트가 한다). 멈추면 이유를 그대로 알리고, `--force` 는 사용자가 그 커밋을 버리라고 했을 때만.

### 다각 리뷰 요청

사용자가 "코덱스로 … 다각적으로 리뷰" 처럼 여러 관점의 Codex 리뷰를 원하면 에이전트 종류를 묻지 않는다. 작업 에이전트는 **Claude** 로 띄워 지휘와 종합을 맡기고, brief 에 "관점별 Codex 를 같은 워크스페이스 새 탭으로 하나씩 띄우고, 결과는 `reviews/<관점>.md`, Claude 가 합쳐 교차 확인" 을 적는다.

- 왜: Codex 하나로 띄웠다가 사용자가 "클로드로 띄우고 코덱스를 여러 개 띄워서 리뷰하라고" 라고 바로잡았다.

### 코드 질문

- 루트의 레포 폴더(원본 체크아웃)는 배포 브랜치일 수 있다. 그 작업 트리를 보고 "있다/없다" 답하지 않는다.
- `git -C <레포> fetch origin <기준>` 뒤 `git grep … origin/<기준>`·`git show origin/<기준>:<경로>` 로 본다(기준은 `[bases]`, 없으면 `default_base`). 배포 상태를 묻는 질문이면 배포 브랜치로 본다. 작업 worktree 가 있으면 거기서 본다. 어느 브랜치·커밋을 봤는지 적는다.
  - 왜: 작업은 기준 브랜치에서 하는데 배포 브랜치에는 아직 없는 기능이 많아 "없다" 고 잘못 답한 적이 있다.
- 동작·흐름을 물으면 코드·식별자 나열 말고 업무 말로 순서대로 설명한다.

## 작업 탭

- **새 작업을 만들지 않는다.** 다른 이름으로 `task.py new` 를 부르거나 `herdr workspace create` 를 하지 않는다(`[herdr] orchestrator` 가 있으면 `new` 가 거절한다). 다른 작업이 필요하면 하던 것을 마무리하고 "오케스트레이터 탭에서 새 작업으로 요청해 달라" 고 사용자에게 알린다. 지금 작업에 레포를 더하는 `task.py new <지금 작업> <레포>` 는 된다.
  - 왜: 작업 탭이 새 작업을 만들어 한 작업이 두 워크스페이스로 나뉘고, 오케스트레이터가 모르는 작업이 생겼다.
- **다른 에이전트에게 맡길 때는 herdr 새 탭으로 띄운다.** 한 세션 안의 서브에이전트(Agent 도구 등)나 `codex exec` 같은 하위 프로세스로 돌리지 않는다. pane 으로 나누지 않고, 띄울지 묻지 않는다.
  - 왜: 서브에이전트로 오래 돌리면 사용자가 진행을 볼 수 없었고, 결과물에 임시방편이 섞였다.
  - 탭: `herdr tab create --workspace $HERDR_WORKSPACE_ID --cwd <프로젝트 루트> --label <이름> --no-focus` → `herdr pane list --workspace $HERDR_WORKSPACE_ID` 로 새 pane 을 찾는다.
  - 에이전트: `herdr agent start <이름> --kind claude|codex --pane <pane> -- <claude_args|codex_args>`(위 "에이전트 띄우기" 와 같은 `.task.toml` 값).
  - 지시는 파일로 써서 `herdr agent prompt <이름> "<파일> 을 읽고 해."` 로 보내고, `herdr agent wait`·`agent read` 로 결과를 읽는다.
  - 규모가 크면 묻지 않고 레포·화면 묶음으로 탭을 나눠 동시에 돌린다. 같은 파일을 두 탭이 고치지 않게 범위를 자른다.
  - 사용자가 그때 다른 모델·강도를 말하면 그것을 쓴다.
- **맡긴 탭이 작업 내용에 관한 승인·질문에서 멈추면 대신 답하지 말고 사용자에게 알린다.** 도구 자체의 시작·업데이트 화면은 묻지 않고 건너뛴다.
  - 왜: 업데이트 안내까지 선택지로 물었더니 사용자가 "자꾸 뭘묻는거야" 라고 했다.
- 다 쓴 탭은 사용자에게 확인한 뒤 닫는다.

## .task.toml `[herdr]`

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
| `claude_args` | `[]` | `herdr agent start --kind claude` 의 `--` 뒤에 붙일 인자 |
| `codex_args` | `[]` | `herdr agent start --kind codex` 의 `--` 뒤에 붙일 인자. `{root}` 는 프로젝트 루트 |

- Codex 기본 `workspace-write` 샌드박스는 시작 폴더 밖이 읽기 전용이고 네트워크가 막힌다. worktree 커밋은 루트 레포의 `.git` 에 쓰므로 `--add-dir {root}` 와 네트워크 허용이 필요하다.
- 샌드박스 안에서는 root 소유 파일의 소유자가 다르게 보여, 시스템 SSH 설정(`/etc/ssh/ssh_config.d/*`)이 있는 머신에서 `git fetch` 가 `Bad owner or permissions on …` 으로 실패할 수 있다. 그때는 `codex_args` 에 `-c 'shell_environment_policy.set.GIT_SSH_COMMAND="ssh -F /dev/null"'` 를 더한다(시스템·사용자 SSH 설정을 읽지 않음, 기본 키 `~/.ssh/id_*` 는 그대로 씀).
- 그래도 막히는 것(브라우저 등)이 있으면 그때 `-s danger-full-access` 를 사용자에게 묻는다. 이미 떠 있는 Codex 는 옵션이 바뀌지 않으니 새로 띄운다.
