# 작업 생성 (서브에이전트가 한다)

오케스트레이터에게 받은 작업 이름·이슈 방식·에이전트 종류·brief 로 아래 순서만 한다. 코드 조사, 레포 더하기, 파일 수정(brief 제외), 사용자에게 질문은 하지 않는다.

`task.py` 는 프로젝트 루트(`.task.toml` 이 있는 폴더)에 `task.sh` 가 있으면 `./task.sh`, 없으면 `python3 "<이 파일의 폴더>/../../../scripts/task.py"` 다. 프로젝트 루트에서 실행한다.

환경변수 `HC_TERMINAL_ID` 가 있으면 Ovis, 없고 `HERDR_ENV` 가 `1` 이면 herdr 다. Ovis 에서는 `herdr` 명령을 쓰지 않는다.

1. **작업 만들기.** 오케스트레이터 워크스페이스에서 `task.py new <작업>`을 실행한다. 기존 ID를 연결할 때는 `--issue <ID>`, 건너뛸 때는 `--no-issue` 를 붙인다. 사용자가 자동 생성을 선택했으면 요청 원문을 임시 UTF-8 파일에 그대로 써서 `--create-issue --issue-title <요약 제목> --issue-description-file <임시 파일>`을 붙인다. 이번 필드 답변을 받았으면 별도 UTF-8 JSON 임시 파일에 써서 `--issue-field-values-file <임시 파일>`을 붙인다. 명령 실행 뒤 임시 파일을 지운다. **레포는 주지 않는다.** herdr 에서는 작업 워크스페이스(`[herdr] label`, cwd=프로젝트 루트)도 같이 생기고, Ovis 에서는 3단계에서 생긴다.
2. **brief 저장.** 받은 전문을 `<worktrees>/<작업>/.handoff/brief.md` 에 쓴다. 이슈가 자동 생성됐으면 `.task.json` 에 저장된 이슈 ID를 brief 제목 괄호 안에 적는다.
3. **에이전트 띄우기와 지시.** 지시는 `<worktrees>/<작업>/.handoff/brief.md 를 먼저 끝까지 읽고 '진행' 1단계부터 해.` 이고, 받은 지시에 끝에 붙일 문장이 있으면 붙인다.

### Ovis

`task.py agent <작업> claude|codex --prompt "<지시>"` 하나로 끝난다. 작업 워크스페이스를 만들고, `.task.toml` 의 인자로 에이전트를 띄워 지시를 주고, 일을 시작했는지 확인한다. 실패하면 다시 실행하지 말고 오류를 그대로 보고한다(이미 떴을 수 있다).

### herdr

1. **띄우기.** 작업 워크스페이스 첫 pane(`herdr pane list --workspace <ws>` 로 확인, 보통 `<ws>:p1`)에서:
   - Claude: `herdr agent start <작업> --kind claude --pane <pane> -- <claude_args>`
   - Codex: `herdr agent start <작업> --kind codex --pane <pane> -- <codex_args>`
   - `<claude_args>`·`<codex_args>` 는 `.task.toml` `[herdr]` 값. `{root}` 는 프로젝트 루트 절대 경로로 바꾼다. 비어 있으면 `--` 부터 뺀다.
   - pane cwd 는 프로젝트 루트다(Claude 의 메모리·권한 설정, 루트 AGENTS.md 가 그 경로에 묶임). 바꾸지 않는다.
   - 업데이트 안내 같은 도구 시작 화면은 묻지 않고 건너뛴다.
2. **지시 보내기.** `herdr agent prompt <작업> "<지시>"`
3. **시작 확인.** `herdr agent get <작업>` 으로 `working` 이 됐는지 **한 번만** 확인하고 아래 형식으로 보고한다. `working` 이 아니면 그 상태를 실패로 보고한다.

## 보고 형식

- 성공: `성공 <작업>`
- 실패: 멈춘 단계·명령·오류 원문·이미 만들어진 것. 만든 것을 지우지 않는다.
