---
name: orchestrate
description: herdr 안(환경변수 HERDR_ENV=1)이나 Ovis 안(환경변수 HC_TERMINAL_ID 있음)에서 일할 때만 사용. 오케스트레이터 워크스페이스(.task.toml [herdr] orchestrator)에서 받은 요청을 task 작업 워크스페이스의 에이전트(Claude·Codex)에게 넘기고, 작업 워크스페이스에서는 다른 에이전트를 새 탭으로 띄워 맡긴다. 둘 다 아닌 일반 터미널이면 쓰지 않고 평소처럼 직접 작업한다.
---

# herdr·Ovis 에서 작업 나눠 맡기기

**오케스트레이터 워크스페이스**가 요청을 받아 task 작업(`<worktrees>/<작업>/`)과 작업 워크스페이스를 만들어 넘기고, 작업은 **작업 워크스페이스**의 에이전트가 한다. 한 탭에서 여러 작업을 이어 하지 않는다(대화가 길어지고 작업별 상태가 사이드바에 따로 보이지 않는다).

작업 만들기·PR·정리 명령은 task 스킬과 pr 스킬을 따른다. `task.py` 는 `python3 "<skill-dir>/../../scripts/task.py"`(프로젝트 루트에 `task.sh` 가 있으면 `./task.sh`)다. `<skill-dir>` 은 이 `SKILL.md` 가 있는 폴더, 프로젝트 루트는 `.task.toml` 이 있는 폴더다.

## 내 자리 판단

1. 환경을 위에서부터 가린다. 두 환경은 화면을 공유하지 않으므로 **내 환경의 명령만 쓴다**(Ovis 에서 `herdr` 명령으로 만든 것은 사용자에게 보이지 않는다).
   - `HC_TERMINAL_ID` 가 있으면 **Ovis**. 내 워크스페이스는 `ovis sdk call terminals.list` 에서 `terminal_id` 가 그 값이고 폴더가 이 프로젝트인 줄의 `workspace_id` 다. 이름은 `ovis sdk call workspaces.list` 의 `label`.
   - `HERDR_ENV` 가 `1` 이면 **herdr**. 내 워크스페이스는 `$HERDR_WORKSPACE_ID`, 이름은 `herdr workspace list` 의 `label`.
   - 둘 다 아니면 이 스킬을 쓰지 않고 평소처럼 직접 작업한다.
2. 내 워크스페이스의 `label` 을 보고, **일을 시작하기 전에 내 역할 파일을 끝까지 읽는다.**
   - `.task.toml` `[herdr] orchestrator` 와 같으면 **오케스트레이터** → [references/orchestrator.md](references/orchestrator.md). 직접 구현하거나 작업할 코드를 조사하지 않는다(코드 질문에 답하는 것은 된다).
   - 다르거나 `[herdr] orchestrator` 가 없으면 **작업 탭** → [references/task-tab.md](references/task-tab.md). `[herdr] orchestrator` 가 있으면 새 작업을 만들지 않는다.

작업 생성을 맡은 서브에이전트는 [references/create-task.md](references/create-task.md)만 읽는다. `[herdr]` 설정을 바꾸거나 Codex 샌드박스에 막히면 [references/settings.md](references/settings.md)를 읽는다.

## 모든 역할

- **머지하지 않는다.** 사람이 GitHub 에서 Rebase and merge 로 한다.
- 에이전트를 띄웠을 때 나오는 업데이트 안내 같은 **도구 시작 화면은 묻지 않고 건너뛴다.**
- **정리는 사용자가 시킬 때만** `task.py done <작업>` 으로 한다. 멈췄거나, 원격 브랜치를 남겼거나, YouTrack 상태 변경에 실패했으면 표시된 이유를 그대로 알린다(워크스페이스는 열려 있다). `--force` 는 사용자가 그 커밋을 버리거나 PR 을 열어 둔 채 로컬만 지우라고 했을 때만.

## 코드 질문

- 루트의 레포 폴더는 배포 브랜치일 수 있다. 그 작업 트리를 보고 "있다/없다" 답하지 않는다(기준 브랜치에만 있는 기능이 많다).
- 작업 worktree 가 있으면 거기서 본다. 없으면 `git -C <레포> fetch origin <기준>` 뒤 `git grep … origin/<기준>`·`git show origin/<기준>:<경로>` 로 본다(기준은 `[bases]`, 없으면 `default_base`). 배포 상태를 묻는 질문이면 배포 브랜치로 본다. 어느 브랜치·커밋을 봤는지 적는다.
- 동작·흐름을 물으면 코드·식별자 나열 말고 업무 말로 순서대로 설명한다.
