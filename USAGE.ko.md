# BEYONDEE Skills 사용법

설치는 [README.md](./README.md)를 참고하세요. 설치나 업데이트 후에는 Codex는 새 스레드에서, Claude Code는 재시작 후 사용하세요.

## 준비

프로젝트 루트(레포들이 나란히 있는 폴더)에 `.task.toml` 을 둡니다. 형식은 [skills/task/SKILL.md](./skills/task/SKILL.md) 를 보세요.
사람이 직접 실행할 때는 `python3 <플러그인>/scripts/task.py <명령>` 입니다(프로젝트에 `task.sh` 래퍼를 둬도 됩니다).

## 흐름

```text
/common-skills:task  api, web 으로 login-device 작업 만들어줘
  → 이슈 방식 선택 (a1. 기존 번호 연결 / a2. 이슈 없이 진행 / a3. 새 이슈 자동 생성)
/common-skills:task  login-device 상태                                         # status
/common-skills:pr    login-device PR 올려줘                                     # pr --prepare → 본문 → pr
(사람이 GitHub 에서 Rebase and merge)
/common-skills:task  login-device 정리해줘                                      # done
```

- 이슈 방식 선택 규칙은 [task 스킬](./skills/task/SKILL.md#이슈-연결-방식)에 있습니다. 터미널이나 스크립트에서는 `--issue PROJ-123`, `--no-issue`, `--create-issue` 중 하나를 명시합니다. 기존 작업에 레포를 더할 때는 저장된 선택을 사용합니다.
- `[issue]` 로 이슈 링크 주소를 설정하면 PR 본문 맨 위에 링크를 넣습니다. 연결된 이슈 ID는 PR 제목과 커밋 첫 줄에 붙입니다.
- 첫 PR 은 작업 브랜치 커밋을 하나로 합쳐 올리고, PR 이 생긴 뒤의 수정은 새 커밋으로 그대로 올립니다.
- PR 본문의 파일 표는 git diff 에서 만들고, 빠진 파일이나 `TODO` 가 남으면 어떤 레포도 올리지 않습니다.
- 충돌 때문에 직접 rebase 했을 때만 `--rebased` 로 `--force-with-lease` push 합니다.
- 정리(`done`) 때 이 작업 브랜치로 올린 가장 최근 PR 이 머지됐고 그 뒤 새 커밋이 없으면 GitHub 원격 브랜치도 지웁니다. PR 이 열려 있거나 push 하지 않은 커밋(머지 뒤 만든 커밋 포함)이 있으면 아무것도 정리하지 않고 멈춥니다. PR 이 없거나 머지 없이 닫혔거나 머지 뒤 원격에 새 커밋이 있으면 남기고 사유를 보여 주며, 이때는 작업 워크스페이스를 닫지 않습니다. 원격 브랜치를 지우지 못하면 아무것도 정리하지 않고 멈춥니다.
- 작업 중 띄운 개발 서버 등은 `task.py run <작업> -- <명령>` 으로 띄우거나 `task.py track` 으로 적어 둡니다. 정리(`done`) 때 그 목록대로 끄고 지웁니다. 목록에 없는 프로세스가 작업 폴더에서 돌면 정리가 멈춥니다.
- herdr 나 Ovis 안에서 쓰면 작업마다 워크스페이스가 생기고 정리 때 닫힙니다(작업 탭 안에서 정리하면 다 끝난 뒤 1초 뒤에 닫힘). `.task.toml` 의 `[herdr] orchestrator` 를 정하면 새 작업은 그 워크스페이스에서만 만들어지고(작업 탭 에이전트가 작업을 늘리지 않게), `[herdr] label = "└ {task}"` 로 herdr 에서 작업 워크스페이스가 오케스트레이터 아래처럼 보이게 할 수 있습니다. Ovis 에서는 자동으로 그 아래에 묶이므로 `└` 가 필요 없습니다.

## YouTrack 이슈 자동 생성

`.task.toml`에 YouTrack 서버 주소와 프로젝트 키를 추가합니다. 프로젝트 키는 `PROJ-123`에서 `PROJ`에 해당합니다. 프로젝트를 조회하고 이슈를 생성할 수 있는 계정의 YouTrack 범위 토큰을 발급합니다. [토큰 발급](https://www.jetbrains.com/help/youtrack/devportal/Manage-Permanent-Token.html)

```toml
[issue]
url = "https://example.youtrack.cloud/issue/{id}"
pattern = "PROJ-[0-9]+"

[issue.youtrack]
base_url = "https://example.youtrack.cloud"
project = "PROJ"
```

로컬 Bash에서 아래 명령을 실행하고 프롬프트에 토큰을 붙여넣습니다. 파일 이름의 `example.youtrack.cloud`는 `base_url`의 호스트에 맞춥니다. 토큰은 터미널에 표시되지 않으며 같은 호스트를 쓰는 프로젝트에서 이 파일을 읽습니다. 호스트에 포트가 있으면 파일 이름에서 콜론을 `%3A`로 표기합니다.

```bash
(
  umask 077
  token_dir="${XDG_CONFIG_HOME:-$HOME/.config}/common-skills/youtrack"
  token_file="$token_dir/example.youtrack.cloud.token"
  mkdir -p "$token_dir" &&
    IFS= read -rs -p 'YouTrack token: ' token_value &&
    test -n "$token_value" &&
    touch "$token_file" &&
    chmod 600 "$token_file" &&
    printf '%s\n' "$token_value" > "$token_file"
  printf '\n'
)
```

YouTrack을 설정한 뒤 새 이슈를 만들려면 `--create-issue`를 지정합니다. 이슈 제목은 `--issue-title`로 줄 수 있으며 생략하면 작업 이름을 씁니다. 설명은 `--issue-description-file`로 UTF-8 파일을 전달합니다. 에이전트는 사용자가 자동 생성을 선택한 뒤 요청을 요약한 제목과 요청 원문을 전달합니다.

```bash
./task.sh new login-device api --create-issue --issue-title "기기 로그인 추가" --issue-description-file request.txt
```

`--issue PROJ-123`은 기존 이슈를 연결하고, `--no-issue`는 건너뜁니다. 이미 만든 작업에 레포를 더하면 연결된 이슈를 재사용합니다. YouTrack 이슈를 만들지 못하면 작업 생성이 멈춥니다. 이슈 생성 요청 이후 응답이 끊겨 결과를 알 수 없으면 YouTrack에서 생성 여부를 확인합니다. 이슈가 있으면 `--issue <ID>`로 연결하고, 생성되지 않았음을 확인했으면 작업 폴더들이 있는 곳의 `.youtrack-<작업>.pending` 파일을 지운 뒤 다시 실행할 수 있습니다.

## YouTrack 개인 필드 설정

에이전트는 프로젝트에서 처음으로 **새 이슈 자동 생성**을 선택했을 때 현재 필드와 선택지를 읽고 개인 설정을 도와줍니다. 나중에도 “YouTrack 개인 설정 바꿔 줘”라고 요청하면 최신 선택지와 저장된 설정을 함께 확인할 수 있습니다.

```bash
./task.sh youtrack settings
./task.sh youtrack fields
./task.sh youtrack configure --fields-file preferences.json
```

`settings`는 저장한 설정을 표시하며 최초에는 `null`을 반환합니다. `fields`의 `options`에 선택지가 있고, `multiple`이 `true`이면 여러 개를 고를 수 있습니다. `can_be_empty`와 `conditional`은 프로젝트의 필수 여부와 조건부 표시 여부를 안내합니다. `issue_type`이 `null`인 필드는 YouTrack 기본값을 사용하세요. YouTrack 워크플로는 필드 간 조건이나 추가 필수 항목을 적용할 수 있습니다. [YouTrack 커스텀 필드 형식](https://www.jetbrains.com/help/youtrack/devportal/api-concept-custom-fields.html)

`preferences.json`에는 조회 결과에 나온 필드 이름을 그대로 사용합니다. 아래의 필드 이름과 선택지 ID는 예시입니다.

```json
{
  "Priority": {"mode": "fixed", "value": "67-2"},
  "Assignee": {"mode": "ask"},
  "Due Date": {"mode": "ask"},
  "State": {"mode": "default"}
}
```

- `fixed`는 저장한 값을 새 이슈에 적용합니다.
- `ask`는 이슈마다 값을 물어봅니다.
- `default` 또는 생략한 필드는 생성 요청에서 빼서 YouTrack이 기본값을 적용하도록 합니다. `{}`를 저장하면 모든 필드에 기본값을 사용합니다.

선택형 필드는 `options`에서 고른 `id`를 문자열로 입력합니다. 여러 값을 받는 필드는 ID 배열을 입력합니다. 날짜는 `YYYY-MM-DD`, 날짜와 시간은 `2026-12-21T18:00:00+09:00`처럼 시간대가 포함된 ISO 8601 문자열을 입력합니다. 정수와 소수는 JSON 숫자, 기간은 분 단위 정수, 문자열과 텍스트는 JSON 문자열입니다. `configure`로 전체 설정을 저장하며 토큰과 별도로 `$XDG_CONFIG_HOME` 또는 `~/.config`의 `common-skills/youtrack/profiles/` 아래에 서버와 프로젝트별로 보관합니다.

이슈 자동 생성 때는 `youtrack fields --ask`로 이번에 물을 필드만 조회할 수 있습니다. 매번 묻기로 한 각 필드의 답을 `answers.json`에 넣고 `--issue-field-values-file`로 전달합니다. 예를 들어 `{"Assignee": "1-3", "Due Date": null}`이면 담당자를 지정하고 마감일에는 이번에 한해 YouTrack 기본값을 사용합니다. 고정값과 이번 답변은 생성 전에 최신 선택지로 검증합니다.

```bash
./task.sh new login-device api --create-issue --issue-title "기기 로그인 추가" \
  --issue-description-file request.txt --issue-field-values-file answers.json
```

## 정리할 때 YouTrack 상태 변경

`[issue.youtrack]`에 `done_state = "Done"`을 추가하고 `Done`을 YouTrack에 표시되는 상태 이름으로 바꿉니다. 상태 필드 이름이 `State`와 다르면 같은 곳에 `state_field`를 설정합니다. 토큰 계정에는 연결된 이슈의 상태를 수정할 권한이 필요합니다.

`done`은 로컬 정리를 마친 뒤 연결한 모든 이슈에 이 상태를 적용합니다. 상태 설정이 없거나, 연결된 이슈가 없거나, 남겨 둔 원격 작업 브랜치가 있으면 상태 변경을 건너뜁니다. 권한이나 YouTrack 워크플로 등의 이유로 변경에 실패하면 명령이 이슈 ID와 오류를 표시하고 작업 탭을 열어 둡니다. 로컬 정리는 끝난 상태이므로 표시된 이슈는 YouTrack에서 확인합니다.

## herdr·Ovis 에서 나눠 맡기기 (orchestrate)

herdr 안(`HERDR_ENV=1`)이나 Ovis 안(`HC_TERMINAL_ID` 있음)에서만 씁니다. 두 환경은 화면을 공유하지 않아 지금 쓰는 쪽에만 작업 워크스페이스가 생깁니다. Ovis 에서는 `task.py agent` 가 에이전트를 띄우면서 워크스페이스를 만듭니다. 일반 터미널에서는 쓰지 않고 평소처럼 직접 작업합니다.

```text
(오케스트레이터 워크스페이스)  web 에 로그인 기기 표시 추가해줘
  → 이슈 연결 방식과 에이전트 종류(Claude/Codex)를 묻고 답을 기다림
  → 서브에이전트가 레포 없이 task new + .handoff/brief.md(요청 원문·결정) + 에이전트 띄우기 + 시작 확인
  → 오케스트레이터는 바로 다음 요청을 받음. 생성에 실패했을 때만 알림
(작업 워크스페이스)  코드를 조사해 레포를 더하고 brief 를 채운 뒤 질문. 이후 질문·결과는 이 탭에서
(작업 워크스페이스)  리뷰는 Codex 탭으로 → 새 탭에 Codex 를 띄워 맡김
```

- 오케스트레이터는 `.task.toml` 의 `[herdr] orchestrator` 이름의 워크스페이스입니다. 레포 판단·코드 조사, 범위·방식 질문, 작업 탭 내용 전달·요약, 지켜보기·알림, 직접 구현, 머지는 하지 않습니다.
- 에이전트를 띄울 때 붙일 인자(Codex 모델·샌드박스 등)는 `[herdr] claude_args`·`codex_args` 에 둡니다. 형식은 [orchestrate 설정](./skills/orchestrate/references/settings.md).
- 프로젝트 AGENTS.md 에는 "herdr 나 Ovis 안이면 orchestrate 스킬을 먼저 읽고 따른다" 는 연결 문장만 두면 Claude 와 Codex 가 같은 규칙을 씁니다.
