# BEYONDEE Skills 사용법

설치는 [README.md](./README.md)를 참고하세요. 설치나 업데이트 후에는 Codex는 새 스레드에서, Claude Code는 재시작 후 사용하세요.

## 준비

프로젝트 루트(레포들이 나란히 있는 폴더)에 `.task.toml` 을 둡니다. 형식은 [skills/task/SKILL.md](./skills/task/SKILL.md) 를 보세요.
사람이 직접 실행할 때는 `python3 <플러그인>/scripts/task.py <명령>` 입니다(프로젝트에 `task.sh` 래퍼를 둬도 됩니다).

## 흐름

```text
/common-skills:task  api, web 으로 login-device 작업 만들어줘 (이슈 PROJ-123)    # new --issue
/common-skills:task  login-device 상태                                         # status
/common-skills:pr    login-device PR 올려줘                                     # pr --prepare → 본문 → pr
(사람이 GitHub 에서 Rebase and merge)
/common-skills:task  login-device 정리해줘                                      # done
```

- `.task.toml` 에 `[issue]` 가 있으면 작업을 만들 때 이슈를 묻고(건너뛸 수 있음), PR 본문 맨 위 링크·PR 제목·커밋 첫 줄에 이슈 ID 를 붙입니다.
- 첫 PR 은 작업 브랜치 커밋을 하나로 합쳐 올리고, PR 이 생긴 뒤의 수정은 새 커밋으로 그대로 올립니다.
- PR 본문의 파일 표는 git diff 에서 만들고, 빠진 파일이나 `TODO` 가 남으면 어떤 레포도 올리지 않습니다.
- 충돌 때문에 직접 rebase 했을 때만 `--rebased` 로 `--force-with-lease` push 합니다.
- 정리(`done`) 때 이 작업 브랜치로 올린 가장 최근 PR 이 머지됐고 그 뒤 새 커밋이 없으면 GitHub 원격 브랜치도 지웁니다. PR 이 없거나 열려 있거나 머지 없이 닫혔거나 머지 뒤 새 커밋이 있으면 남기고 사유를 보여 주며, 이때는 작업 워크스페이스를 닫지 않습니다. 원격 브랜치를 지우지 못하면 아무것도 정리하지 않고 멈춥니다.
- 작업 중 띄운 개발 서버 등은 `task.py run <작업> -- <명령>` 으로 띄우거나 `task.py track` 으로 적어 둡니다. 정리(`done`) 때 그 목록대로 끄고 지웁니다. 목록에 없는 프로세스가 작업 폴더에서 돌면 정리가 멈춥니다.
- herdr 안에서 쓰면 작업마다 워크스페이스가 생기고 정리 때 닫힙니다(작업 탭 안에서 정리하면 다 끝난 뒤 1초 뒤에 닫힘). `.task.toml` 의 `[herdr] orchestrator` 를 정하면 새 작업은 그 워크스페이스에서만 만들어지고(작업 탭 에이전트가 작업을 늘리지 않게), `[herdr] label = "└ {task}"` 로 작업 워크스페이스가 오케스트레이터 아래처럼 보이게 할 수 있습니다.

## herdr 에서 나눠 맡기기 (orchestrate)

herdr 안(`HERDR_ENV=1`)에서만 씁니다. 일반 터미널에서는 쓰지 않고 평소처럼 직접 작업합니다.

```text
(오케스트레이터 워크스페이스)  web 에 로그인 기기 표시 추가해줘
  → 이슈·에이전트 종류(Claude/Codex)만 묻고
  → 서브에이전트가 레포 없이 task new + .handoff/brief.md(요청 원문·결정) + 에이전트 띄우기 + 시작 확인
  → 오케스트레이터는 바로 다음 요청을 받음. 생성에 실패했을 때만 알림
(작업 워크스페이스)  코드를 조사해 레포를 더하고 brief 를 채운 뒤 질문. 이후 질문·결과는 이 탭에서
(작업 워크스페이스)  리뷰는 Codex 탭으로 → herdr 새 탭에 Codex 를 띄워 맡김
```

- 오케스트레이터는 `.task.toml` 의 `[herdr] orchestrator` 이름의 워크스페이스입니다. 레포 판단·코드 조사, 범위·방식 질문, 작업 탭 내용 전달·요약, 지켜보기·알림, 직접 구현, 머지는 하지 않습니다.
- 에이전트를 띄울 때 붙일 인자(Codex 모델·샌드박스 등)는 `[herdr] claude_args`·`codex_args` 에 둡니다. 형식은 [skills/orchestrate/SKILL.md](./skills/orchestrate/SKILL.md).
- 프로젝트 AGENTS.md 에는 "herdr 안이면 orchestrate 스킬을 먼저 읽고 따른다" 는 연결 문장만 두면 Claude 와 Codex 가 같은 규칙을 씁니다.
