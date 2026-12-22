from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "task.py"

# CLI는 그대로 실행하고 YouTrack 연결만 로컬 모의 HTTP 서버로 보낸다.
MOCK_YOUTRACK_RUNNER = """\
import sys
from http.client import HTTPConnection
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]).parent))
import task
task.HTTPSConnection = HTTPConnection
sys.exit(task.main(sys.argv[2:]))
"""

# PR 을 파일(JSON)에 기록하는 가짜 gh. task.py 가 쓰는 pr list / create / edit 만 흉내 낸다.
FAKE_GH = textwrap.dedent('''\
    #!/usr/bin/env python3
    import json, os, subprocess, sys
    db = os.environ["FAKE_GH_DB"]
    data = json.load(open(db)) if os.path.exists(db) else {"prs": []}
    repo = os.path.basename(subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True).stdout.strip())
    args = sys.argv[1:]
    body = sys.stdin.read() if "--body-file" in args else None
    def opt(n): return args[args.index(n) + 1] if n in args else None
    if args[:2] == ["pr", "list"]:
        head, state = opt("--head"), (opt("--state") or "open").upper()
        rows = [p for p in data["prs"] if p["repo"] == repo and p["head"] == head and (state == "ALL" or p["state"] == state)]
        print(json.dumps([{"number": p["number"], "state": p["state"], "url": p["url"], "baseRefName": p["base"],
                           "mergeable": "MERGEABLE", "headRefOid": p.get("head_oid", "")} for p in rows]))
    elif args[:2] == ["pr", "create"]:
        n = len(data["prs"]) + 1
        url = f"https://github.com/fake/{repo}/pull/{n}"
        data["prs"].append({"repo": repo, "number": n, "head": opt("--head"), "base": opt("--base"),
                            "title": opt("--title"), "body": body, "state": "OPEN", "url": url})
        print(url)
    elif args[:2] == ["pr", "edit"]:
        for p in data["prs"]:
            if p["url"] == args[2] or (p["repo"] == repo and str(p["number"]) == args[2]):
                if body is not None: p["body"] = body
                if opt("--title"): p["title"] = opt("--title")
    json.dump(data, open(db, "w"), ensure_ascii=False)
''')

# 워크스페이스를 파일(JSON)에 기록하는 가짜 herdr. task.py 가 쓰는 workspace list / create / close 만 흉내 낸다.
FAKE_HERDR = textwrap.dedent('''\
    #!/usr/bin/env python3
    import json, os, sys
    db = os.environ["FAKE_HERDR_DB"]
    data = json.load(open(db))
    args = sys.argv[1:]
    def opt(n): return args[args.index(n) + 1] if n in args else None
    if args[:2] == ["workspace", "list"]:
        print(json.dumps({"result": {"workspaces": data["workspaces"]}}))
    elif args[:2] == ["workspace", "create"]:
        wid = f"w{len(data['workspaces']) + 1}"
        data["workspaces"].append({"workspace_id": wid, "label": opt("--label"), "cwd": opt("--cwd")})
    elif args[:2] == ["workspace", "close"]:
        if os.environ.get("FAKE_HERDR_CLOSE_ERROR"):
            sys.exit("workspace close rejected")
        data["workspaces"] = [w for w in data["workspaces"] if w["workspace_id"] != args[2]]
    json.dump(data, open(db, "w"), ensure_ascii=False)
''')

# 워크스페이스·탭을 파일(JSON)에 기록하는 가짜 ovis. task.py 가 쓰는 sdk call 만 흉내 낸다.
FAKE_OVIS = textwrap.dedent('''\
    #!/usr/bin/env python3
    import json, os, sys
    db = os.environ["FAKE_OVIS_DB"]
    data = json.load(open(db))
    assert sys.argv[1:3] == ["sdk", "call"] and sys.argv[4] == "--input", sys.argv
    tool, arg = sys.argv[3], json.loads(sys.argv[5])
    data["calls"].append([tool, arg])
    def fail(code):
        json.dump(data, open(db, "w"))
        print(json.dumps({"error": {"kind": "x", "code": code}}))
        sys.exit(1)
    if tool in data["fail"]: fail("unreachable")
    def pane(ws):
        pid = f"t{len(data['terminals']) + 1}"
        started = not data.get("no_agent")
        data["terminals"].append({"pane_id": pid, "terminal_id": pid, "workspace_id": ws, "cwd": arg["cwd"]})
        data["sessions"].append({"paneId": pid, "status": "working"})
        out = {"workspace_id": ws, "pane_id": pid, "agent_started": started}
        return out if started else {**out, "error": "agent_missing"}
    if tool == "workspaces.list": out = data["workspaces"]
    elif tool == "terminals.list": out = data["terminals"]
    elif tool == "sessions.list": out = data["sessions"]
    elif tool == "workspaces.create":
        ws = f"ovis-{len(data['calls'])}"
        data["workspaces"].append({"workspace_id": ws, "label": arg["label"]})
        out = pane(ws)
    elif tool == "workspaces.create_tab": out = pane(arg["workspaceId"])
    elif tool == "workspaces.close":
        data["workspaces"] = [w for w in data["workspaces"] if w["workspace_id"] != arg["workspaceId"]]
        out = {"ok": True}
    else: fail("unknown_tool")
    json.dump(data, open(db, "w"), ensure_ascii=False)
    print(json.dumps(out))
''')

# 터미널 라벨만 다루는 가짜 hc(herdr-core). 가짜 ovis 와 같은 파일을 쓴다.
FAKE_HC = textwrap.dedent('''\
    #!/usr/bin/env python3
    import json, os, sys
    db = os.environ["FAKE_OVIS_DB"]
    data = json.load(open(db))
    if data.get("hc_broken"): sys.exit("hc: unknown command")
    t = next(t for t in data["terminals"] if t["terminal_id"] == sys.argv[2])
    labels = t.setdefault("labels", {"herdr.space": t["workspace_id"]})
    if sys.argv[1] == "label":
        key, _, value = sys.argv[3].partition("=")
        labels[key] = value
        json.dump(data, open(db, "w"), ensure_ascii=False)
    print(json.dumps({"address": t["terminal_id"], "labels": labels}))
''')

CONFIG = textwrap.dedent('''\
    worktrees = "worktrees"
    branch_prefix = "dev-feature-"
    default_base = "dev"
    reserved = ["main", "slot-*"]
    [bases]
    other = "dev-feature-food"
    [issue]
    url = "https://example.youtrack.cloud/issue/{id}"
    pattern = "PROJ-[0-9]+"
''')


def body(title: str, rows: list[tuple[str, str]]) -> str:
    table = "\n".join(f"| `{path}` | {stat} | 추가 — 요청 |" for path, stat in rows)
    return textwrap.dedent(f'''\
        # {title}

        ## 요청
        - {title}

        ## 요청 밖 변경
        - 없음

        ## DB 변경
        - 없음

        ## 주의해서 볼 곳
        - 없음

        ## 데이터 흐름
        변경 없음

        ## 파일별 변경
        | 파일 | +/- | 무엇을 · 왜 |
        |---|---|---|
        ''') + table + "\n\n## 확인\n- 함: 테스트\n- 못 함: 없음\n"


class TaskTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.root = self.tmp / "project"
        (self.tmp / "bin").mkdir()
        gh = self.tmp / "bin" / "gh"
        gh.write_text(FAKE_GH)
        gh.chmod(0o755)
        self.env = {**os.environ, "PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}",
                    "FAKE_GH_DB": str(self.tmp / "gh.json"), "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
        for name in ("HERDR_ENV", "HC_TERMINAL_ID", "OVIS_CLI"):  # 테스트를 herdr·Ovis 안에서 돌려도 실제 화면을 건드리지 않게
            self.env.pop(name, None)
        self.root.mkdir()
        (self.root / ".task.toml").write_text(CONFIG)
        for name in ("api", "other"):
            remote = self.tmp / "remotes" / f"{name}.git"
            self.sh("git", "init", "-q", "--bare", str(remote), cwd=self.tmp)
            self.sh("git", "clone", "-q", str(remote), name, cwd=self.root)
            repo = self.root / name
            (repo / "README.md").write_text("init\n")
            self.sh("git", "add", ".", cwd=repo)
            self.sh("git", "commit", "-qm", "init", cwd=repo)
            for branch in ("dev", "dev-feature-food"):
                self.sh("git", "push", "-q", "origin", f"HEAD:refs/heads/{branch}", cwd=repo)

    def tearDown(self) -> None:
        subprocess.run(["rm", "-rf", str(self.tmp)])

    def sh(self, *args: str, cwd: Path) -> str:
        return subprocess.run(args, cwd=cwd, env=self.env, check=True, text=True, capture_output=True).stdout.strip()

    def task(self, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(SCRIPT), *args], cwd=cwd or self.root, env=self.env,
                              text=True, capture_output=True, stdin=subprocess.DEVNULL)

    def youtrack_task(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-c", MOCK_YOUTRACK_RUNNER, str(SCRIPT), *args],
                              cwd=self.root, env=self.env, text=True, capture_output=True, timeout=20,
                              stdin=subprocess.DEVNULL)

    def mock_youtrack(self, *, with_token: bool = True, state_config: str = "",
                      state_replies: dict | None = None, field_lists: dict | None = None) -> tuple[list, dict, Path]:
        requests = []
        create_reply = {"status": 201, "body": {"idReadable": "PROJ-42"}}

        class YouTrackHandler(BaseHTTPRequestHandler):
            def reply(self, status, document):
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(document).encode())

            def do_GET(self):
                requests.append(("GET", self.path, self.headers["Authorization"], None))
                url = urlsplit(self.path)
                key = url.path.split("/", 3)[-1]
                if field_lists is not None and key in field_lists:
                    query = parse_qs(url.query)
                    start = int(query["$skip"][0])
                    size = int(query["$top"][0])
                    self.reply(200, field_lists[key][start:start + size])
                else:
                    self.reply(200, {"id": "0-7"})

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append(("POST", self.path, self.headers["Authorization"], payload))
                issue_id = self.path.partition("?")[0].rsplit("/", 1)[-1]
                reply = (state_replies or {}).get(issue_id, create_reply)
                self.reply(reply["status"], reply["body"])

            def log_message(self, *_args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), YouTrackHandler)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join, 3)
        self.addCleanup(server.shutdown)
        port = server.server_port
        (self.root / ".task.toml").write_text(CONFIG + textwrap.dedent(f'''\
            [issue.youtrack]
            base_url = "https://127.0.0.1:{port}/youtrack"
            project = "PROJ"
        ''') + state_config)
        self.env["XDG_CONFIG_HOME"] = str(self.tmp / "config")
        token_file = self.tmp / "config/common-skills/youtrack" / f"127.0.0.1%3A{port}.token"
        if with_token:
            token_file.parent.mkdir(parents=True)
            token_file.write_text("perm:mock-token\n")
            token_file.chmod(0o600)
        return requests, create_reply, token_file

    def commit(self, repo: Path, name: str, message: str) -> None:
        (repo / name).write_text(name + "\n")
        self.sh("git", "add", name, cwd=repo)
        self.sh("git", "commit", "-qm", message, cwd=repo)

    def prs(self) -> list[dict]:
        return json.loads((self.tmp / "gh.json").read_text())["prs"]

    def test_new_uses_per_repo_base_and_no_upstream(self) -> None:
        out = self.task("new", "t1", "api", "other", "--no-issue")
        self.assertEqual(out.returncode, 0, out.stderr)
        api, other = self.root / "worktrees/t1/api", self.root / "worktrees/t1/other"
        self.assertEqual(self.sh("git", "rev-parse", "--abbrev-ref", "HEAD", cwd=api), "dev-feature-t1")
        self.assertIn("origin/dev-feature-food", out.stdout)
        upstream = subprocess.run(["git", "rev-parse", "--abbrev-ref", "@{u}"], cwd=other, capture_output=True)
        self.assertNotEqual(upstream.returncode, 0)

    def test_new_without_repos_then_add(self) -> None:
        self.assertIn("--no-issue", self.task("new", "t1").stderr, "레포가 없어도 이슈는 묻는다")
        self.assertFalse((self.root / "worktrees/t1").exists())
        self.assertIn("레포와 함께", self.task("new", "t1", "--no-issue", "--branch", "x").stderr)
        self.assertFalse((self.root / "worktrees/t1").exists())

        out = self.task("new", "t1", "--no-issue")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("레포 없이 만듦", out.stdout)
        self.assertIn("t1", self.task("list").stdout)
        self.assertEqual(self.task("status", "t1").returncode, 0)

        out = self.task("new", "t1", "api")
        self.assertEqual(out.returncode, 0, "이슈는 처음 정한 대로 두고 레포만 더한다: " + out.stderr)
        self.assertNotIn("레포 없이 만듦", out.stdout)
        self.assertTrue((self.root / "worktrees/t1/api/.git").exists())

    def test_reserved_names_and_missing_config(self) -> None:
        self.assertIn("reserved", self.task("new", "slot-9", "api", "--no-issue").stderr)
        (self.root / ".task.toml").unlink()
        self.assertIn(".task.toml", self.task("list").stderr)

    def test_issue_required_validated_and_skippable(self) -> None:
        out = self.task("new", "t1", "api")
        self.assertIn("--no-issue", out.stderr, "이슈를 안 주면 사용자에게 물으라고 멈춘다")
        self.assertFalse((self.root / "worktrees/t1").exists())
        self.assertIn("형식이 아닙니다", self.task("new", "t1", "api", "--issue", "XYZ-1").stderr)
        self.assertEqual(self.task("new", "t2", "api", "--no-issue").returncode, 0)
        self.assertEqual(self.task("new", "t2", "other").returncode, 0, "이미 정한 작업에 레포를 더할 때는 다시 묻지 않는다")
        self.assertEqual(self.task("new", "t3", "api", "--issue", "PROJ-1").returncode, 0)
        self.task("new", "t3", "api", "--issue", "PROJ-2")
        self.assertIn("t3  [PROJ-1, PROJ-2]", self.task("list").stdout)

    def test_new_requires_issue_choice_without_issue_config(self) -> None:
        (self.root / ".task.toml").write_text(CONFIG.split("[issue]", 1)[0])
        task_dir = self.root / "worktrees/t1"

        out = self.task("new", "t1", "api")
        self.assertNotEqual(out.returncode, 0)
        for option in ("--issue <ID>", "--no-issue", "--create-issue"):
            self.assertIn(option, out.stderr)
        out = self.task("new", "t1", "api", "--create-issue")
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("[issue.youtrack]", out.stderr)
        out = self.task("new", "t1", "api", "--issue", " ")
        self.assertNotEqual(out.returncode, 0)
        self.assertFalse(task_dir.exists())

        out = self.task("new", "t1", "api", "--no-issue")
        self.assertEqual(out.returncode, 0, out.stderr)
        legacy = self.root / "worktrees/legacy"
        legacy.mkdir()
        out = self.task("new", "legacy", "api")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertTrue((legacy / "api/.git").exists())

    def test_youtrack_requires_one_explicit_issue_choice(self) -> None:
        requests, _, _ = self.mock_youtrack()
        self.use_herdr("w1", [{"workspace_id": "w1", "label": "proj"}])
        out = self.youtrack_task("new", "login-device", "api")
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertIn("새 작업의 이슈 방식을 선택하세요", out.stderr)
        out = self.youtrack_task("new", "login-device", "api", "--issue-title", "기기 로그인")
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertIn("--create-issue 와 함께", out.stderr)

        for options in (("--create-issue", "--issue", "PROJ-1"), ("--create-issue", "--no-issue"),
                        ("--issue", "PROJ-1", "--no-issue")):
            with self.subTest(options=options):
                out = self.youtrack_task("new", "login-device", "api", *options)
                self.assertEqual(out.returncode, 2, out.stderr)
        self.assertEqual(requests, [])
        self.assertEqual(self.labels(), ["proj"])
        self.assertFalse((self.root / "worktrees/login-device").exists())
        self.assertFalse((self.root / "worktrees/.youtrack-login-device.pending").exists())

    def test_youtrack_creates_issue_once_and_links_the_pr(self) -> None:
        requests, _, _ = self.mock_youtrack()
        self.use_herdr("w1", [{"workspace_id": "w1", "label": "proj"}])
        request = self.tmp / "request.txt"
        description = "기기 로그인 추가\r\n\r\n요청 원문\n"
        request.write_bytes(description.encode())
        out = self.youtrack_task("new", "login-device", "--create-issue", "--issue-title", "기기 로그인",
                                 "--issue-description-file", str(request))
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("PROJ-42", out.stdout)
        self.assertEqual(self.labels(), ["proj", "└ login-device"])
        self.assertEqual(requests, [
            ("GET", "/youtrack/api/admin/projects/PROJ?fields=id", "Bearer perm:mock-token", None),
            ("POST", "/youtrack/api/issues?fields=idReadable", "Bearer perm:mock-token",
             {"project": {"id": "0-7"}, "summary": "기기 로그인", "description": description}),
        ])

        out = self.youtrack_task("new", "login-device", "api")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(len(requests), 2)
        task_dir = self.root / "worktrees/login-device"
        meta = json.loads((task_dir / ".task.json").read_text())
        self.assertEqual(meta, {"issues": ["PROJ-42"], "issue_skipped": False})
        self.commit(task_dir / "api", "a.txt", "add a")
        self.task("pr", "login-device", "--prepare")
        (task_dir / ".pr/api.md").write_text(body("기기 로그인", [("a.txt", "+1 −0")]))
        out = self.task("pr", "login-device")
        self.assertEqual(out.returncode, 0, out.stderr)
        pr = self.prs()[0]
        self.assertEqual(pr["title"], "기기 로그인 (PROJ-42)")
        self.assertIn("[PROJ-42](https://example.youtrack.cloud/issue/PROJ-42)", pr["body"])
        self.assertEqual(self.sh("git", "log", "-1", "--format=%s", cwd=task_dir / "api"), "add a (PROJ-42)")

    def test_youtrack_respects_existing_issue_and_explicit_skip_without_token(self) -> None:
        old = self.task("new", "old", "--no-issue")
        self.assertEqual(old.returncode, 0, old.stderr)
        requests, _, _ = self.mock_youtrack(with_token=False)
        for args in [("old", "api"), ("manual", "--issue", "PROJ-5"), ("skip", "--no-issue")]:
            out = self.youtrack_task("new", *args)
            self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(requests, [])
        listed = self.task("list").stdout
        self.assertIn("manual  [PROJ-5]", listed)
        self.assertIn("skip\n", listed)

    def test_youtrack_field_setup_and_answers_are_used_by_new(self) -> None:
        def project_field(name, kind, *, bundle=None, multiple=False):
            field = {"field": {"name": name, "fieldType": {"valueType": kind, "isMultiValue": multiple}},
                     "canBeEmpty": True}
            if bundle:
                field["bundle"] = {"id": bundle}
            return field

        project_fields = [project_field("서비스", "enum", bundle="service", multiple=True),
                          project_field("Assignee", "user", bundle="team"),
                          project_field("Due Date", "date"), project_field("Reminder", "date and time"),
                          project_field("State", "state", bundle="states")]
        services = [{"id": f"s-{i}", "name": f"서비스 {i}"} for i in range(43)]
        services.append({"id": "old", "name": "보관된 서비스", "archived": True})
        field_lists = {
            "admin/projects/PROJ/customFields": project_fields,
            "admin/projects/0-7/customFields": project_fields,
            "admin/customFieldSettings/bundles/enum/service/values": services,
            "admin/customFieldSettings/bundles/user/team/aggregatedUsers": [
                {"id": "1-3", "login": "jane.doe", "fullName": "Jane Doe"},
                {"id": "1-4", "login": "inactive", "banned": True},
            ],
            "admin/customFieldSettings/bundles/state/states/values": [{"id": "s1", "name": "Open"}],
        }
        requests, _, _ = self.mock_youtrack(field_lists=field_lists)
        out = self.youtrack_task("youtrack", "settings")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIsNone(json.loads(out.stdout))
        self.assertEqual(requests, [])

        out = self.youtrack_task("youtrack", "fields")
        self.assertEqual(out.returncode, 0, out.stderr)
        fields = json.loads(out.stdout)
        self.assertEqual(len(fields["서비스"]["options"]), 43)
        self.assertEqual(fields["서비스"]["options"][-1], {"id": "s-42", "name": "서비스 42"})
        self.assertEqual(fields["Assignee"]["options"], [{"id": "1-3", "login": "jane.doe", "name": "Jane Doe"}])
        self.assertNotIn("perm:mock-token", out.stdout)

        settings = self.tmp / "settings.json"
        settings.write_text(json.dumps({"서비스": {"mode": "fixed", "value": ["s-0", "s-42"]},
                                        "Assignee": {"mode": "ask"}, "Due Date": {"mode": "ask"},
                                        "Reminder": {"mode": "ask"}, "State": {"mode": "default"}}), encoding="utf-8")
        out = self.youtrack_task("youtrack", "configure", "--fields-file", str(settings))
        self.assertEqual(out.returncode, 0, out.stderr)
        out = self.youtrack_task("youtrack", "settings")
        self.assertEqual(json.loads(out.stdout), json.loads(settings.read_text(encoding="utf-8")))
        out = self.youtrack_task("youtrack", "fields", "--ask")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(set(json.loads(out.stdout)), {"Assignee", "Due Date", "Reminder"})
        self.assertFalse(any(method == "POST" for method, *_ in requests))

        requests.clear()
        out = self.youtrack_task("new", "field-values", "--create-issue")
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("--issue-field-values-file", out.stderr)
        self.assertEqual(requests, [])

        answers = self.tmp / "answers.json"
        answer_data = {"Assignee": "1-3", "Due Date": "2026-12-21", "Reminder": None}
        answers.write_text(json.dumps(answer_data))
        args = ("new", "field-values", "--create-issue", "--issue-field-values-file", str(answers))
        services[42]["archived"] = True
        out = self.youtrack_task(*args)
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("서비스", out.stderr)
        self.assertFalse(any(method == "POST" for method, *_ in requests))
        self.assertFalse((self.root / "worktrees/.youtrack-field-values.pending").exists())
        services[42].pop("archived")
        services[42]["name"] = "이름을 바꾼 서비스"

        out = self.youtrack_task(*args)
        self.assertEqual(out.returncode, 0, out.stderr)
        posts = [payload for method, _, _, payload in requests if method == "POST"]
        self.assertEqual(posts, [{
            "project": {"id": "0-7"}, "summary": "field-values",
            "customFields": [
                {"name": "서비스", "$type": "MultiEnumIssueCustomField",
                 "value": [{"name": "서비스 0"}, {"name": "이름을 바꾼 서비스"}]},
                {"name": "Assignee", "$type": "SingleUserIssueCustomField", "value": {"login": "jane.doe"}},
                {"name": "Due Date", "$type": "DateIssueCustomField", "value": 1797854400000},
            ],
        }])

    def test_youtrack_defaults_are_saved_per_project_without_contacting_server(self) -> None:
        requests, _, _ = self.mock_youtrack(with_token=False)
        settings = self.tmp / "settings.json"
        settings.write_text("{}")
        out = self.youtrack_task("youtrack", "configure", "--fields-file", str(settings))
        self.assertEqual(out.returncode, 0, out.stderr)
        profiles = list((self.tmp / "config/common-skills/youtrack/profiles").glob("*/*.json"))
        self.assertEqual(len(profiles), 1)
        self.assertEqual(profiles[0].stat().st_mode & 0o777, 0o600)
        out = self.youtrack_task("youtrack", "settings")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout), {})

        config = self.root / ".task.toml"
        config.write_text(config.read_text().replace('project = "PROJ"', 'project = "OTHER"'))
        for args in (("settings",), ("fields", "--ask")):
            out = self.youtrack_task("youtrack", *args)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(json.loads(out.stdout), None if args == ("settings",) else {})
        self.assertEqual(requests, [])

    def test_youtrack_failure_stops_before_creating_task_and_can_be_retried(self) -> None:
        requests, reply, token_file = self.mock_youtrack()
        self.use_herdr("w1", [{"workspace_id": "w1", "label": "proj"}])
        token_file.chmod(0o644)
        out = self.youtrack_task("new", "login-device", "api", "--create-issue")
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("chmod 600", out.stderr)
        self.assertEqual(requests, [])
        token_file.chmod(0o600)
        reply.update(status=403, body={"error": "secret perm:mock-token"})
        out = self.youtrack_task("new", "login-device", "api", "--create-issue")
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("HTTP 403", out.stderr)
        self.assertNotIn("perm:mock-token", out.stderr + out.stdout)
        self.assertFalse((self.root / "worktrees/login-device").exists())
        self.assertFalse((self.root / "worktrees/.youtrack-login-device.pending").exists())
        self.assertEqual(self.labels(), ["proj"])

        reply.update(status=201, body={"idReadable": "PROJ-42"})
        out = self.youtrack_task("new", "login-device", "api", "--create-issue")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(requests[-1][3], {"project": {"id": "0-7"}, "summary": "login-device"})

    def test_youtrack_does_not_repeat_an_issue_creation_with_unknown_result(self) -> None:
        requests, reply, _ = self.mock_youtrack()
        reply.update(status=500, body={})
        out = self.youtrack_task("new", "login-device", "--create-issue")
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("HTTP 500", out.stderr)
        self.assertFalse((self.root / "worktrees/login-device").exists())
        out = self.youtrack_task("new", "login-device", "--create-issue")
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("--issue <ID>", out.stderr)
        self.assertEqual(len(requests), 2)
        out = self.youtrack_task("new", "login-device", "--issue", "PROJ-42")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(len(requests), 2)
        self.assertFalse((self.root / "worktrees/.youtrack-login-device.pending").exists())

    def test_youtrack_concurrent_new_commands_share_one_issue(self) -> None:
        requests, _, _ = self.mock_youtrack()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(self.youtrack_task, "new", "login-device", "api", "--create-issue") for _ in range(2)]
            for result in results:
                out = result.result()
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertIn("PROJ-42", out.stdout)
        self.assertEqual([request[0] for request in requests], ["GET", "POST"])

    def test_pr_flow(self) -> None:
        self.task("new", "t1", "api", "other", "--issue", "PROJ-7")
        api, other = self.root / "worktrees/t1/api", self.root / "worktrees/t1/other"
        self.commit(api, "a.txt", "wip a")
        self.commit(api, "b.txt", "wip b")
        self.commit(other, "c.txt", "add c")

        self.assertIn("본문이 없습니다", self.task("pr", "t1").stderr)
        prep = self.task("pr", "t1", "--prepare", cwd=api)  # 작업 폴더 안에서도 루트를 찾는다
        self.assertEqual(prep.returncode, 0, prep.stderr)
        pr_dir = self.root / "worktrees/t1/.pr"
        self.assertIn("| `b.txt` | +1 −0 | TODO |", (pr_dir / "api.md").read_text())

        (pr_dir / "api.md").write_text(body("A 추가", [("a.txt", "+1 −0")]))
        (pr_dir / "other.md").write_text(body("C 추가", [("c.txt", "+1 −0")]))
        out = self.task("pr", "t1")
        self.assertIn("표에 없는 파일: b.txt", out.stderr)
        self.assertEqual(self.prs() if (self.tmp / "gh.json").exists() else [], [], "검사에 걸리면 아무것도 안 올린다")

        (pr_dir / "api.md").write_text(body("A 추가", [("a.txt", "+1 −0"), ("b.txt", "+1 −0")]))
        out = self.task("pr", "t1")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.sh("git", "log", "--format=%s", "origin/dev..HEAD", cwd=api), "A 추가 (PROJ-7)",
                         "첫 PR 은 커밋을 합치고 제목에 이슈 ID 를 붙인다")
        pr = next(p for p in self.prs() if p["repo"] == "api")
        self.assertEqual(pr["base"], "dev")
        self.assertEqual(pr["title"], "A 추가 (PROJ-7)")
        self.assertTrue(pr["body"].startswith("## 이슈\n- [PROJ-7](https://example.youtrack.cloud/issue/PROJ-7)"), pr["body"][:80])
        self.assertIn("## 커밋\n- A 추가", pr["body"])
        self.assertIn("other: https://github.com/fake/other/pull/", pr["body"])
        self.assertEqual(next(p for p in self.prs() if p["repo"] == "other")["base"], "dev-feature-food")

        # PR 뒤 수정: 합치지 않고 일반 push
        self.commit(api, "d.txt", "fix: d 보완")
        self.task("pr", "t1", "--prepare", "--repo", "api")
        text = (pr_dir / "api.md").read_text()
        self.assertIn("| `a.txt` | +1 −0 | 추가 — 요청 |", text, "이미 쓴 설명은 남는다")
        (pr_dir / "api.md").write_text(text.replace("| `d.txt` | +1 −0 | TODO |", "| `d.txt` | +1 −0 | d — 요청 |"))
        out = self.task("pr", "t1", "--repo", "api")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.sh("git", "log", "--format=%s", "origin/dev..HEAD", cwd=api), "fix: d 보완 (PROJ-7)\nA 추가 (PROJ-7)",
                         "PR 뒤 커밋도 push 전에 이슈 ID 를 붙인다")
        self.assertEqual(len(self.prs()), 2, "PR 을 새로 만들지 않는다")

        # 원격과 갈라지면 --rebased 없이는 멈춘다
        self.sh("git", "commit", "-q", "--amend", "-m", "fix: d 보완(수정)", cwd=api)
        self.assertIn("--rebased", self.task("pr", "t1", "--repo", "api").stderr)
        out = self.task("pr", "t1", "--repo", "api", "--rebased")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.sh("git", "ls-remote", "origin", "dev-feature-t1", cwd=api).split()[0],
                         self.sh("git", "rev-parse", "HEAD", cwd=api))

    def test_pr_uses_base_given_to_new(self) -> None:
        api = self.root / "api"
        self.commit(api, "rel.txt", "colleague release")
        self.sh("git", "push", "-q", "origin", "HEAD:refs/heads/release", cwd=api)
        self.assertEqual(self.task("new", "t1", "api", "--no-issue", "--base", "release").returncode, 0)
        self.assertEqual(self.task("new", "t1", "other").returncode, 0)  # 레포를 더해도 저장한 기준은 남는다
        self.commit(self.root / "worktrees/t1/api", "a.txt", "wip a")
        self.commit(self.root / "worktrees/t1/api", "b.txt", "wip b")
        self.assertIn("(← release) 앞섬 2", self.task("status", "t1").stdout)
        self.assertNotIn("colleague release", self.task("pr", "t1", "--prepare").stdout)
        (self.root / "worktrees/t1/.pr/api.md").write_text(body("추가", [("a.txt", "+1 −0"), ("b.txt", "+1 −0")]))
        out = self.task("pr", "t1")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.prs()[0]["base"], "release")
        self.assertEqual(self.sh("git", "log", "--format=%s", "origin/dev..HEAD", cwd=self.root / "worktrees/t1/api"),
                         "추가\ncolleague release", "동료 커밋은 합치지 않는다")

    def test_skipped_issue_shows_none(self) -> None:
        self.task("new", "t1", "api", "--no-issue")
        api = self.root / "worktrees/t1/api"
        self.commit(api, "a.txt", "add a")
        self.task("pr", "t1", "--prepare")
        (self.root / "worktrees/t1/.pr/api.md").write_text(body("A 추가", [("a.txt", "+1 −0")]))
        out = self.task("pr", "t1")
        self.assertEqual(out.returncode, 0, out.stderr)
        pr = self.prs()[0]
        self.assertEqual(pr["title"], "A 추가")
        self.assertTrue(pr["body"].startswith("## 이슈\n- 없음"), pr["body"][:60])

    def test_db_section_required_and_added_to_old_body(self) -> None:
        self.task("new", "t1", "api", "--no-issue")
        api = self.root / "worktrees/t1/api"
        self.commit(api, "a.txt", "add a")
        self.task("pr", "t1", "--prepare")
        md = self.root / "worktrees/t1/.pr/api.md"
        self.assertIn("## DB 변경\n- TODO", md.read_text(), "새 틀에 DB 변경 칸이 있다")

        old = body("A 추가", [("a.txt", "+1 −0")]).replace("## DB 변경\n- 없음\n\n", "")
        md.write_text(old)
        self.assertIn("'## DB 변경' 칸이 없음", self.task("pr", "t1").stderr)
        self.assertEqual(self.prs() if (self.tmp / "gh.json").exists() else [], [])

        self.task("pr", "t1", "--prepare")
        text = md.read_text()
        self.assertIn("## 요청 밖 변경\n- 없음\n\n## DB 변경\n- TODO", text, "예전 본문에도 제자리에 빈 칸을 넣는다")
        self.assertIn("| `a.txt` | +1 −0 | 추가 — 요청 |", text, "이미 쓴 내용은 남는다")
        md.write_text(re.sub(r"## DB 변경\n- TODO[^\n]*", "## DB 변경\n- 없음", text))
        out = self.task("pr", "t1")
        self.assertEqual(out.returncode, 0, out.stderr)

    def test_done_refuses_unpushed_then_cleans(self) -> None:
        self.task("new", "t1", "api", "--no-issue")
        api = self.root / "worktrees/t1/api"
        self.commit(api, "a.txt", "local only")
        self.assertIn("머지된 PR 에도 없는 커밋 1개", self.task("done", "t1").stderr)
        (api / "x.txt").write_text("x")
        self.assertIn("커밋 안 된 변경", self.task("done", "t1", "--force").stderr)
        (api / "x.txt").unlink()
        out = self.task("done", "t1", "--force")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertFalse((self.root / "worktrees/t1").exists())
        self.assertEqual(self.sh("git", "branch", "--list", "dev-feature-t1", cwd=self.root / "api"), "")


    def use_herdr(self, here: str, workspaces: list[dict]) -> None:
        herdr = self.tmp / "bin" / "herdr"
        herdr.write_text(FAKE_HERDR)
        herdr.chmod(0o755)
        (self.tmp / "herdr.json").write_text(json.dumps({"workspaces": workspaces}))
        self.env.update({"HERDR_ENV": "1", "HERDR_WORKSPACE_ID": here, "FAKE_HERDR_DB": str(self.tmp / "herdr.json")})
        with open(self.root / ".task.toml", "a") as f:
            f.write('[herdr]\norchestrator = "proj"\nlabel = "└ {task}"\n')

    def labels(self) -> list[str]:
        return [w["label"] for w in json.loads((self.tmp / "herdr.json").read_text())["workspaces"]]

    def test_herdr_only_orchestrator_creates_tasks(self) -> None:
        self.use_herdr("w2", [{"workspace_id": "w1", "label": "proj"}, {"workspace_id": "w2", "label": "└ t1"}])
        out = self.task("new", "t2", "api", "--no-issue")
        self.assertIn("오케스트레이터", out.stderr, "작업 워크스페이스에서는 새 작업을 못 만든다")
        self.assertFalse((self.root / "worktrees/t2").exists())

        self.env["HERDR_WORKSPACE_ID"] = "w1"
        out = self.task("new", "t1", "api", "--no-issue")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.labels(), ["proj", "└ t1"], "이미 있는 작업 워크스페이스는 다시 만들지 않는다")
        out = self.task("new", "t3", "api", "--no-issue")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.labels(), ["proj", "└ t1", "└ t3"], "작업 워크스페이스 이름은 [herdr] label")

        self.env["HERDR_WORKSPACE_ID"] = "w2"
        out = self.task("new", "t1", "other")
        self.assertEqual(out.returncode, 0, "있는 작업에 레포를 더하는 건 작업 워크스페이스에서도 된다: " + out.stderr)

        self.env["HERDR_WORKSPACE_ID"] = "w1"
        self.assertEqual(self.task("done", "t3").returncode, 0)
        self.assertEqual(self.labels(), ["proj", "└ t1"])

    def test_herdr_task_without_repos(self) -> None:
        self.use_herdr("w1", [{"workspace_id": "w1", "label": "proj"}])
        out = self.task("new", "t1", "--no-issue")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.labels(), ["proj", "└ t1"], "레포가 없어도 작업 워크스페이스를 만든다")
        out = self.task("done", "t1")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertFalse((self.root / "worktrees/t1").exists())
        self.assertEqual(self.labels(), ["proj"])

    def test_done_closes_workspace_named_before_label_setting(self) -> None:
        self.use_herdr("w1", [{"workspace_id": "w1", "label": "proj"}, {"workspace_id": "w2", "label": "t1"}])
        self.task("new", "t1", "api", "--no-issue")
        self.assertEqual(self.labels(), ["proj", "t1"], "이름이 작업 이름인 옛 워크스페이스도 그 작업 것으로 본다")
        self.assertEqual(self.task("done", "t1").returncode, 0)
        self.assertEqual(self.labels(), ["proj"])

    def test_done_removes_worktree_with_submodule(self) -> None:
        api = self.root / "api"
        self.sh("git", "-c", "protocol.file.allow=always", "submodule", "add", "-q", "-b", "dev",
                str(self.tmp / "remotes" / "other.git"), "lib", cwd=api)
        self.sh("git", "commit", "-qm", "add submodule", cwd=api)
        self.sh("git", "push", "-q", "origin", "HEAD:dev", cwd=api)
        self.task("new", "t1", "api", "--no-issue")
        wt = self.root / "worktrees/t1/api"
        self.sh("git", "-c", "protocol.file.allow=always", "submodule", "update", "-q", "--init", cwd=wt)
        (wt / "lib" / "x.txt").write_text("x")
        self.assertIn("커밋 안 된 변경", self.task("done", "t1").stderr, "서브모듈 안 변경도 지우지 않는다")
        (wt / "lib" / "x.txt").unlink()
        out = self.task("done", "t1")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertFalse((self.root / "worktrees/t1").exists())

    # ---------- 띄운 것 목록(run / track) 과 done ----------

    def alive(self, pid: int) -> bool:
        stat = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], text=True, capture_output=True).stdout.strip()
        return bool(stat) and not stat.startswith("Z")

    def launched(self, task: str = "t1") -> list[dict]:
        return json.loads((self.root / "worktrees" / task / ".task.json").read_text()).get("launched", [])

    def test_done_stops_launched_processes_and_cleans_tracked(self) -> None:
        self.task("new", "t1", "api", "--no-issue")
        wt = self.root / "worktrees/t1/api"
        out = self.task("run", "t1", "--name", "srv", "--", "sh", "-c", "sleep 300 & sleep 300; wait", cwd=wt)
        self.assertEqual(out.returncode, 0, out.stderr)
        run_pid = self.launched()[0]["pid"]
        time.sleep(0.3)
        kids = [int(p) for p in subprocess.run(["pgrep", "-P", str(run_pid)], text=True, capture_output=True).stdout.split()]
        self.assertTrue(kids, "run 으로 띄운 명령의 자식")
        self.assertTrue((self.root / "worktrees/t1/.run/srv.log").exists(), "로그는 작업 폴더 .run/")

        # 새 세션 없이 띄운 것(ctl.sh 의 nohup … & 처럼): 그 프로세스와 자식만 끄고 부른 쪽 그룹은 건드리지 않는다
        bg = subprocess.Popen(["sh", "-c", "sleep 300 & wait"], cwd=wt)
        outside = self.tmp / "outside"
        (outside / "sub").mkdir(parents=True)
        marker = self.tmp / "cleanup-ran"
        out = self.task("track", "t1", "--pid", str(bg.pid), "--path", str(outside), "--cleanup", f"touch {marker}")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("이미 목록에 있음", self.task("track", "t1", "--path", str(outside)).stdout)
        self.assertNotEqual(self.task("track", "t1", "--path", str(self.root)).returncode, 0, "프로젝트 폴더는 못 넣는다")
        self.assertEqual(len(self.launched()), 4)

        out = self.task("done", "t1")
        self.assertEqual(out.returncode, 0, out.stderr)
        bg.wait(timeout=5)
        for pid in [run_pid, *kids, bg.pid]:
            self.assertFalse(self.alive(pid), f"{pid} 가 꺼져야 한다")
        self.assertFalse(outside.exists())
        self.assertTrue(marker.exists())
        self.assertFalse((self.root / "worktrees/t1").exists())

    def test_done_stops_on_process_not_in_list(self) -> None:
        self.task("new", "t1", "api", "--no-issue")
        wt = self.root / "worktrees/t1/api"
        stray = subprocess.Popen(["sleep", "300"], cwd=wt)  # 명령에 경로가 없어도 작업 폴더 안에서 돌면 잡는다
        try:
            out = self.task("done", "t1")
            self.assertIn("목록에 없는 프로세스", out.stderr)
            self.assertIn(str(stray.pid), out.stderr)
            self.assertTrue(wt.exists(), "아무것도 지우지 않는다")
            self.assertTrue(self.alive(stray.pid), "목록에 없는 것은 끄지 않는다")
        finally:
            stray.kill()
            stray.wait()
        self.assertEqual(self.task("done", "t1").returncode, 0)

    # ---------- done 과 원격 작업 브랜치 ----------

    def pushed_task(self, task: str = "t1") -> tuple[Path, str]:
        """작업을 만들고 커밋 하나를 원격 작업 브랜치에 올린다. (worktree, 원격 끝 커밋)"""
        self.task("new", task, "api", "--no-issue")
        wt = self.root / "worktrees" / task / "api"
        self.commit(wt, "a.txt", "work")
        self.sh("git", "push", "-q", "origin", f"HEAD:refs/heads/dev-feature-{task}", cwd=wt)
        return wt, self.sh("git", "rev-parse", "HEAD", cwd=wt)

    def add_pr(self, state: str, head_oid: str, head: str = "dev-feature-t1", repo: str = "api") -> None:
        db = self.tmp / "gh.json"
        data = json.loads(db.read_text()) if db.exists() else {"prs": []}
        n = len(data["prs"]) + 1
        data["prs"].append({"repo": repo, "number": n, "head": head, "base": "dev", "title": "t", "body": "",
                            "state": state, "url": f"https://github.com/fake/{repo}/pull/{n}", "head_oid": head_oid})
        db.write_text(json.dumps(data))

    def remote_branch(self, branch: str = "dev-feature-t1", repo: str = "api") -> str:
        return self.sh("git", "ls-remote", str(self.tmp / "remotes" / f"{repo}.git"), f"refs/heads/{branch}", cwd=self.tmp)

    def test_done_deletes_remote_branch_of_merged_pr(self) -> None:
        self.use_herdr("w1", [{"workspace_id": "w1", "label": "proj"}])
        self.task("new", "t2", "api", "--no-issue")  # 다른 작업의 원격 브랜치는 건드리지 않는다
        self.sh("git", "push", "-q", "origin", "HEAD:refs/heads/dev-feature-t2", cwd=self.root / "worktrees/t2/api")
        _, tip = self.pushed_task()
        self.add_pr("CLOSED", "0" * 40)
        self.add_pr("MERGED", tip)  # 닫힌 뒤 다시 올려 머지: 가장 최근 PR 로 본다
        out = self.task("done", "t1")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("원격 브랜치 dev-feature-t1 지움 (PR #2 머지됨)", out.stdout)
        self.assertEqual(self.remote_branch(), "")
        self.assertNotEqual(self.remote_branch("dev-feature-t2"), "")
        self.assertEqual(self.labels(), ["proj", "└ t2"], "남긴 게 없으면 워크스페이스를 닫는다")

    def test_done_keeps_remote_branch_and_workspace(self) -> None:
        cases = [
            ("없음", [], "PR 없음"),
            ("열림", [("MERGED", "tip"), ("OPEN", "tip")], "PR #2 열려 있음"),  # 머지 뒤 같은 브랜치로 다시 올림
            ("닫힘", [("CLOSED", "tip")], "PR #1 머지 안 되고 닫힘"),
            ("새 커밋", [("MERGED", "old")], "PR #1 머지 뒤 새 커밋이 올라옴"),
        ]
        self.use_herdr("w1", [{"workspace_id": "w1", "label": "proj"}])
        for name, prs, why in cases:
            with self.subTest(name):
                (self.tmp / "gh.json").unlink(missing_ok=True)
                wt, tip = self.pushed_task()
                old = self.sh("git", "rev-parse", "HEAD~1", cwd=wt)
                for state, oid in prs:
                    self.add_pr(state, tip if oid == "tip" else old)
                self.env["HERDR_WORKSPACE_ID"] = herdr_ws = next(
                    w["workspace_id"] for w in json.loads((self.tmp / "herdr.json").read_text())["workspaces"]
                    if w["label"] == "└ t1")
                out = self.task("done", "t1", "--force")
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertIn(f"원격 브랜치 dev-feature-t1 남김 — {why}", out.stdout)
                self.assertIn("닫지 않았습니다", out.stdout)
                self.assertEqual(self.remote_branch().split()[0], tip)
                self.assertFalse((self.root / "worktrees/t1").exists(), "로컬 정리는 다 한다")
                time.sleep(1.5)
                self.assertIn("└ t1", self.labels(), "남긴 게 있으면 작업 탭을 닫지 않는다")
                # 다음 경우를 위해 되돌린다
                self.sh("git", "push", "-q", "origin", "--delete", "dev-feature-t1", cwd=self.root / "api")
                data = json.loads((self.tmp / "herdr.json").read_text())
                data["workspaces"] = [w for w in data["workspaces"] if w["workspace_id"] != herdr_ws]
                (self.tmp / "herdr.json").write_text(json.dumps(data))
                self.env["HERDR_WORKSPACE_ID"] = "w1"

    def test_done_refuses_commit_made_after_merge(self) -> None:
        for remote_deleted in (False, True):
            with self.subTest(remote_deleted=remote_deleted):
                task = f"t{int(remote_deleted)}"
                wt, tip = self.pushed_task(task)
                self.add_pr("MERGED", tip, head=f"dev-feature-{task}")
                if remote_deleted:
                    self.sh("git", "push", "-q", "origin", "--delete", f"dev-feature-{task}", cwd=self.root / "api")
                self.commit(wt, "later.txt", "after merge")
                out = self.task("done", task)
                self.assertNotEqual(out.returncode, 0)
                self.assertIn("머지된 PR 에도 없는 커밋 1개", out.stderr)
                self.assertTrue((wt / "later.txt").exists())
                self.assertEqual(self.remote_branch(f"dev-feature-{task}") == "", remote_deleted, "원격도 건드리지 않는다")
                out = self.task("done", task, "--force")
                self.assertEqual(out.returncode, 0, out.stderr)

    def test_done_fetches_merged_head_missing_locally(self) -> None:
        wt, tip = self.pushed_task()
        clone = self.tmp / "colleague"
        self.sh("git", "clone", "-q", "-b", "dev-feature-t1", str(self.tmp / "remotes/api.git"), str(clone), cwd=self.tmp)
        self.commit(clone, "review.txt", "colleague commit")
        self.sh("git", "push", "-q", "origin", "HEAD:refs/pull/1/head", cwd=clone)
        self.add_pr("MERGED", self.sh("git", "rev-parse", "HEAD", cwd=clone))
        self.sh("git", "push", "-q", "origin", "--delete", "dev-feature-t1", cwd=self.root / "api")
        out = self.task("done", "t1")
        self.assertEqual(out.returncode, 0, out.stderr)

    def test_done_refuses_open_pr_before_touching_any_repo(self) -> None:
        wt, tip = self.pushed_task()
        self.add_pr("MERGED", tip)
        self.task("new", "t1", "other")
        other = self.root / "worktrees/t1/other"
        self.commit(other, "b.txt", "work")
        self.sh("git", "push", "-q", "origin", "HEAD:refs/heads/dev-feature-t1", cwd=other)
        self.add_pr("OPEN", self.sh("git", "rev-parse", "HEAD", cwd=other), repo="other")
        out = self.task("done", "t1")
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("other: PR #2 열려 있음", out.stderr)
        self.assertTrue(wt.exists() and other.exists())
        self.assertNotEqual(self.remote_branch(), "", "머지된 다른 레포의 원격 브랜치도 아직 지우지 않는다")

    def test_done_skips_missing_remote_branch_silently(self) -> None:
        _, tip = self.pushed_task()
        self.add_pr("MERGED", tip)
        self.sh("git", "push", "-q", "origin", "--delete", "dev-feature-t1", cwd=self.root / "api")  # GitHub 자동 삭제
        out = self.task("done", "t1")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertNotIn("원격 브랜치", out.stdout)

    def test_done_stops_when_remote_delete_fails(self) -> None:
        wt, tip = self.pushed_task()
        self.add_pr("MERGED", tip)
        hook = self.tmp / "remotes/api.git/hooks/pre-receive"
        hook.write_text("#!/bin/sh\necho protected >&2\nexit 1\n")
        hook.chmod(0o755)
        out = self.task("track", "t1", "--cleanup", f"touch {self.tmp / 'cleanup-ran'}")
        self.assertEqual(out.returncode, 0, out.stderr)
        out = self.task("done", "t1")
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("원격 브랜치 dev-feature-t1 를 지우지 못했습니다", out.stderr)
        self.assertNotEqual(self.remote_branch(), "")
        self.assertTrue(wt.exists(), "worktree 를 지우지 않는다")
        self.assertFalse((self.tmp / "cleanup-ran").exists(), "띄운 것 정리도 하지 않는다")

        hook.unlink()
        out = self.task("done", "t1")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.remote_branch(), "")

    def test_done_rerun_after_remote_deleted_then_stopped(self) -> None:
        wt, tip = self.pushed_task()
        self.add_pr("MERGED", tip)
        stray = subprocess.Popen(["sleep", "300"], cwd=wt)
        try:
            out = self.task("done", "t1")
            self.assertIn("목록에 없는 프로세스", out.stderr)
            self.assertEqual(self.remote_branch(), "", "원격 브랜치는 이미 지웠다")
        finally:
            stray.kill()
            stray.wait()
        out = self.task("done", "t1")
        self.assertEqual(out.returncode, 0, "원격에만 있던 커밋은 머지된 PR 로 통과한다: " + out.stderr)
        self.assertFalse((self.root / "worktrees/t1").exists())

    def test_done_in_own_workspace_closes_it_after_success_only(self) -> None:
        self.use_herdr("w1", [{"workspace_id": "w1", "label": "proj"}])
        self.task("new", "t1", "api", "--no-issue")
        self.assertEqual(self.labels(), ["proj", "└ t1"])
        self.env["HERDR_WORKSPACE_ID"] = "w2"  # 이제 작업 탭에서 실행
        api = self.root / "worktrees/t1/api"

        self.commit(api, "a.txt", "local only")
        self.assertIn("머지된 PR 에도 없는 커밋 1개", self.task("done", "t1").stderr)
        (api / "x.txt").write_text("x")
        self.assertIn("커밋 안 된 변경", self.task("done", "t1", "--force").stderr)
        (api / "x.txt").unlink()
        stray = subprocess.Popen(["sleep", "300"], cwd=api)
        try:
            self.assertIn("목록에 없는 프로세스", self.task("done", "t1", "--force").stderr)
        finally:
            stray.kill()
            stray.wait()
        time.sleep(1.5)
        self.assertEqual(self.labels(), ["proj", "└ t1"], "멈춘 정리는 워크스페이스를 닫지 않는다")

        out = self.task("done", "t1", "--force")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("초 뒤 이 워크스페이스(w2)를 닫습니다", out.stdout)
        self.assertEqual(self.labels(), ["proj"], "done 명령이 끝나기 전에 herdr에 닫기를 요청한다")

    # ---------- Ovis ----------

    def use_ovis(self) -> None:
        """오케스트레이터 워크스페이스(ovis-main)의 터미널 t1 에서 실행하는 것으로 둔다."""
        cli = self.tmp / "bin" / "ovis"
        cli.write_text(FAKE_OVIS)
        cli.chmod(0o755)
        hc = self.tmp / "bin" / "hc"
        hc.write_text(FAKE_HC)
        hc.chmod(0o755)
        self.ovis_save({"workspaces": [{"workspace_id": "ovis-main", "label": "proj"}], "sessions": [], "calls": [], "fail": [],
                        "terminals": [{"pane_id": "t1", "terminal_id": "t1", "workspace_id": "ovis-main", "cwd": str(self.root)}]})
        self.env.update(HC_TERMINAL_ID="t1", FAKE_OVIS_DB=str(self.tmp / "ovis.json"))
        with open(self.root / ".task.toml", "a") as f:
            f.write('[herdr]\norchestrator = "proj"\nlabel = "└ {task}"\n'
                    'codex_args = ["-m", "gpt", "--add-dir", "{root}", "-c", \'x="ssh -F /dev/null"\']\n')

    def ovis_save(self, data: dict) -> None:
        (self.tmp / "ovis.json").write_text(json.dumps(data))

    def ovis_state(self) -> dict:
        return json.loads((self.tmp / "ovis.json").read_text())

    def test_ovis_agent_creates_workspace_then_tabs_and_done_closes_only_it(self) -> None:
        self.use_ovis()
        out = self.task("new", "t1", "api", "--no-issue")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(len(self.ovis_state()["workspaces"]), 1, "워크스페이스는 에이전트를 띄울 때 만든다")
        brief = self.root / "worktrees/t1/.handoff/brief.md"
        out = self.task("agent", "t1", "codex", "--prompt", f"{brief} 를 읽고 해.")
        self.assertEqual(out.returncode, 0, out.stderr)
        created = next(arg for tool, arg in self.ovis_state()["calls"] if tool == "workspaces.create")
        self.assertEqual((created["label"], created["cwd"]), ("└ t1", str(self.root)))
        self.assertEqual(created["agent"], {"kind": "codex", "args": [
            "-m", "gpt", "--add-dir", str(self.root), "-c", 'x="ssh -F /dev/null"', "worktrees/t1/.handoff/brief.md 를 읽고 해."]})
        ws = json.loads((self.root / "worktrees/t1/.task.json").read_text())["ovis_workspace"]

        out = self.task("agent", "t1", "claude", "--prompt", "리뷰해", "--label", "review", "--", "--model", "opus")
        self.assertEqual(out.returncode, 0, out.stderr)
        tool, tab = next(c for c in self.ovis_state()["calls"] if c[0] == "workspaces.create_tab")
        self.assertEqual((tab["workspaceId"], tab["label"], tab["agent"]["args"]), (ws, "review", ["--model", "opus", "리뷰해"]))

        data = self.ovis_state()
        data["workspaces"].append({"workspace_id": "ovis-other", "label": "└ t1"})  # 이름만 같은 사용자의 워크스페이스
        self.ovis_save(data)
        out = self.task("done", "t1")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual([w["workspace_id"] for w in self.ovis_state()["workspaces"]], ["ovis-main", "ovis-other"])

    def test_ovis_only_orchestrator_creates_tasks(self) -> None:
        self.use_ovis()
        data = self.ovis_state()
        data["workspaces"].append({"workspace_id": "ovis-2", "label": "└ t0"})
        data["terminals"].append({"pane_id": "t2", "terminal_id": "t2", "workspace_id": "ovis-2", "cwd": str(self.root)})
        data["terminals"].append({"pane_id": "t3", "terminal_id": "t3", "workspace_id": "ovis-main", "cwd": "/"})
        self.ovis_save(data)
        for terminal in ("t2", "t3"):  # 작업 탭 / 다른 폴더의 터미널
            self.env["HC_TERMINAL_ID"] = terminal
            self.assertIn("오케스트레이터 워크스페이스('proj')에서만", self.task("new", "t1", "--no-issue").stderr)
        self.assertFalse((self.root / "worktrees/t1").exists())

    def group_labels(self) -> dict:
        return {t["terminal_id"]: json.loads(t.get("labels", {}).get("ovis.worktree") or "null") for t in self.ovis_state()["terminals"]}

    def test_ovis_groups_task_under_orchestrator(self) -> None:
        self.use_ovis()
        data = self.ovis_state()
        data["terminals"].append({"pane_id": "t2", "terminal_id": "t2", "workspace_id": "ovis-other", "cwd": "/"})
        self.ovis_save(data)
        self.task("new", "t1", "--no-issue")
        out = self.task("agent", "t1", "claude", "--prompt", "해")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertNotIn("묶지 못했습니다", out.stdout)
        got, root = self.group_labels(), str(self.root)
        self.assertEqual((got["t1"]["repo_key"], got["t1"]["checkout_path"], got["t1"]["is_linked_worktree"]), (root, root, False))
        self.assertEqual((got["t3"]["repo_key"], got["t3"]["checkout_path"], got["t3"]["is_linked_worktree"]),
                         (root, f"{root}/worktrees/t1", True))
        self.assertIsNone(got["t2"], "관계없는 워크스페이스에는 붙이지 않는다")

    def test_ovis_group_failure_does_not_stop_agent(self) -> None:
        self.use_ovis()
        other = json.dumps({"repo_key": "/other/.git"})
        base = self.ovis_state()
        mine = {**base["terminals"][0], "labels": {"herdr.space": "ovis-main", "ovis.worktree": other}}
        for task, change in (("t1", {"hc_broken": True}), ("t2", {"terminals": [mine]})):
            with self.subTest(task):
                self.ovis_save({**base, **change})
                self.task("new", task, "--no-issue")
                out = self.task("agent", task, "claude", "--prompt", "해")
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertIn("묶지 못했습니다", out.stdout)
        self.assertEqual(self.group_labels()["t1"], json.loads(other), "이미 있는 다른 저장소 묶음은 바꾸지 않는다")

    def test_ovis_does_not_touch_old_herdr(self) -> None:
        self.use_herdr("w1", [{"workspace_id": "w1", "label": "proj"}])
        config = (self.root / ".task.toml").read_text()
        self.use_ovis()
        (self.root / ".task.toml").write_text(config)
        self.assertEqual(self.task("new", "t1", "--no-issue").returncode, 0)
        self.assertEqual(self.labels(), ["proj"], "두 환경이 다 보여도 Ovis 터미널이면 herdr 에 만들지 않는다")

    def test_ovis_agent_failures(self) -> None:
        self.assertEqual(self.task("new", "t1", "--no-issue").returncode, 0)
        self.assertIn("Ovis 안에서만", self.task("agent", "t1", "codex", "--prompt", "해").stderr)
        self.use_ovis()
        data = self.ovis_state()
        self.ovis_save({**data, "workspaces": [*data["workspaces"], {"workspace_id": "x", "label": "└ t1"}]})
        self.assertIn("적히지 않은 Ovis 워크스페이스", self.task("agent", "t1", "codex", "--prompt", "해").stderr)
        self.ovis_save({**data, "no_agent": True})
        self.assertIn("띄우지 못했습니다: agent_missing", self.task("agent", "t1", "codex", "--prompt", "해").stderr)
        self.assertIn("ovis_workspace", json.loads((self.root / "worktrees/t1/.task.json").read_text()), "만든 워크스페이스는 적어 둔다")
        self.ovis_save({**self.ovis_state(), "fail": ["workspaces.close"]})
        out = self.task("done", "t1")
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("로컬 정리는 끝났습니다. Ovis 작업 워크스페이스", out.stderr)

    def test_ovis_done_from_task_tab_closes_itself_last(self) -> None:
        self.use_ovis()
        self.task("new", "t1", "--no-issue")
        self.task("agent", "t1", "claude", "--prompt", "해")
        self.env["HC_TERMINAL_ID"] = "t2"
        out = self.task("done", "t1")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("초 뒤 이 워크스페이스", out.stdout)
        self.assertEqual([w["label"] for w in self.ovis_state()["workspaces"]], ["proj"])

    def test_done_in_own_workspace_reports_close_error(self) -> None:
        self.use_herdr("w1", [{"workspace_id": "w1", "label": "proj"}])
        self.assertEqual(self.task("new", "t1", "--no-issue").returncode, 0)
        self.env.update(HERDR_WORKSPACE_ID="w2", FAKE_HERDR_CLOSE_ERROR="1")
        out = self.task("done", "t1")
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("workspace close rejected", out.stderr)
        self.assertFalse((self.root / "worktrees/t1").exists())
        self.assertEqual(self.labels(), ["proj", "└ t1"])

    def test_done_updates_linked_youtrack_issues_after_local_cleanup(self) -> None:
        updated = {"status": 200, "body": {"customFields": [
            {"name": "진행 상태", "value": {"name": "배포 완료", "$type": "StateBundleElement"}}
        ]}}
        requests, _, _ = self.mock_youtrack(state_config='done_state = "배포 완료"\nstate_field = "진행 상태"\n',
                                            state_replies={"PROJ-7": updated, "PROJ-42": updated})
        self.use_herdr("w1", [{"workspace_id": "w1", "label": "proj"}])
        out = self.youtrack_task("new", "t1", "api", "--issue", "PROJ-7", "--issue", "PROJ-42")
        self.assertEqual(out.returncode, 0, out.stderr)
        wt = self.root / "worktrees/t1/api"
        (wt / "dirty.txt").touch()
        self.assertNotEqual(self.youtrack_task("done", "t1").returncode, 0)
        self.assertEqual(requests, [])
        (wt / "dirty.txt").unlink()

        self.env["HERDR_WORKSPACE_ID"] = "w2"
        out = self.youtrack_task("done", "t1")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertFalse(wt.exists())
        self.assertEqual(self.labels(), ["proj"])
        data = {"customFields": [{"name": "진행 상태", "$type": "StateIssueCustomField", "value": {"name": "배포 완료"}}]}
        self.assertEqual(requests, [
            ("POST", f"/youtrack/api/issues/{issue_id}?fields=customFields(name,value(name))", "Bearer perm:mock-token", data)
            for issue_id in ("PROJ-7", "PROJ-42")
        ])

    def test_done_keeps_workspace_after_youtrack_error_but_cleans_locally(self) -> None:
        requests, _, _ = self.mock_youtrack(state_config='done_state = "Done"\n', state_replies={
            "PROJ-7": {"status": 403, "body": {}},
            "PROJ-42": {"status": 200, "body": {"customFields": [{"name": "State", "value": {"name": "Done"}}]}},
            "PROJ-43": {"status": 200, "body": {"customFields": [{"name": "State", "value": {"name": "Open"}}]}},
        })
        self.use_herdr("w1", [{"workspace_id": "w1", "label": "proj"}])
        out = self.youtrack_task("new", "t1", "api", "--issue", "PROJ-7", "--issue", "PROJ-42", "--issue", "PROJ-43")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.env["HERDR_WORKSPACE_ID"] = "w2"

        out = self.youtrack_task("done", "t1")
        self.assertNotEqual(out.returncode, 0)
        self.assertIn("로컬 정리는 끝났습니다", out.stderr)
        self.assertIn("PROJ-7 상태를 'Done'로 변경 실패 (HTTP 403)", out.stderr)
        self.assertIn("PROJ-43 응답에서", out.stderr)
        self.assertIn("PROJ-42 상태를 'Done'로 변경", out.stdout)
        self.assertEqual(len(requests), 3)
        self.assertFalse((self.root / "worktrees/t1").exists())
        self.assertEqual(self.labels(), ["proj", "└ t1"])

    def test_done_skips_youtrack_without_state_or_linked_issues_or_when_remote_kept(self) -> None:
        requests, _, _ = self.mock_youtrack(with_token=False)
        out = self.youtrack_task("new", "linked", "--issue", "PROJ-7")
        self.assertEqual(out.returncode, 0, out.stderr)
        out = self.youtrack_task("done", "linked")
        self.assertEqual(out.returncode, 0, out.stderr)
        with (self.root / ".task.toml").open("a") as config:
            config.write('done_state = "Done"\n')
        wt, _ = self.pushed_task()
        out = self.youtrack_task("new", "t1", "api", "--issue", "PROJ-7")
        self.assertEqual(out.returncode, 0, out.stderr)
        out = self.youtrack_task("done", "t1")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("남김", out.stdout)
        self.assertFalse(wt.exists())
        out = self.youtrack_task("new", "unlinked", "--no-issue")
        self.assertEqual(out.returncode, 0, out.stderr)
        out = self.youtrack_task("done", "unlinked")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(requests, [])


if __name__ == "__main__":
    unittest.main()
