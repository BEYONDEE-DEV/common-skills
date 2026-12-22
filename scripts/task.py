#!/usr/bin/env python3
"""task — 작업 단위 멀티레포 worktree 관리 (new / list / status / pr / agent / run / track / done)

프로젝트 루트(.task.toml 이 있는 폴더)에 레포들이 나란히 있고, 작업마다
<worktrees>/<작업>/<레포> worktree 를 만든다. 규칙은 .task.toml 에서 읽는다.

- 브랜치는 모든 레포에서 같은 이름(<branch_prefix><작업>)이고, 레포별 기준 브랜치([bases], 없으면 default_base)에서
  upstream 없이 만든다. 레포 없이 작업만 만들고 나중에 같은 이름으로 new 를 불러 더해도 된다.
- PR 은 사람이 GitHub 에서 Rebase and merge 하는 것을 전제로 한다.
  · 첫 PR: 작업 브랜치 커밋을 하나로 합치고(squash) 일반 push.
  · PR 이 이미 있으면: 새 커밋을 그대로 일반 push(합치지 않음).
  · 충돌 때문에 직접 rebase 한 경우에만 --rebased 로 --force-with-lease push.
- PR 본문은 <worktrees>/<작업>/.pr/<레포>.md 에 쓴다(형식은 pr 스킬). 파일별 변경 표의 파일 목록은 git diff 에서 뽑고,
  빠진 파일·TODO 가 남으면 어떤 레포도 올리지 않는다. 커밋 목록과 관련 PR 링크는 스크립트가 붙인다.
- 작업에서 띄운 것(오래 도는 프로세스, 작업 폴더 밖에 만든 파일, 정리 때 돌릴 명령)은 띄울 때 작업 기록(.task.json)
  launched 목록에 적는다: run 으로 띄우거나 track 으로 더한다.
- done 은 잃을 커밋이 없을 때만 지운다: 미커밋 변경이 없고, 모든 커밋이 원격이나 머지된 PR 에 있고, 열린 PR 이 없을 때.
  그다음 launched 목록의 프로세스를 끄고, 목록에 없는 프로세스가 작업 폴더에서 돌면 멈춘다. 목록의 정리 명령·파일을 처리하고 지운다.
- herdr 안에서 실행하면 작업 워크스페이스를 만들고(이름은 [herdr] label, cwd 는 프로젝트 루트) done 때 닫는다.
  done 을 그 작업 워크스페이스 안에서 실행했으면 마지막 단계에서 잠시 기다린 뒤 닫는다.
- Ovis(herdr-core) 안에서 실행하면(HC_TERMINAL_ID) herdr 대신 Ovis SDK 를 쓴다. 작업 워크스페이스는 agent 가 처음 에이전트를
  띄울 때 만들고 ID 를 .task.json 에 적는다. done 은 그 ID 의 워크스페이스만 닫는다.
  [herdr] orchestrator 가 있으면 사이드바에서 작업 워크스페이스를 그 아래로 묶는다(묶지 못해도 작업은 된다).
  [herdr] orchestrator 가 있으면 새 작업은 그 이름의 워크스페이스에서만 만든다(작업 탭 에이전트가 작업을 늘리지 않게).

.task.toml 예 (키를 빼면 기본값: worktrees="worktrees", branch_prefix="feature-", default_base="dev",
reserved=["main"], run_hint 없음, [bases] 비어 있음):
    worktrees = "worktrees"
    branch_prefix = "feature-"
    default_base = "dev"
    reserved = ["main", "tmp-*"]          # 작업 이름으로 못 쓰는 이름(* 패턴)
    run_hint = "make run TASK={task}"
    [bases]
    legacy-api = "release"
    [issue]                               # 연결한 이슈의 ID 형식과 PR 링크 주소를 정한다
    url = "https://example.youtrack.cloud/issue/{id}"
    pattern = "PROJ-[0-9]+"
    [herdr]                               # herdr·Ovis 안에서 실행할 때만 쓴다
    orchestrator = "my-project"           # 새 작업을 만들 수 있는 워크스페이스 이름(없으면 어디서나)
    label = "{task}"                      # 작업 워크스페이스 이름(기본 "{task}")
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import tomllib
from contextlib import closing, suppress
from datetime import date, datetime, time as datetime_time, timezone
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from pathlib import Path
from urllib.parse import SplitResult, quote, urlsplit

CONFIG_NAME = ".task.toml"


def find_root(start: Path) -> Path:
    for d in [start, *start.parents]:
        if (d / CONFIG_NAME).is_file():
            return d
    raise SystemExit(f"ERROR: {start} 위쪽에 {CONFIG_NAME} 가 없습니다. 프로젝트 루트에 만드세요 (python3 task.py --help)")


class Config:
    def __init__(self, root: Path):
        data = tomllib.loads((root / CONFIG_NAME).read_text(encoding="utf-8"))
        self.root = root
        self.wt_dir = root / data.get("worktrees", "worktrees")
        self.branch_prefix = data.get("branch_prefix", "feature-")
        self.default_base = data.get("default_base", "dev")
        self.bases = dict(data.get("bases", {}))
        self.reserved = list(data.get("reserved", ["main"]))
        self.run_hint = data.get("run_hint", "")
        issue = data.get("issue", {})
        self.issue_url = issue.get("url", "")          # 예: https://example.youtrack.cloud/issue/{id}
        self.issue_pattern = issue.get("pattern", "")  # 예: PROJ-[0-9]+
        self.youtrack = issue.get("youtrack")
        if not self.issue_url and isinstance(self.youtrack, dict):
            base_url = self.youtrack.get("base_url")
            if isinstance(base_url, str) and base_url.strip():
                self.issue_url = base_url.strip().rstrip("/") + "/issue/{id}"
        herdr = data.get("herdr", {})
        self.herdr_orchestrator = herdr.get("orchestrator", "")  # 새 작업을 만들 수 있는 워크스페이스 이름
        self.herdr_label = herdr.get("label", "{task}")          # 작업 워크스페이스 이름
        self.agent_args = {k: list(herdr.get(f"{k}_args", [])) for k in ("claude", "codex")}


CFG: Config  # main() 에서 채운다

# PR 본문에서 사람이(AI 가) 채우는 칸. 커밋·관련 PR 은 스크립트가 붙인다.
REQUIRED_SECTIONS = ["요청", "요청 밖 변경", "DB 변경", "주의해서 볼 곳", "데이터 흐름", "파일별 변경", "확인"]
FILES_SECTION = "파일별 변경"
PLACEHOLDER = "TODO"


class Fail(Exception):
    pass


def info(msg: str = "") -> None:
    print(msg, flush=True)


def run(args: list[str], cwd: Path | None = None, check: bool = True, input: str | None = None) -> subprocess.CompletedProcess:
    proc = subprocess.run(args, cwd=cwd, text=True, capture_output=True, input=input)
    if check and proc.returncode != 0:
        raise Fail(f"{' '.join(args)}\n{(proc.stderr or proc.stdout).strip()}")
    return proc


def git(repo: Path, *args: str, check: bool = True) -> str:
    return run(["git", "-C", str(repo), *args], check=check).stdout.strip()


def git_ok(repo: Path, *args: str) -> bool:
    return run(["git", "-C", str(repo), *args], check=False).returncode == 0


def gh_json(repo: Path, *args: str):
    out = run(["gh", *args], cwd=repo).stdout.strip()
    return json.loads(out) if out else None


# ---------- 공통 ----------

def check_task_name(task: str) -> None:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", task):
        raise Fail(f"작업 이름은 소문자·숫자·- 만 씁니다: '{task}'")
    for pat in CFG.reserved:
        if fnmatch.fnmatchcase(task, pat):
            raise Fail(f"'{task}' 는 {CONFIG_NAME} 의 reserved({pat}) 라 작업 이름으로 못 씁니다")


def task_dir(task: str, must_exist: bool = True) -> Path:
    check_task_name(task)
    d = CFG.wt_dir / task
    if must_exist and not d.is_dir():
        raise Fail(f"작업 폴더가 없습니다: {d}")
    return d


def task_repos(tdir: Path) -> list[Path]:
    return sorted(p for p in tdir.iterdir() if p.is_dir() and (p / ".git").exists())


def base_of(repo_name: str) -> str:
    return CFG.bases.get(repo_name, CFG.default_base)


def remote_sha(repo: Path, branch: str) -> str:
    line = git(repo, "ls-remote", "origin", f"refs/heads/{branch}")
    return line.split()[0] if line else ""


def fetch_base(repo: Path, base: str) -> str:
    """origin/<base> 를 받아오고 GitHub 와 같은지 확인한다(fetch 가 조용히 안 갱신된 적이 있음)."""
    run(["git", "-C", str(repo), "fetch", "--quiet", "origin", base])
    remote = remote_sha(repo, base)
    local = git(repo, "rev-parse", f"refs/remotes/origin/{base}", check=False)
    if not remote or remote != local:
        raise Fail(f"{repo.name}: origin/{base} 가 GitHub 와 다릅니다(로컬 {local[:9]}, 원격 {remote[:9]})")
    return local


def ovis_cli() -> str | None:
    return shutil.which(os.environ.get("OVIS_CLI") or "ovis")


def in_ovis() -> bool:
    """Ovis(herdr-core)가 띄운 터미널인지. 옛 herdr 와는 워크스페이스를 공유하지 않는다."""
    return bool(os.environ.get("HC_TERMINAL_ID")) and ovis_cli() is not None


def ovis(tool: str, **data):
    cli = ovis_cli()
    if not cli:
        raise Fail("ovis 명령을 찾지 못했습니다")
    try:
        proc = subprocess.run([cli, "sdk", "call", tool, "--input", json.dumps(data, ensure_ascii=False)],
                              text=True, capture_output=True, timeout=40)
    except subprocess.TimeoutExpired:
        raise Fail(f"Ovis {tool} 응답이 없습니다. 이미 처리됐을 수 있으니 Ovis 화면을 확인한 뒤 다시 하세요") from None
    try:
        out = json.loads(proc.stdout or proc.stderr)
    except ValueError:
        out = None
    if proc.returncode != 0 or out is None or (isinstance(out, dict) and isinstance(out.get("error"), dict)):
        raise Fail(f"Ovis {tool} 실패\n{(proc.stdout or proc.stderr).strip()}")
    return out


def ovis_here() -> str:
    """이 터미널이 있는 워크스페이스 id. 터미널 id 는 짧은 번호라 폴더가 이 프로젝트인지도 본다."""
    root = CFG.root.resolve()
    rows = [t for t in ovis("terminals.list") if t.get("terminal_id") == os.environ.get("HC_TERMINAL_ID")
            and any(Path(t[k]).resolve().is_relative_to(root) for k in ("cwd", "foreground_cwd") if t.get(k))]
    return rows[0]["workspace_id"] if len(rows) == 1 else ""


def in_herdr() -> bool:
    return not in_ovis() and os.environ.get("HERDR_ENV") == "1" and shutil.which("herdr") is not None


def herdr_workspaces() -> list[dict]:
    if not in_herdr():
        return []
    proc = run(["herdr", "workspace", "list"], check=False)
    try:
        return list(json.loads(proc.stdout)["result"]["workspaces"])
    except (ValueError, KeyError, TypeError):
        return []


def herdr_task_label(task: str) -> str:
    return CFG.herdr_label.format(task=task)


def herdr_task_ws(task: str) -> str:
    """작업 워크스페이스 id. label 설정 전에 만든 워크스페이스(이름 = 작업 이름)도 찾는다."""
    by_label = {w.get("label"): w["workspace_id"] for w in herdr_workspaces() if "workspace_id" in w}
    return by_label.get(herdr_task_label(task)) or by_label.get(task, "")


def check_orchestrator(task: str) -> None:
    """[herdr] orchestrator 가 있으면 새 작업은 그 워크스페이스에서만 만든다. 있는 작업에 레포를 더하는 건 된다."""
    if not (CFG.herdr_orchestrator and (in_ovis() or in_herdr())):
        return
    here = ovis_here() if in_ovis() else os.environ.get("HERDR_WORKSPACE_ID", "")
    spaces = ovis("workspaces.list") if in_ovis() else herdr_workspaces()
    label = next((w.get("label", "") for w in spaces if w.get("workspace_id") == here), "")
    if label != CFG.herdr_orchestrator:
        raise Fail(f"새 작업('{task}')은 오케스트레이터 워크스페이스('{CFG.herdr_orchestrator}')에서만 만듭니다"
                   f"(지금: '{label or here or '?'}'). 사용자에게 오케스트레이터 탭에서 새 작업으로 요청해 달라고 하세요. "
                   f"지금 작업에 레포를 더하려면 지금 작업 이름을 쓰세요")


# ---------- new / list ----------

META_NAME = ".task.json"


def load_meta(tdir: Path) -> dict | None:
    f = tdir / META_NAME
    return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None


def save_meta(tdir: Path, meta: dict) -> None:
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=tdir, delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(json.dumps(meta, ensure_ascii=False, indent=2) + "\n")
            f.close()
            temp.replace(tdir / META_NAME)
        finally:
            temp.unlink(missing_ok=True)


class YouTrackRejected(Fail):
    """YouTrack에서 요청을 거절한 경우. 원인을 해결한 뒤 다시 시도할 수 있다."""


def youtrack_json(conn: HTTPConnection, path: str, token: str, action: str, data: dict | None = None,
                  *, response_type: type = dict) -> dict | list:
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    body = None
    if data is not None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    try:
        conn.request("POST" if data is not None else "GET", path, body=body, headers=headers)
        with conn.getresponse() as response:
            if not 200 <= response.status < 300:
                reason = {
                    400: "요청 내용이나 프로젝트 필수 항목을 확인하세요",
                    401: "토큰을 확인하세요",
                    403: "프로젝트 접근 및 요청에 필요한 이슈 권한을 확인하세요",
                    404: "서버 주소와 프로젝트를 확인하세요",
                    422: "요청 내용이나 프로젝트 필수 항목을 확인하세요",
                    429: "요청 한도에 도달했습니다. 잠시 뒤 다시 시도하세요",
                }.get(response.status)
                if reason:
                    raise YouTrackRejected(f"YouTrack {action} 실패 (HTTP {response.status}). {reason}")
                raise Fail(f"YouTrack {action} 실패 (HTTP {response.status})")
            result = json.load(response)
    except (OSError, HTTPException, ValueError) as e:
        raise Fail(f"YouTrack {action} 중 연결 또는 응답 오류 ({type(e).__name__})") from None
    if not isinstance(result, response_type):
        raise Fail(f"YouTrack {action} 응답의 형식이 올바르지 않습니다")
    return result


def youtrack_config_dir() -> Path:
    config_home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return config_home / "common-skills" / "youtrack"


def youtrack_token(host: str) -> str:
    path = youtrack_config_dir() / (quote(host, safe="") + ".token")
    try:
        with path.open(encoding="utf-8") as f:
            if os.fstat(f.fileno()).st_mode & 0o077:
                raise Fail(f"YouTrack 토큰 파일을 사용자만 읽을 수 있게 설정하세요 (chmod 600 {path})")
            token = f.read().strip()
    except (OSError, UnicodeError):
        raise Fail(f"YouTrack 토큰 파일을 읽을 수 없습니다. 이 위치에 설정하세요: {path}") from None
    if not re.fullmatch(r"[!-~]+", token):
        raise Fail("YouTrack 토큰 파일에 유효한 토큰 한 줄을 넣으세요")
    return token


def check_issue_id(issue_id: str) -> None:
    if CFG.issue_pattern and not re.fullmatch(CFG.issue_pattern, issue_id):
        raise Fail(f"이슈 ID 형식이 아닙니다: '{issue_id}' ({CONFIG_NAME} [issue] pattern = {CFG.issue_pattern})")


def pending_issue_message(task: str) -> str:
    return (f"'{task}' 이슈가 이미 생성됐을 수 있습니다. YouTrack에서 확인한 뒤 "
            "생성된 ID를 --issue <ID> 로 연결하세요. 이슈 없이 진행하려면 --no-issue 를 주세요")


def youtrack_base(base_url: str) -> SplitResult:
    try:
        base = urlsplit(base_url.strip())
        if (base.scheme != "https" or not base.hostname or base.username is not None
                or base.query or base.fragment or any(c.isspace() for c in base.netloc)):
            raise ValueError
        _ = base.port  # 포트도 URL 검증에 포함한다.
    except ValueError:
        raise Fail(f"{CONFIG_NAME} [issue.youtrack] base_url 에 YouTrack HTTPS 주소를 설정하세요") from None
    return base


def youtrack_connection(base_url: str) -> tuple[HTTPSConnection, str, str]:
    base = youtrack_base(base_url)
    token = youtrack_token(base.netloc.lower())
    api = base.path.rstrip("/") + "/api"
    return HTTPSConnection(base.hostname, base.port, timeout=10), api, token


def youtrack_project() -> tuple[str, str]:
    config = CFG.youtrack
    if not isinstance(config, dict) or not all(isinstance(config.get(k), str) and config[k].strip()
                                               for k in ("base_url", "project")):
        raise Fail(f"{CONFIG_NAME} [issue.youtrack] 에 base_url 과 project 를 설정하세요")
    return config["base_url"], config["project"].strip()


def youtrack_settings_path(base_url: str, project: str) -> Path:
    base = youtrack_base(base_url)
    host = base.netloc.lower()
    if base.port == 443:
        host = host.rsplit(":", 1)[0]
    server = quote(host + base.path.rstrip("/"), safe="")
    return youtrack_config_dir() / "profiles" / f"server-{server}" / (quote(project, safe="") + ".json")


def read_youtrack_fields_file(path: Path, *, missing_ok: bool = False) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        if missing_ok:
            return None
        raise Fail(f"YouTrack 필드 파일이 없습니다 ({path})") from None
    except (OSError, UnicodeError, ValueError):
        raise Fail(f"YouTrack 필드 파일을 UTF-8 JSON으로 읽을 수 없습니다 ({path})") from None
    if not isinstance(data, dict):
        raise Fail(f"YouTrack 필드 파일에는 필드 이름으로 된 JSON 객체를 넣으세요 ({path})")
    return data


def validate_youtrack_settings(settings: dict) -> None:
    for name, rule in settings.items():
        if isinstance(rule, dict):
            match rule.get("mode"):
                case "fixed" if set(rule) == {"mode", "value"} and rule["value"] is not None:
                    continue
                case "ask" | "default" if set(rule) == {"mode"}:
                    continue
        raise Fail(f"YouTrack 필드 '{name}'의 설정을 확인하세요. fixed에는 value가 필요하고 ask와 default에는 mode만 넣으세요")


def youtrack_collection(conn: HTTPConnection, path: str, token: str, fields: str, action: str) -> list[dict]:
    rows = []
    page_size = 42
    while True:
        url = f"{path}?fields={fields}&$top={page_size}&$skip={len(rows)}"
        page = youtrack_json(conn, url, token, action, response_type=list)
        if any(not isinstance(row, dict) for row in page):
            raise Fail(f"YouTrack {action} 응답의 형식이 올바르지 않습니다")
        rows.extend(page)
        if len(page) < page_size:
            return rows


YOUTRACK_BUNDLES = {"enum": "Enum", "build": "Build", "version": "Version", "ownedField": "Owned", "user": "User"}
YOUTRACK_SIMPLE_TYPES = {"int": "Simple", "integer": "Simple", "float": "Simple", "string": "Simple",
                        "date and time": "Simple", "date": "Date", "period": "Period", "text": "Text"}


def youtrack_bundle_options(conn: HTTPConnection, api: str, token: str, kind: str, bundle_id: str) -> list[dict]:
    path = f"{api}/admin/customFieldSettings/bundles/{kind}/{quote(bundle_id, safe='')}"
    if kind == "user":
        users = youtrack_collection(conn, f"{path}/aggregatedUsers", token, "id,login,fullName,banned", "사용자 선택지 조회")
        return [{"id": user["id"], "name": user.get("fullName") or user["login"], "login": user["login"]}
                for user in users if user.get("id") and user.get("login") and not user.get("banned")]
    values = youtrack_collection(conn, f"{path}/values", token, "id,name,archived", "필드 선택지 조회")
    return [{"id": value["id"], "name": value["name"]}
            for value in values if value.get("id") and value.get("name") and not value.get("archived")]


def youtrack_project_fields(conn: HTTPConnection, api: str, token: str, project: str,
                            names: set[str] | None = None) -> dict[str, dict]:
    path = f"{api}/admin/projects/{quote(project, safe='')}/customFields"
    fields = "field(name,fieldType(valueType,isMultiValue)),canBeEmpty,condition(id),bundle(id)"
    entries = youtrack_collection(conn, path, token, fields, "프로젝트 필드 조회")
    result = {}
    bundles = {}
    for entry in entries:
        field = entry.get("field") or {}
        name = field.get("name")
        if not name or (names is not None and name not in names):
            continue
        field_type = field.get("fieldType") or {}
        kind = field_type.get("valueType")
        multiple = field_type.get("isMultiValue") is True
        issue_type = None
        options = None
        if kind in YOUTRACK_BUNDLES or (kind == "state" and not multiple):
            bundle_id = (entry.get("bundle") or {}).get("id")
            if bundle_id:
                key = (kind, bundle_id)
                if key not in bundles:
                    bundles[key] = youtrack_bundle_options(conn, api, token, kind, bundle_id)
                options = bundles[key]
                issue_type = "State" if kind == "state" else ("Multi" if multiple else "Single") + YOUTRACK_BUNDLES[kind]
        elif not multiple:
            issue_type = YOUTRACK_SIMPLE_TYPES.get(kind)
        result[name] = {"type": kind, "multiple": multiple, "can_be_empty": entry.get("canBeEmpty"),
                        "conditional": bool(entry.get("condition")), "options": options,
                        "issue_type": f"{issue_type}IssueCustomField" if issue_type else None}
    return result


def youtrack_field_value(name: str, field: dict, value: object) -> object:
    kind = field["type"]
    if field["options"] is not None:
        choices = value if field["multiple"] else [value]
        options = {option["id"]: option for option in field["options"]}
        if (isinstance(choices, list) and choices
                and all(isinstance(choice, str) and choice in options for choice in choices)
                and len(set(choices)) == len(choices)):
            attr = "login" if kind == "user" else "name"
            selected = [{attr: options[choice][attr]} for choice in choices]
            return selected if field["multiple"] else selected[0]
    elif kind == "string" and isinstance(value, str):
        return value
    elif kind == "text" and isinstance(value, str):
        return {"text": value}
    elif kind in {"int", "integer", "period"} and type(value) is int and -(2**31) <= value < 2**31:
        return {"minutes": value} if kind == "period" else value
    elif kind == "float" and type(value) in {int, float} and -sys.float_info.max <= value <= sys.float_info.max:
        return value
    elif kind in {"date", "date and time"} and isinstance(value, str):
        try:
            if kind == "date" and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
                instant = datetime.combine(date.fromisoformat(value), datetime_time(12), timezone.utc)
                return int(instant.timestamp() * 1000)
            if kind == "date and time":
                instant = datetime.fromisoformat(value)
                if instant.tzinfo is not None:
                    return int(instant.timestamp() * 1000)
        except (ValueError, OverflowError, OSError):
            pass
    raise Fail(f"YouTrack 필드 '{name}'의 값이 유효하지 않습니다. youtrack fields로 최신 선택지와 입력 형식을 확인하세요")


def youtrack_custom_fields(fields: dict, settings: dict, answers: dict) -> list[dict]:
    custom_fields = []
    for name, rule in settings.items():
        field = fields.get(name, {})
        if not field.get("issue_type"):
            raise Fail(f"YouTrack 필드 '{name}'의 값을 설정할 수 없습니다. youtrack fields로 현재 프로젝트 필드를 확인하세요")
        value = rule["value"] if rule["mode"] == "fixed" else answers.get(name)
        if value is not None:
            custom_fields.append({"name": name, "$type": field["issue_type"], "value": youtrack_field_value(name, field, value)})
    return custom_fields


def cmd_youtrack(a: argparse.Namespace) -> None:
    base_url, project = youtrack_project()
    path = youtrack_settings_path(base_url, project)
    if a.youtrack_cmd == "settings":
        info(json.dumps(read_youtrack_fields_file(path, missing_ok=True), ensure_ascii=False, indent=2))
        return
    if a.youtrack_cmd == "fields":
        names = None
        if a.ask:
            settings = read_youtrack_fields_file(path, missing_ok=True) or {}
            validate_youtrack_settings(settings)
            names = {name for name, rule in settings.items() if rule["mode"] == "ask"}
        fields = {}
        if names is None or names:
            conn, api, token = youtrack_connection(base_url)
            with closing(conn):
                fields = youtrack_project_fields(conn, api, token, project, names)
        info(json.dumps(fields, ensure_ascii=False, indent=2))
        return

    settings = read_youtrack_fields_file(a.fields_file)
    validate_youtrack_settings(settings)
    active = {name: rule for name, rule in settings.items() if rule["mode"] != "default"}
    if active:
        conn, api, token = youtrack_connection(base_url)
        with closing(conn):
            fields = youtrack_project_fields(conn, api, token, project, set(active))
        youtrack_custom_fields(fields, active, {})
    tmp_path = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
            tmp_path = Path(tmp.name)
            json.dump(settings, tmp, ensure_ascii=False, indent=2, allow_nan=False)
            tmp.write("\n")
        tmp_path.replace(path)
    except (OSError, UnicodeError, ValueError):
        raise Fail(f"YouTrack 개인 설정을 저장하지 못했습니다 ({path})") from None
    finally:
        if tmp_path is not None:
            with suppress(OSError):
                tmp_path.unlink(missing_ok=True)
    info(f"· YouTrack 개인 설정 저장 ({path})")


def create_youtrack_issue(a: argparse.Namespace, pending: Path) -> str:
    base_url, project = youtrack_project()
    data = {"summary": (a.issue_title or "").strip() or a.task}
    if a.issue_description_file is not None:
        try:
            data["description"] = a.issue_description_file.read_bytes().decode("utf-8")
        except (OSError, UnicodeError):
            raise Fail("--issue-description-file 의 UTF-8 파일을 읽을 수 없습니다") from None
    profile = read_youtrack_fields_file(youtrack_settings_path(base_url, project), missing_ok=True)
    settings = profile or {}
    validate_youtrack_settings(settings)
    answers = read_youtrack_fields_file(a.issue_field_values_file) if a.issue_field_values_file else {}
    asked = {name for name, rule in settings.items() if rule["mode"] == "ask"}
    missing = asked - answers.keys()
    extra = answers.keys() - asked
    if missing:
        raise Fail(f"YouTrack 필드 답변이 필요합니다 (--issue-field-values-file): {', '.join(sorted(missing))}")
    if extra:
        raise Fail(f"매번 질문으로 설정된 YouTrack 필드만 답변 파일에 넣으세요: {', '.join(sorted(extra))}")
    active = {name: rule for name, rule in settings.items() if rule["mode"] != "default"}
    conn, api, token = youtrack_connection(base_url)
    with closing(conn):
        if profile is None:
            print("· YouTrack 개인 설정이 없습니다. youtrack fields로 선택지를 조회하고 youtrack configure로 저장할 수 있습니다.",
                  file=sys.stderr)
        project_path = quote(project, safe="")
        project_id = youtrack_json(conn, f"{api}/admin/projects/{project_path}?fields=id", token, "프로젝트 조회").get("id")
        if not isinstance(project_id, str) or not project_id:
            raise Fail("YouTrack 프로젝트 조회 응답에 프로젝트 ID가 없습니다")
        data["project"] = {"id": project_id}
        if active:
            fields = youtrack_project_fields(conn, api, token, project_id, set(active))
            custom_fields = youtrack_custom_fields(fields, active, answers)
            if custom_fields:
                data["customFields"] = custom_fields
        # 생성 요청을 보낸 뒤 결과가 불확실하면 다시 POST 하지 않는다.
        pending.touch()
        try:
            result = youtrack_json(conn, f"{api}/issues?fields=idReadable", token, "이슈 생성", data)
            issue_id = result.get("idReadable")
            if not isinstance(issue_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*-[0-9]+", issue_id):
                raise Fail("YouTrack 생성 응답에 이슈 ID가 없습니다")
            check_issue_id(issue_id)
        except YouTrackRejected:
            pending.unlink()
            raise
        except Fail as e:
            raise Fail(f"{e}. {pending_issue_message(a.task)}") from None
    return issue_id


def update_youtrack_done_state(issue_ids: list[str]) -> None:
    config = CFG.youtrack
    if not issue_ids or not isinstance(config, dict) or "done_state" not in config:
        return
    state = config["done_state"]
    field_name = config.get("state_field", "State")
    base_url = config.get("base_url")
    if not all(isinstance(value, str) and value.strip() for value in (state, field_name, base_url)):
        raise Fail(f"{CONFIG_NAME} [issue.youtrack] 의 base_url, done_state, state_field 설정을 확인하세요")
    state = state.strip()
    field_name = field_name.strip()
    data = {"customFields": [{"name": field_name, "$type": "StateIssueCustomField", "value": {"name": state}}]}
    conn, api, token = youtrack_connection(base_url)
    failures = []
    with closing(conn):
        for issue_id in issue_ids:
            path = f"{api}/issues/{quote(issue_id, safe='')}?fields=customFields(name,value(name))"
            try:
                result = youtrack_json(conn, path, token, f"{issue_id} 상태를 '{state}'로 변경", data)
                fields = result.get("customFields")
                value = None
                if isinstance(fields, list):
                    value = next((field.get("value") for field in fields
                                  if isinstance(field, dict) and field.get("name") == field_name), None)
                if not isinstance(value, dict) or value.get("name") != state:
                    raise Fail(f"YouTrack {issue_id} 응답에서 '{field_name}' 상태가 '{state}'인지 확인할 수 없습니다")
            except Fail as e:
                conn.close()  # 연결이 끊긴 경우에도 다음 이슈 요청은 새 연결로 보낸다.
                failures.append(str(e))
            else:
                info(f"· YouTrack: {issue_id} 상태를 '{state}'로 변경")
    if failures:
        raise Fail("\n".join(failures))


def resolve_issues(a: argparse.Namespace, meta: dict | None, *, is_new: bool, pending: Path | None) -> dict:
    """새 작업에는 명시한 이슈 선택을 요구하고, 기존 작업에는 저장된 결정을 재사용한다."""
    meta = meta or {"issues": [], "issue_skipped": False}
    new = [i.strip() for i in (a.issue or []) if i.strip()]
    if a.issue and not new:
        raise Fail("--issue 에 기존 이슈 ID 를 주세요")
    if not new and not a.no_issue and not (meta["issues"] or meta["issue_skipped"]):
        if pending is not None and pending.exists():
            raise Fail(pending_issue_message(a.task))
        if is_new:
            if not a.create_issue:
                raise Fail("새 작업의 이슈 방식을 선택하세요: --issue <ID> (기존 이슈 연결), "
                           "--no-issue (이슈 없이 진행), --create-issue (새 YouTrack 이슈 생성)")
            if pending is None:
                raise Fail(f"--create-issue 를 쓰려면 {CONFIG_NAME} 에 [issue.youtrack] 을 설정하세요")
            new = [create_youtrack_issue(a, pending)]
    for i in new:
        check_issue_id(i)
        if i not in meta["issues"]:
            meta["issues"].append(i)
    meta["issue_skipped"] = not meta["issues"] and (a.no_issue or meta["issue_skipped"])
    return meta


def with_issue_ids(subject: str, ids: list[str]) -> str:
    """제목(커밋 첫 줄·PR 제목)에 이슈 ID 가 하나도 없으면 끝에 ' (ID, ID)' 를 붙인다."""
    if not ids or any(i in subject for i in ids):
        return subject
    return f"{subject} ({', '.join(ids)})"


def tag_head_commit() -> int:
    """git rebase --exec 에서 커밋마다 불린다: 첫 줄에 이슈 ID 가 없으면 붙여 고쳐 쓴다."""
    ids = [i for i in os.environ.get("TASK_ISSUE_IDS", "").split(",") if i]
    message = subprocess.run(["git", "log", "-1", "--format=%B"], text=True, capture_output=True, check=True).stdout
    subject, _, rest = message.partition("\n")
    tagged = with_issue_ids(subject, ids)
    if tagged != subject:
        subprocess.run(["git", "commit", "--quiet", "--amend", "-F", "-"], input=tagged + "\n" + rest, text=True, check=True)
    return 0


def tag_unpushed_commits(c: dict, ids: list[str]) -> int:
    """아직 push 하지 않은 커밋 가운데 이슈 ID 가 없는 커밋의 첫 줄에 ID 를 붙인다(원격 기록은 바꾸지 않음)."""
    r = c["repo"]
    since = c["remote"] if c["remote"] and git_ok(r, "merge-base", "--is-ancestor", c["remote"], "HEAD") else \
        git(r, "merge-base", "HEAD", f"origin/{c['base']}")
    subjects = git(r, "log", "--format=%s", f"{since}..HEAD").splitlines()
    missing = [x for x in subjects if not any(i in x for i in ids)]
    if not ids or not missing:
        return 0
    env = {**os.environ, "TASK_ISSUE_IDS": ",".join(ids)}
    exec_cmd = f"{sys.executable} {Path(__file__).resolve()} _tag-head"
    proc = subprocess.run(["git", "-C", str(r), "rebase", "--quiet", "--exec", exec_cmd, since], env=env, text=True, capture_output=True)
    if proc.returncode != 0:
        run(["git", "-C", str(r), "rebase", "--abort"], check=False)
        raise Fail(f"{c['name']}: 커밋 메시지에 이슈 ID 를 붙이지 못했습니다\n{(proc.stderr or proc.stdout).strip()}")
    return len(missing)


def issue_lines(meta: dict | None) -> list[str]:
    if not meta or not (meta["issues"] or meta["issue_skipped"] or CFG.issue_url):
        return []
    if not meta["issues"]:
        return ["- 없음 (작업을 만들 때 건너뜀)"]
    return [f"- [{i}]({CFG.issue_url.format(id=i)})" if CFG.issue_url else f"- {i}" for i in meta["issues"]]


def cmd_new(a: argparse.Namespace) -> None:
    if not a.create_issue and any(value is not None for value in
                                  (a.issue_title, a.issue_description_file, a.issue_field_values_file)):
        raise Fail("--issue-title·--issue-description-file·--issue-field-values-file 은 --create-issue 와 함께 주세요")
    tdir = task_dir(a.task, must_exist=False)
    if CFG.youtrack is None:
        create_task(a, tdir)
        return
    # 작업 폴더를 만들기 전부터 같은 작업 이름의 생성 요청을 직렬화한다.
    from fcntl import LOCK_EX, flock

    try:
        CFG.wt_dir.mkdir(parents=True, exist_ok=True)
        lock = os.open(CFG.wt_dir, os.O_RDONLY)
        try:
            flock(lock, LOCK_EX)
            create_task(a, tdir, CFG.wt_dir / f".youtrack-{a.task}.pending")
        finally:
            os.close(lock)
    except OSError as e:
        raise Fail(f"'{a.task}' 작업 기록을 처리하지 못했습니다 ({e.strerror})") from None


def create_task(a: argparse.Namespace, tdir: Path, pending: Path | None = None) -> None:
    is_new = not tdir.is_dir()
    if is_new:
        check_orchestrator(a.task)
    repos = a.repos
    if not repos and (a.base or a.branch):
        raise Fail("--base·--branch 는 레포와 함께 주세요 (new <작업> <레포...>)")
    for r in repos:
        if "/" in r or not (CFG.root / r / ".git").exists():
            raise Fail(f"레포가 아닙니다: '{r}' ({CFG.root} 아래 레포 폴더 이름을 쓰세요)")
    branch = a.branch or f"{CFG.branch_prefix}{a.task}"
    meta = resolve_issues(a, load_meta(tdir) if not is_new else None, is_new=is_new, pending=pending)
    tdir.mkdir(parents=True, exist_ok=True)
    save_meta(tdir, meta)
    if pending is not None:
        pending.unlink(missing_ok=True)
    lines = issue_lines(meta)
    if lines:
        info("· 이슈: " + ", ".join(meta["issues"]) if meta["issues"] else "· 이슈: 없음(건너뜀)")

    for r in repos:
        path, main = tdir / r, CFG.root / r
        if path.exists():
            info(f"· {r}: 이미 있음 — 건너뜀")
            continue
        base = a.base or base_of(r)
        sha = fetch_base(main, base)
        if git_ok(main, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}"):
            raise Fail(f"{r}: 로컬 브랜치 {branch} 가 이미 있습니다. 다른 작업 이름이나 --branch 를 쓰세요")
        if remote_sha(main, branch):
            raise Fail(f"{r}: 원격에 {branch} 가 이미 있습니다(지난 작업일 수 있음). 다른 작업 이름이나 --branch 를 쓰세요")
        git(main, "worktree", "add", "--quiet", "--no-track", "-b", branch, str(path), f"origin/{base}")
        if a.base:  # 설정과 다를 수 있는 기준은 적어 두고 status·pr 이 그대로 쓴다
            meta.setdefault("bases", {})[r] = base
            save_meta(tdir, meta)
        info(f"· {r}: {branch} ← origin/{base} ({sha[:9]})")
    if not task_repos(tdir):
        info(f"· 레포 없이 만듦 — 고치기 전에 new {a.task} <레포...> 로 더하세요")

    if in_ovis() and is_new:
        info(f"· Ovis: 작업 워크스페이스는 에이전트를 띄울 때 만듦 (agent {a.task} claude|codex --prompt <지시>)")
    if in_herdr():
        label = herdr_task_label(a.task)
        if herdr_task_ws(a.task):
            info(f"· herdr: 워크스페이스 '{label}' 이미 있음")
        else:
            run(["herdr", "workspace", "create", "--cwd", str(CFG.root), "--label", label, "--no-focus"])
            info(f"· herdr: 워크스페이스 '{label}' 만듦 (cwd={CFG.root})")
    if CFG.run_hint:
        info()
        info("실행: " + CFG.run_hint.format(task=a.task))


OVIS_WS = "ovis_workspace"
AGENT_START_WAIT = 20  # 에이전트가 지시를 받아 일을 시작하는지 지켜보는 최대 초.


def ovis_task_ws(meta: dict | None) -> str:
    """작업에 적어 둔 Ovis 워크스페이스 id. 이미 닫혔으면 ""."""
    ws = (meta or {}).get(OVIS_WS, "")
    return ws if ws and any(w.get("workspace_id") == ws for w in ovis("workspaces.list")) else ""


GROUP_LABEL = "ovis.worktree"


def hc_labels(terminal: str) -> dict:
    out = json.loads(run(["hc", "get", terminal, "--json"]).stdout)
    return out.get("terminal", out).get("labels") or {}


def ovis_group(ws: str, tdir: Path) -> None:
    """사이드바에서 작업 워크스페이스를 오케스트레이터 아래로 묶는다.
    Ovis 0.5.18 에는 상위를 정하는 기능이 없고, 터미널의 ovis.worktree 라벨(저장소·원본·worktree)만 보고 묶는다.
    공식 기능이 아니므로 안 되면 알리기만 하고 넘어간다. 다른 값이 이미 있는 터미널은 바꾸지 않는다."""
    if not CFG.herdr_orchestrator:
        return
    try:
        parents = [w["workspace_id"] for w in ovis("workspaces.list") if w.get("label") == CFG.herdr_orchestrator]
        if len(parents) != 1:
            raise Fail(f"이름이 '{CFG.herdr_orchestrator}' 인 워크스페이스가 {len(parents)}개입니다")
        root = str(CFG.root)
        facts = {"repo_key": root, "repo_name": CFG.root.name, "repo_root": root}
        for space, path, linked in ((parents[0], root, False), (ws, str(tdir), True)):
            value = json.dumps({**facts, "checkout_path": path, "is_linked_worktree": linked}, ensure_ascii=False)
            for t in [t["terminal_id"] for t in ovis("terminals.list") if t.get("workspace_id") == space]:
                labels = hc_labels(t)
                if labels.get("herdr.space") != space:
                    raise Fail(f"터미널 {t} 가 Ovis 와 hc 에서 다르게 보입니다")
                now = labels.get(GROUP_LABEL)
                if now and json.loads(now).get("repo_key") != root:
                    raise Fail(f"터미널 {t} 에 다른 저장소 묶음이 이미 있습니다")
                if not now:
                    run(["hc", "label", t, f"{GROUP_LABEL}={value}"])
    except (Fail, OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        info(f"· Ovis: 사이드바에서 '{CFG.herdr_orchestrator}' 아래로 묶지 못했습니다(작업에는 지장 없음): {e}")


def cmd_agent(a: argparse.Namespace) -> None:
    """Ovis 에서 작업 워크스페이스에 에이전트를 띄운다. 워크스페이스가 없으면 만들고, 있으면 새 탭으로 띄운다."""
    tdir = task_dir(a.task)
    if not in_ovis():
        raise Fail("agent 는 Ovis 안에서만 씁니다. herdr 에서는 orchestrate 스킬의 herdr 명령을 쓰세요")
    # 지시에 작업 폴더 절대 경로가 있으면 done 이 그 에이전트를 목록에 없는 프로세스로 본다. 시작 폴더가 루트라 상대 경로로 바꿔도 같다.
    prompt = a.prompt.strip().replace(f"{tdir}/", f"{tdir.relative_to(CFG.root)}/")
    if not prompt or prompt.startswith("-"):
        raise Fail("--prompt 에 지시를 주세요(- 로 시작할 수 없음)")
    extra = a.command or [x.replace("{root}", str(CFG.root)) for x in CFG.agent_args[a.kind]]
    # Ovis 의 first_message 는 보고 있는 화면이 없으면 보류되므로 에이전트의 첫 지시 인자로 준다.
    spec = {"cwd": str(CFG.root), "agent": {"kind": a.kind, "args": [*extra, prompt]}}
    meta = load_meta(tdir) or {"issues": [], "issue_skipped": False}
    ws = ovis_task_ws(meta)
    if ws:
        out = ovis("workspaces.create_tab", workspaceId=ws, label=a.label or a.kind, **spec)
    else:
        label = herdr_task_label(a.task)
        if any(w.get("label") == label for w in ovis("workspaces.list")):
            raise Fail(f"이 작업에 적히지 않은 Ovis 워크스페이스 '{label}' 가 이미 있습니다. 확인해 닫거나 이름을 바꾼 뒤 다시 하세요")
        out = ovis("workspaces.create", label=label, **spec)
        ws = meta[OVIS_WS] = out["workspace_id"]
        save_meta(tdir, meta)
    pane = out.get("pane_id", "")
    if not out.get("agent_started"):
        raise Fail(f"Ovis 탭({ws}, {pane})은 만들었지만 {a.kind} 를 띄우지 못했습니다: {out.get('error')}")
    ovis_group(ws, tdir)
    end, status = time.monotonic() + AGENT_START_WAIT, ""
    while True:
        status = next((s.get("status", "") for s in ovis("sessions.list") if s.get("paneId") == pane), "")
        if status not in ("", "idle", "unknown"):
            break
        if time.monotonic() >= end:
            raise Fail(f"{a.kind} 를 띄웠지만(pane {pane}) 일을 시작했는지 확인하지 못했습니다(상태: {status or '없음'}). 그 탭을 확인하세요")
        time.sleep(1)
    info(f"· Ovis: {a.kind} 띄움 — 워크스페이스 {ws}, pane {pane}, 상태 {status}")


def cmd_list(a: argparse.Namespace) -> None:
    found = False
    dirs = sorted(p for p in CFG.wt_dir.iterdir() if p.is_dir()) if CFG.wt_dir.is_dir() else []
    for d in (p for p in dirs if not any(fnmatch.fnmatchcase(p.name, pat) for pat in CFG.reserved)):
        found = True
        meta = load_meta(d)
        issues = ", ".join(meta["issues"]) if meta and meta["issues"] else ""
        info(d.name + (f"  [{issues}]" if issues else ""))
        for r in task_repos(d):
            branch = git(r, "rev-parse", "--abbrev-ref", "HEAD", check=False) or "?"
            dirty = len(git(r, "status", "--porcelain").splitlines())
            info(f"  {r.name:<28} {branch:<40} {'변경 ' + str(dirty) if dirty else ''}")
    if not found:
        info("작업 폴더가 없습니다")


# ---------- PR 본문 ----------

def parse_sections(text: str) -> tuple[str, list[tuple[str, list[str]]]]:
    """'# 제목' 한 줄과 '## 이름' 섹션들로 나눈다."""
    title, sections, cur = "", [], None
    for line in text.splitlines():
        if line.startswith("# ") and not title and cur is None:
            title = line[2:].strip()
        elif line.startswith("## "):
            cur = (line[3:].strip(), [])
            sections.append(cur)
        elif cur is not None:
            cur[1].append(line)
    return title, sections


def render_sections(title: str, sections: list[tuple[str, list[str]]]) -> str:
    out = [f"# {title}", ""]
    for name, lines in sections:
        body = "\n".join(lines).strip("\n")
        out += [f"## {name}", body, ""]
    return "\n".join(out).rstrip() + "\n"


ROW_RE = re.compile(r"^\|\s*`([^`]+)`\s*\|[^|]*\|(.*)\|\s*$")


def diff_files(repo: Path, mb: str) -> list[tuple[str, str]]:
    """기준 분기점부터 HEAD 까지 바뀐 파일과 +/−. 이름 바꿈은 지운 파일·새 파일 둘로 본다."""
    rows = []
    for line in git(repo, "diff", "--numstat", "--no-renames", f"{mb}..HEAD").splitlines():
        add, delete, path = line.split("\t", 2)
        stat = "binary" if add == "-" else f"+{add} −{delete}"
        rows.append((path, stat))
    return rows


def files_table(files: list[tuple[str, str]], known: dict[str, str]) -> list[str]:
    lines = ["| 파일 | +/- | 무엇을 · 왜 |", "|---|---|---|"]
    for path, stat in files:
        lines.append(f"| `{path}` | {stat} | {known.get(path, PLACEHOLDER)} |")
    return lines


def skeleton(files: list[tuple[str, str]]) -> str:
    sections = [
        ("요청", [f"- {PLACEHOLDER} 사람이 시킨 것 1~3줄"]),
        ("요청 밖 변경", [f"- {PLACEHOLDER} 시키지 않았는데 바뀐 것. 없으면 \"없음\""]),
        ("DB 변경", [f"- {PLACEHOLDER} 테이블·컬럼·인덱스 `기존 → 변경`, 돌릴 SQL(본문에 그대로 + 파일 경로), 기존 데이터 영향, 적용 순서(배포 전/후). 없으면 \"없음\""]),
        ("주의해서 볼 곳", [f"- {PLACEHOLDER} API 형식·설정·권한·외부 호출·삭제된 코드. 없으면 \"없음\""]),
        ("데이터 흐름", [f"{PLACEHOLDER} 호출 경로·데이터·저장 위치가 바뀌면 mermaid 시퀀스 + 구간별 기존/변경 표. 아니면 \"변경 없음\""]),
        (FILES_SECTION, files_table(files, {})),
        ("확인", [f"- 함: {PLACEHOLDER}", f"- 못 함: {PLACEHOLDER}"]),
    ]
    return render_sections(f"{PLACEHOLDER} PR 제목", sections)


def refresh_files(text: str, files: list[tuple[str, str]]) -> str:
    """파일별 변경 표를 지금 diff 로 다시 만들되, 이미 쓴 설명은 살린다."""
    title, sections = parse_sections(text)
    known = {}
    for name, lines in sections:
        if name == FILES_SECTION:
            for line in lines:
                m = ROW_RE.match(line)
                if m:
                    known[m.group(1)] = m.group(2).strip()
    new_sections = [(n, files_table(files, known) if n == FILES_SECTION else l) for n, l in sections]
    if not any(n == FILES_SECTION for n, _ in sections):
        new_sections.append((FILES_SECTION, files_table(files, known)))
    # 양식에 칸이 새로 생기면(예: DB 변경) 예전 본문에도 빈 칸을 제자리에 넣는다
    blank = dict(parse_sections(skeleton([]))[1])
    for i, need in enumerate(REQUIRED_SECTIONS):
        if need in (n for n, _ in new_sections):
            continue
        before = [n for n in REQUIRED_SECTIONS[:i] if n in (m for m, _ in new_sections)]
        at = next(j for j, (n, _) in enumerate(new_sections) if n == before[-1]) + 1 if before else 0
        new_sections.insert(at, (need, blank[need]))
    return render_sections(title, new_sections)


def validate_body(text: str, files: list[tuple[str, str]]) -> list[str]:
    errors = []
    title, sections = parse_sections(text)
    names = [n for n, _ in sections]
    if not title or PLACEHOLDER in title:
        errors.append("'# 제목' 줄이 없거나 TODO 가 남음")
    for need in REQUIRED_SECTIONS:
        if need not in names:
            errors.append(f"'## {need}' 칸이 없음")
        elif not "\n".join(dict(sections)[need]).strip():
            errors.append(f"'## {need}' 칸이 비어 있음")
    if PLACEHOLDER in text:
        errors.append("TODO 가 남아 있음")
    listed = set()
    for line in dict(sections).get(FILES_SECTION, []):
        m = ROW_RE.match(line)
        if m:
            listed.add(m.group(1))
    changed = {p for p, _ in files}
    for p in sorted(changed - listed):
        errors.append(f"파일별 변경 표에 없는 파일: {p}")
    for p in sorted(listed - changed):
        errors.append(f"표에는 있는데 바뀌지 않은 파일: {p} (--prepare 로 표를 다시 만드세요)")
    return errors


def with_generated(text: str, commits: list[str], related: list[str], issues: list[str]) -> str:
    title, sections = parse_sections(text)
    sections = [(n, l) for n, l in sections if n not in ("이슈", "커밋", "관련 PR")]
    if issues:
        sections.insert(0, ("이슈", issues))
    idx = next((i for i, (n, _) in enumerate(sections) if n == FILES_SECTION), len(sections))
    sections.insert(idx, ("커밋", [f"- {c}" for c in commits]))
    if related:
        sections.append(("관련 PR", [f"- {r}" for r in related]))
    return render_sections(title, sections)


# ---------- status / pr ----------

def repo_ctx(r: Path, tdir: Path, fetch: bool = True) -> dict:
    base = (load_meta(tdir) or {}).get("bases", {}).get(r.name) or base_of(r.name)
    if fetch:
        fetch_base(r, base)
    branch = git(r, "rev-parse", "--abbrev-ref", "HEAD")
    mb = git(r, "merge-base", "HEAD", f"origin/{base}")
    behind, ahead = git(r, "rev-list", "--left-right", "--count", f"origin/{base}...HEAD").split()
    prs = gh_json(r, "pr", "list", "--head", branch, "--state", "all", "--limit", "10",
                  "--json", "number,state,url,baseRefName,mergeable") or []
    open_pr = next((p for p in prs if p["state"] == "OPEN"), None)
    return {
        "repo": r, "name": r.name, "base": base, "branch": branch, "mb": mb,
        "ahead": int(ahead), "behind": int(behind),
        "dirty": git(r, "status", "--porcelain").splitlines(),
        "remote": remote_sha(r, branch), "prs": prs, "open_pr": open_pr,
        "body": tdir / ".pr" / f"{r.name}.md",
    }


def body_state(ctx: dict, files: list[tuple[str, str]]) -> str:
    if not ctx["body"].exists():
        return "본문 없음"
    errs = validate_body(ctx["body"].read_text(encoding="utf-8"), files)
    return "본문 준비됨" if not errs else f"본문 미완성 {len(errs)}건"


def cmd_status(a: argparse.Namespace) -> None:
    tdir = task_dir(a.task)
    lines = issue_lines(load_meta(tdir))
    if lines:
        info("이슈: " + " ".join(l[2:] for l in lines))
    for r in task_repos(tdir):
        c = repo_ctx(r, tdir)
        pr = c["open_pr"] or (c["prs"][0] if c["prs"] else None)
        pr_txt = f"PR #{pr['number']} {pr['state']}" + (f" {pr['mergeable']}" if pr["state"] == "OPEN" else "") if pr else "PR 없음"
        files = diff_files(r, c["mb"])
        info(f"{c['name']:<26} {c['branch']} (← {c['base']}) 앞섬 {c['ahead']} · 뒤처짐 {c['behind']}"
             f" / 미커밋 {len(c['dirty'])} / {pr_txt} / {body_state(c, files)}")


def push(c: dict, rebased: bool) -> str:
    r, branch, remote = c["repo"], c["branch"], c["remote"]
    head = git(r, "rev-parse", "HEAD")
    if remote == head:
        return "push 할 것 없음"
    if not remote or git_ok(r, "merge-base", "--is-ancestor", remote, "HEAD"):
        git(r, "push", "--quiet", "origin", f"HEAD:refs/heads/{branch}")
        return "push"
    if not rebased:
        raise Fail(f"{c['name']}: 로컬 브랜치가 원격 {branch} 와 갈라졌습니다. 충돌 때문에 rebase 했다면 --rebased 를 붙이세요")
    git(r, "push", "--quiet", f"--force-with-lease=refs/heads/{branch}:{remote}", "origin", f"HEAD:refs/heads/{branch}")
    return "push(--force-with-lease, rebase 후)"


def squash(c: dict, title: str, body_text: str) -> None:
    """첫 PR 전에 작업 브랜치 커밋을 하나로 합친다. 커밋들의 Co-Authored-By 는 모아 남긴다."""
    r, mb = c["repo"], c["mb"]
    if c["ahead"] <= 1:
        return
    trailers = []
    for line in git(r, "log", "--format=%(trailers:key=Co-Authored-By)", f"{mb}..HEAD").splitlines():
        if line.strip() and line.strip() not in trailers:
            trailers.append(line.strip())
    _, sections = parse_sections(body_text)
    request = "\n".join(dict(sections).get("요청", [])).strip()
    message = title + ("\n\n" + request if request else "") + ("\n\n" + "\n".join(trailers) if trailers else "")
    git(r, "reset", "--soft", mb)
    run(["git", "-C", str(r), "commit", "--quiet", "-F", "-"], input=message)


def cmd_pr(a: argparse.Namespace) -> None:
    tdir = task_dir(a.task)
    (tdir / ".pr").mkdir(exist_ok=True)
    ctxs = []
    for r in task_repos(tdir):
        if a.repo and r.name not in a.repo:
            continue
        c = repo_ctx(r, tdir)
        if c["ahead"] == 0 and not c["open_pr"]:
            info(f"· {c['name']}: 기준 브랜치와 차이 없음 — 건너뜀")
            continue
        if c["dirty"]:
            raise Fail(f"{c['name']}: 커밋 안 된 변경이 있습니다. 작업에 속한 것만 커밋한 뒤 다시 실행하세요\n  " + "\n  ".join(c["dirty"]))
        if c["open_pr"] and c["open_pr"]["baseRefName"] != c["base"]:
            raise Fail(f"{c['name']}: 열린 PR #{c['open_pr']['number']} 의 기준이 {c['open_pr']['baseRefName']} 인데 설정은 {c['base']} 입니다")
        ctxs.append(c)
    if not ctxs:
        info("PR 로 올릴 레포가 없습니다")
        return

    if a.prepare:
        for c in ctxs:
            files = diff_files(c["repo"], c["mb"])
            body = c["body"]
            body.write_text(refresh_files(body.read_text(encoding="utf-8"), files) if body.exists() else skeleton(files), encoding="utf-8")
            mode = f"PR #{c['open_pr']['number']} 갱신(새 커밋 그대로 push)" if c["open_pr"] else "새 PR(커밋을 하나로 합침)"
            info(f"== {c['name']}  {c['branch']} → {c['base']}  {mode}")
            for line in git(c["repo"], "log", "--format=%h %s", f"{c['mb']}..HEAD").splitlines():
                info(f"  {line}")
            info(f"  파일 {len(files)}개, 본문: {body}")
            for e in validate_body(body.read_text(encoding="utf-8"), files):
                info(f"  - {e}")
        info()
        info("본문의 TODO 를 모두 채운 뒤: ./task.sh pr " + a.task)
        return

    # 1단계: 모든 레포 본문을 검사하고, 하나라도 문제면 아무것도 올리지 않는다
    problems = []
    for c in ctxs:
        if not c["body"].exists():
            problems.append(f"{c['name']}: 본문이 없습니다 (./task.sh pr {a.task} --prepare)")
            continue
        for e in validate_body(c["body"].read_text(encoding="utf-8"), diff_files(c["repo"], c["mb"])):
            problems.append(f"{c['name']}: {e}")
    if problems:
        raise Fail("PR 본문을 고쳐야 합니다:\n  " + "\n  ".join(problems))

    # 2단계: 커밋 정리 → push → PR 생성/갱신
    meta = load_meta(tdir)
    issues = issue_lines(meta)
    ids = meta["issues"] if meta else []
    for c in ctxs:
        text = c["body"].read_text(encoding="utf-8")
        title, _ = parse_sections(text)
        title = with_issue_ids(title, ids)
        r = c["repo"]
        if not c["open_pr"] and not c["remote"]:
            squash(c, title, text)
        tagged = tag_unpushed_commits(c, ids)
        if tagged:
            info(f"· {c['name']}: 커밋 {tagged}개 첫 줄에 이슈 ID 를 붙임")
        how = push(c, a.rebased)
        mb = git(r, "merge-base", "HEAD", f"origin/{c['base']}")
        commits = git(r, "log", "--reverse", "--format=%s", f"{mb}..HEAD").splitlines()
        c["final"] = with_generated(text, commits, [], issues)
        body_only = c["final"].split("\n", 1)[1].lstrip("\n")
        if c["open_pr"]:
            run(["gh", "pr", "edit", str(c["open_pr"]["number"]), "--title", title, "--body-file", "-"], cwd=r, input=body_only)
            c["url"] = c["open_pr"]["url"]
            info(f"· {c['name']}: {how}, PR 갱신 {c['url']}")
        else:
            out = run(["gh", "pr", "create", "--base", c["base"], "--head", c["branch"], "--title", title, "--body-file", "-"],
                      cwd=r, input=body_only).stdout.strip()
            c["url"] = out.splitlines()[-1] if out else ""
            info(f"· {c['name']}: {how}, PR 생성 {c['url']}")

    # 3단계: 같은 작업의 다른 레포 PR 을 서로 링크한다
    all_prs = {}
    for r in task_repos(tdir):
        for c in ctxs:
            if c["repo"] == r:
                all_prs[r.name] = c["url"]
                break
        else:
            branch = git(r, "rev-parse", "--abbrev-ref", "HEAD")
            prs = gh_json(r, "pr", "list", "--head", branch, "--state", "open", "--json", "url") or []
            if prs:
                all_prs[r.name] = prs[0]["url"]
    if len(all_prs) > 1:
        for c in ctxs:
            related = [f"{name}: {url}" for name, url in all_prs.items() if name != c["name"]]
            title, _ = parse_sections(c["final"])
            mb = git(c["repo"], "merge-base", "HEAD", f"origin/{c['base']}")
            commits = git(c["repo"], "log", "--reverse", "--format=%s", f"{mb}..HEAD").splitlines()
            final = with_generated(c["body"].read_text(encoding="utf-8"), commits, related, issues)
            run(["gh", "pr", "edit", c["url"], "--body-file", "-"], cwd=c["repo"], input=final.split("\n", 1)[1].lstrip("\n"))
        info(f"· 관련 PR 링크를 {len(ctxs)}개 PR 에 넣음")


# ---------- done ----------

# ---------- run / track: 작업에서 띄운 것 목록 ----------
#
# .task.json 의 launched 에 적는다. done 이 이 목록대로 끄고 지운다.
#   {"kind": "proc", "pid": 1234, "started": "<ps lstart>", "group": true, "cmd": "...", "log": "..."}
#   {"kind": "path", "path": "/abs/path"}
#   {"kind": "cleanup", "cmd": "docker rm -f x", "cwd": "/abs/dir"}

LAUNCHED = "launched"
SELF_CLOSE_DELAY = 1  # 정리 출력을 남긴 뒤 자기 워크스페이스를 닫기까지 기다리는 초.


def proc_started(pid: int) -> str:
    """프로세스 시작 시각(없으면 ""). 같은 pid 가 다른 프로세스에 다시 쓰였는지 가린다."""
    # 실행 환경마다 언어·시간대가 달라도 같은 값이 나오게 고정한다.
    return run(["env", "LC_ALL=C", "TZ=UTC", "ps", "-o", "lstart=", "-p", str(pid)], check=False).stdout.strip()


def proc_table() -> list[tuple[int, int, int, str, str]]:
    """(pid, ppid, pgid, 상태, 명령) 목록."""
    rows = []
    for line in run(["ps", "-A", "-ww", "-o", "pid=,ppid=,pgid=,stat=,args="], check=False).stdout.splitlines():
        parts = line.split(None, 4)
        if len(parts) >= 4 and parts[0].isdigit():
            rows.append((int(parts[0]), int(parts[1]), int(parts[2]), parts[3], parts[4] if len(parts) > 4 else ""))
    return rows


def self_and_ancestors(rows: list[tuple]) -> set[int]:
    """done 자신과 그것을 부른 셸·에이전트. 이것들은 끄지 않는다."""
    parent = {r[0]: r[1] for r in rows}
    pid, seen = os.getpid(), set()
    while pid > 1 and pid not in seen:
        seen.add(pid)
        pid = parent.get(pid, 0)
    return seen


def proc_tree(pid: int, group: bool, rows: list[tuple]) -> set[int]:
    """그 프로세스와 자식·손자(group 이면 같은 프로세스 그룹 전부)."""
    found = {pid} | ({r[0] for r in rows if r[2] == pid} if group else set())
    while True:
        more = {r[0] for r in rows if r[1] in found} - found
        if not more:
            return found
        found |= more


def alive(pids: set[int]) -> set[int]:
    return {r[0] for r in proc_table() if r[0] in pids and not r[3].startswith("Z")}


def stop_procs(pids: set[int]) -> set[int]:
    """TERM 을 보내고 잠시 기다린 뒤 남은 것은 KILL. 그래도 남은 pid 를 돌려준다."""
    for sig, wait in ((signal.SIGTERM, 5.0), (signal.SIGKILL, 2.0)):
        for p in alive(pids):
            try:
                os.kill(p, sig)
            except (ProcessLookupError, PermissionError):
                pass
        end = time.monotonic() + wait
        while alive(pids) and time.monotonic() < end:
            time.sleep(0.1)
        if not alive(pids):
            return set()
    return alive(pids)


def procs_in(tdir: Path, skip: set[int], rows: list[tuple]) -> list[str]:
    """명령에 작업 폴더 경로가 있거나, 작업 폴더 안에서 실행 중인(cwd) 프로세스."""
    real = str(tdir.resolve())
    found = []
    for pid, _, _, stat, args in rows:
        if pid in skip or stat.startswith("Z") or "task.py" in args or "task.sh" in args:
            continue
        try:
            cwd = os.readlink(f"/proc/{pid}/cwd")  # Linux. 없는 OS 에서는 명령 경로로만 본다.
        except OSError:
            cwd = ""
        if f"{tdir}/" in args or f"{real}/" in args or cwd == real or cwd.startswith(real + "/"):
            found.append(f"{pid} {args}")
    return found


def add_launched(tdir: Path, entry: dict) -> bool:
    meta = load_meta(tdir) or {"issues": [], "issue_skipped": False}
    items = meta.setdefault(LAUNCHED, [])
    if entry in items:
        return False
    items.append(entry)
    save_meta(tdir, meta)
    return True


def drop_launched(tdir: Path, entry: dict) -> None:
    meta = load_meta(tdir) or {}
    meta[LAUNCHED] = [e for e in meta.get(LAUNCHED, []) if e != entry]
    save_meta(tdir, meta)


def cmd_run(a: argparse.Namespace) -> None:
    tdir = task_dir(a.task)
    cmd = a.command
    if not cmd:
        raise Fail("띄울 명령이 없습니다: task.sh run <작업> [--name <이름>] -- <명령...>")
    name = re.sub(r"[^\w.-]", "_", a.name or Path(cmd[0]).name)
    log = tdir / ".run" / f"{name}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with open(log, "ab") as out:
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                    start_new_session=True)
        except OSError as e:
            raise Fail(f"띄우지 못했습니다: {' '.join(cmd)}\n{e}")
    add_launched(tdir, {"kind": "proc", "pid": proc.pid, "started": proc_started(proc.pid), "group": True,
                        "cmd": " ".join(cmd), "log": str(log)})
    info(f"· 띄움: pid {proc.pid} ({' '.join(cmd)}) · 로그 {log}")
    info(f"  done 때 끕니다. 먼저 끄려면 kill -- -{proc.pid}")


def check_track_path(tdir: Path, raw: str) -> Path | None:
    p = Path(raw).expanduser().resolve()
    if not p.exists():
        raise Fail(f"없는 경로입니다: {p}")
    if p.is_relative_to(tdir.resolve()):
        info(f"· {p}: 작업 폴더 안이라 적지 않아도 done 때 지워집니다")
        return None
    root, home = CFG.root.resolve(), Path.home().resolve()
    if root.is_relative_to(p) or home.is_relative_to(p) or \
            any(p.is_relative_to(r) for r in root.iterdir() if (r / ".git").exists()):
        raise Fail(f"이 경로는 done 때 지울 목록에 넣지 않습니다(프로젝트·홈 폴더 또는 원본 레포): {p}")
    return p


def cmd_track(a: argparse.Namespace) -> None:
    tdir = task_dir(a.task)
    if not (a.pid or a.path or a.cleanup):
        raise Fail("더할 것이 없습니다: --pid <pid> / --path <경로> / --cleanup '<명령>'")
    entries = []
    for pid in a.pid or []:
        started = proc_started(pid)
        if not started:
            raise Fail(f"없는 프로세스입니다: {pid}")
        try:
            group = os.getpgid(pid) == pid  # 그룹 대장일 때만 그룹째 끈다(부른 셸의 그룹을 끄지 않게)
        except OSError:
            group = False
        cmd = run(["ps", "-ww", "-o", "args=", "-p", str(pid)], check=False).stdout.strip()
        entries.append(({"kind": "proc", "pid": pid, "started": started, "group": group, "cmd": cmd}, f"프로세스 {pid} ({cmd})"))
    for raw in a.path or []:
        p = check_track_path(tdir, raw)
        if p:
            entries.append(({"kind": "path", "path": str(p)}, f"경로 {p}"))
    for c in a.cleanup or []:
        entries.append(({"kind": "cleanup", "cmd": c, "cwd": os.getcwd()}, f"정리 명령 {c}"))
    for entry, label in entries:
        info(f"· 목록에 더함: {label}" if add_launched(tdir, entry) else f"· 이미 목록에 있음: {label}")


def clean_launched(tdir: Path) -> None:
    """launched 목록대로 프로세스를 끄고, 목록에 없는 프로세스가 남았으면 멈추고, 정리 명령·경로를 처리한다.
    처리한 항목은 바로 목록에서 빼므로 중간에 멈춘 뒤 다시 실행해도 이어서 한다."""
    items = (load_meta(tdir) or {}).get(LAUNCHED, [])
    rows = proc_table()
    mine = self_and_ancestors(rows)
    for e in [e for e in items if e["kind"] == "proc"]:
        if e.get("started") and proc_started(e["pid"]) == e["started"]:
            left = stop_procs(proc_tree(e["pid"], e.get("group", False), rows) - mine)
            if left:
                raise Fail(f"프로세스를 끄지 못했습니다: {sorted(left)} ({e['cmd']})")
            info(f"· 프로세스 {e['pid']} 끔 ({e['cmd']})")
        drop_launched(tdir, e)

    stray = procs_in(tdir, mine, proc_table())
    if stray:
        raise Fail("작업 목록에 없는 프로세스가 이 작업 폴더에서 돕니다. 무엇인지 확인하고 끈 뒤 다시 정리하세요"
                   "(작업에서 띄우는 것은 task.sh run 으로 띄우거나 task.sh track 으로 적습니다):\n" + "\n".join(stray))

    for e in [e for e in items if e["kind"] == "cleanup"]:
        cwd = e.get("cwd") if e.get("cwd") and Path(e["cwd"]).is_dir() else str(CFG.root)
        proc = subprocess.run(e["cmd"], shell=True, cwd=cwd, text=True, capture_output=True)
        if proc.returncode != 0:
            raise Fail(f"정리 명령이 실패했습니다: {e['cmd']}\n{(proc.stderr or proc.stdout).strip()}")
        info(f"· 정리 명령 실행: {e['cmd']}")
        drop_launched(tdir, e)
    for e in [e for e in items if e["kind"] == "path"]:
        p = Path(e["path"])
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p)
        elif p.exists() or p.is_symlink():
            p.unlink()
        info(f"· {p} 지움")
        drop_launched(tdir, e)


def remote_branch_plan(r: Path, branch: str) -> tuple[str, str, str] | None:
    """원격 작업 브랜치를 지울지 정한다. 없으면 None, 아니면 (할 일, 원격 끝 커밋, 사유).
    이 브랜치로 올라온 가장 최근 PR 이 머지됐고, 원격 끝이 그 PR 의 마지막 커밋과 같을 때만 지운다.
    조회가 실패하면 멈춘다(아무것도 지우기 전)."""
    try:
        tip = remote_sha(r, branch)
        if not tip:
            return None
        prs = gh_json(r, "pr", "list", "--head", branch, "--state", "all", "--limit", "100",
                      "--json", "number,state,headRefOid") or []
    except Fail as e:
        raise Fail(f"{r.name}: 원격 브랜치 {branch} 를 지울지 확인하지 못했습니다\n{e}") from None
    if not prs:
        return ("keep", tip, "PR 없음")
    pr = max(prs, key=lambda p: p["number"])
    n = f"PR #{pr['number']}"
    if pr["state"] == "OPEN":
        return ("open", tip, f"{n} 열려 있음")
    if pr["state"] != "MERGED":
        return ("keep", tip, f"{n} 머지 안 되고 닫힘")
    if pr["headRefOid"] != tip:
        return ("keep", tip, f"{n} 머지 뒤 새 커밋이 올라옴")
    return ("delete", tip, f"{n} 머지됨")


def unsaved_commits(r: Path, branch: str) -> int:
    """원격에도 없고 머지된 PR 에도 들어 있지 않은 커밋 수. 머지 뒤 새로 만든 커밋도 센다."""
    def count(*known: str) -> int:
        return int(git(r, "rev-list", "--count", "HEAD", "--not", "--remotes", *known))

    if not count():
        return 0
    heads = []
    for pr in gh_json(r, "pr", "list", "--head", branch, "--state", "merged", "--limit", "100",
                      "--json", "number,headRefOid") or []:
        oid = pr["headRefOid"]
        if not git_ok(r, "cat-file", "-e", f"{oid}^{{commit}}"):
            # 다른 곳에서 PR 에 커밋을 더했으면 마지막 커밋이 로컬에 없다.
            git_ok(r, "fetch", "--quiet", "origin", f"refs/pull/{pr['number']}/head")
        if git_ok(r, "cat-file", "-e", f"{oid}^{{commit}}"):
            heads.append(oid)
    return count(*heads)


def delete_remote_branch(r: Path, branch: str, tip: str) -> None:
    """원격 끝이 tip 일 때만 지운다(그사이 push 된 커밋은 지우지 않음). 실패하면 멈춘다."""
    try:
        git(r, "push", "--quiet", f"--force-with-lease=refs/heads/{branch}:{tip}", "origin", f":refs/heads/{branch}")
    except Fail as e:
        raise Fail(f"{r.name}: 원격 브랜치 {branch} 를 지우지 못했습니다. 원인을 해결하거나 GitHub 에서 지운 뒤 다시 정리하세요\n{e}") from None


def cmd_done(a: argparse.Namespace) -> None:
    tdir = task_dir(a.task)
    os.chdir(CFG.root)
    meta = load_meta(tdir) or {}
    issue_ids = meta.get("issues", [])

    plan = []
    for r in task_repos(tdir):
        branch = git(r, "rev-parse", "--abbrev-ref", "HEAD")
        if git(r, "status", "--porcelain"):
            raise Fail(f"{r.name}: 커밋 안 된 변경이 있습니다")
        unsaved = 0 if a.force else unsaved_commits(r, branch)
        if unsaved:
            raise Fail(f"{r.name}: 원격에도 머지된 PR 에도 없는 커밋 {unsaved}개 ({branch}). push 하거나, 버리려면 --force")
        rp = remote_branch_plan(r, branch)
        if rp and rp[0] == "open" and not a.force:
            raise Fail(f"{r.name}: {rp[2]} ({branch}). 머지하거나 닫은 뒤 다시 정리하세요. PR 을 둔 채 로컬만 지우려면 --force")
        plan.append((r, branch, rp))

    # 원격 브랜치는 로컬 정리 전에 지운다. 실패하면 아무것도 끄거나 지우지 않은 채 멈춘다.
    kept = []
    for r, branch, rp in plan:
        if not rp:
            continue
        what, tip, why = rp
        if what == "delete":
            delete_remote_branch(r, branch, tip)
            info(f"· {r.name}: 원격 브랜치 {branch} 지움 ({why})")
        else:
            kept.append(r.name)
            info(f"· {r.name}: 원격 브랜치 {branch} 남김 — {why}")

    clean_launched(tdir)

    for r, branch, _ in plan:
        main = CFG.root / r.name
        # 서브모듈이 있는 worktree 는 git 이 --force 없이 지우지 않는다. 미커밋 변경이 없는 건 위에서 확인했다.
        force = ["--force"] if (r / ".gitmodules").exists() else []
        git(main, "worktree", "remove", *force, str(r))
        git(main, "branch", "-D", branch)
        info(f"· {r.name}: worktree·로컬 브랜치 {branch} 지움")
    shutil.rmtree(tdir)
    info(f"· 폴더 {tdir} 지움")

    tool = "Ovis" if meta.get(OVIS_WS) else "herdr"
    try:
        ws = ovis_task_ws(meta) if meta.get(OVIS_WS) else herdr_task_ws(a.task)
        here = (ovis_here() if in_ovis() else "") if tool == "Ovis" else os.environ.get("HERDR_WORKSPACE_ID")
    except Fail as e:
        raise Fail(f"로컬 정리는 끝났습니다. Ovis 작업 워크스페이스({meta[OVIS_WS]})와 이슈 상태({', '.join(issue_ids) or '없음'})는 "
                   f"처리하지 못했습니다. 직접 확인하세요\n{e}") from None
    if kept:
        if ws:
            info(f"· {tool}: 남긴 원격 브랜치가 있어({', '.join(kept)}) 작업 워크스페이스({ws})는 닫지 않았습니다. 확인한 뒤 닫으세요")
        return

    try:
        update_youtrack_done_state(issue_ids)
    except Fail as e:
        message = f"로컬 정리는 끝났습니다. YouTrack 상태 변경 결과를 확인하세요 ({', '.join(issue_ids)})."
        if ws:
            message += f" 작업 워크스페이스({ws})에서 오류를 확인한 뒤 닫으세요."
        raise Fail(f"{message}\n{e}") from None

    if ws:
        closing_self = ws == here
        if closing_self:
            info(f"· {tool}: 정리를 마쳐 {SELF_CLOSE_DELAY}초 뒤 이 워크스페이스({ws})를 닫습니다")
            # 명령 종료와 함께 백그라운드 작업을 정리하는 실행기에서도 닫기 요청을 보낸다.
            time.sleep(SELF_CLOSE_DELAY)
        try:
            if tool == "Ovis":
                ovis("workspaces.close", workspaceId=ws)
            else:
                run(["herdr", "workspace", "close", ws])
        except Fail as e:
            raise Fail(f"로컬 정리는 끝났습니다. {tool} 작업 워크스페이스({ws}) 닫기 실패\n{e}") from None
        if not closing_self:
            info(f"· {tool}: 작업 '{a.task}' 워크스페이스({ws}) 닫음")


# ---------- main ----------

USAGE = """\
(프로젝트 루트의 task.sh 또는 python3 <common-skills>/scripts/task.py 로 실행. 설정은 루트의 .task.toml)
./task.sh new    <작업> [레포...] [--issue <ID>...|--no-issue|--create-issue] [--base <브랜치>] [--branch <브랜치>]
                 [--issue-title <제목>] [--issue-description-file <UTF-8 파일>] [--issue-field-values-file <JSON 파일>]
                 새 작업에는 --issue, --no-issue, --create-issue 중 하나를 지정
./task.sh youtrack settings                           개인 설정 조회 (없으면 null)
./task.sh youtrack fields [--ask]                     프로젝트 필드와 현재 선택지 조회
./task.sh youtrack configure --fields-file <JSON 파일>  프로젝트의 개인 설정 저장
./task.sh list
./task.sh status <작업>
./task.sh pr     <작업> --prepare [--repo <레포>...]   본문 틀 만들기/파일 표 갱신
./task.sh pr     <작업> [--repo <레포>...] [--rebased] 검사 → (첫 PR 이면 커밋 합침) → push → PR 생성/갱신
./task.sh run    <작업> [--name <이름>] -- <명령...>  백그라운드로 띄우고 작업 목록에 적기(done 때 끔)
./task.sh track  <작업> [--pid <pid>] [--path <경로>] [--cleanup '<명령>']  이미 띄운·만든 것을 목록에 더하기
./task.sh agent  <작업> claude|codex --prompt <지시> [--label <탭 이름>] [-- <에이전트 인자...>]
                 Ovis 안에서 작업 워크스페이스에 에이전트 띄우기(인자를 안 주면 .task.toml [herdr] <종류>_args)
./task.sh done   <작업> [--force]

예:
  ./task.sh new login-device api web --issue PROJ-123
  ./task.sh pr login-device --prepare   # 본문 TODO 채우기
  ./task.sh pr login-device
  ./task.sh run login-device --name web -- npm run dev
  ./task.sh done login-device
"""


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="task.sh", usage=USAGE, add_help=True)
    sub = p.add_subparsers(dest="cmd")
    s = sub.add_parser("new"); s.add_argument("task"); s.add_argument("repos", nargs="*")
    issue = s.add_mutually_exclusive_group()
    issue.add_argument("--issue", action="append", metavar="ID", help="기존 이슈 연결 (여러 개면 반복)")
    issue.add_argument("--no-issue", action="store_true", help="이슈 없이 진행")
    issue.add_argument("--create-issue", action="store_true", help="새 작업에 YouTrack 이슈 생성")
    s.add_argument("--issue-title", help="자동 생성할 YouTrack 이슈 제목 (기본값은 작업 이름)")
    s.add_argument("--issue-description-file", type=Path, help="자동 생성할 YouTrack 이슈 설명을 담은 UTF-8 파일")
    s.add_argument("--issue-field-values-file", type=Path, help="매번 질문으로 설정한 필드의 이번 답변을 담은 JSON 파일")
    s.add_argument("--base"); s.add_argument("--branch"); s.set_defaults(fn=cmd_new)
    s = sub.add_parser("youtrack", help="YouTrack 프로젝트 필드와 개인 설정")
    youtrack = s.add_subparsers(dest="youtrack_cmd", required=True)
    youtrack.add_parser("settings").set_defaults(fn=cmd_youtrack)
    s = youtrack.add_parser("fields")
    s.add_argument("--ask", action="store_true", help="매번 질문으로 설정한 필드만 조회")
    s.set_defaults(fn=cmd_youtrack)
    s = youtrack.add_parser("configure")
    s.add_argument("--fields-file", type=Path, required=True, help="저장할 전체 개인 설정을 담은 JSON 파일")
    s.set_defaults(fn=cmd_youtrack)
    s = sub.add_parser("list"); s.set_defaults(fn=cmd_list)
    s = sub.add_parser("status"); s.add_argument("task"); s.set_defaults(fn=cmd_status)
    s = sub.add_parser("pr"); s.add_argument("task"); s.add_argument("--prepare", action="store_true")
    s.add_argument("--repo", action="append"); s.add_argument("--rebased", action="store_true"); s.set_defaults(fn=cmd_pr)
    s = sub.add_parser("agent"); s.add_argument("task"); s.add_argument("kind", choices=["claude", "codex"])
    s.add_argument("--prompt", required=True); s.add_argument("--label"); s.set_defaults(fn=cmd_agent)
    s = sub.add_parser("run"); s.add_argument("task"); s.add_argument("--name"); s.set_defaults(fn=cmd_run)
    s = sub.add_parser("track"); s.add_argument("task"); s.add_argument("--pid", type=int, action="append")
    s.add_argument("--path", action="append"); s.add_argument("--cleanup", action="append"); s.set_defaults(fn=cmd_track)
    s = sub.add_parser("done"); s.add_argument("task"); s.add_argument("--force", action="store_true"); s.set_defaults(fn=cmd_done)
    if argv[:1] == ["_tag-head"]:  # tag_unpushed_commits 의 rebase --exec 전용
        return tag_head_commit()
    command: list[str] = []
    if argv[:1] in (["run"], ["agent"]) and "--" in argv:  # run 의 -- 뒤는 띄울 명령, agent 는 에이전트 인자 그대로
        i = argv.index("--")
        argv, command = argv[:i], argv[i + 1:]
    a = p.parse_args(argv)
    a.command = command
    global CFG
    if not getattr(a, "fn", None):
        print(USAGE)
        return 0
    try:
        CFG = Config(find_root(Path.cwd()))
        a.fn(a)
    except Fail as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
