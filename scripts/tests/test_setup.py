# -*- coding: utf-8 -*-
"""준비 스크립트와 플러그인 검증. 모두 가짜 사용자 폴더에서 돌리므로 실제 설정은 바뀌지 않는다."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))
import build_plugin  # noqa: E402
import prepare_activity  # noqa: E402
import setup  # noqa: E402
import setup_guard  # noqa: E402

NAME = "seteuk-harness"  # 기록 폴더와 예전 설치 자리의 이름


@pytest.fixture(scope="module")
def plugin(tmp_path_factory):
    folder = tmp_path_factory.mktemp("플러그인 폴더") / "설치 (1)"
    build_plugin.build(folder)
    return folder


@pytest.fixture
def home(tmp_path, monkeypatch, plugin):
    folder = tmp_path / "홍 길동"
    folder.mkdir()
    for key in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(key, str(folder))
    for key in ("CLAUDE_CONFIG_DIR", "CODEX_HOME"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(setup, "SOURCE", plugin / "skills" / build_plugin.NAME)
    monkeypatch.setattr(setup, "newer", lambda _now: None)
    return folder


def old_install(place, host="codex"):
    """예전 설치 프로그램이 남긴 폴더와 훅 등록."""
    files = {"SKILL.md": "예전 판", f"scripts/{setup_guard.HOOK_NAME}": "x"}
    for rel, text in files.items():
        (place / rel).parent.mkdir(parents=True, exist_ok=True)
        (place / rel).write_text(text, encoding="utf-8")
    (place / setup.MARK).write_text(json.dumps({"버전": "0.3.0", "파일": {rel: "" for rel in files}}, ensure_ascii=False), encoding="utf-8")
    assert setup_guard.register(host, place / "scripts" / setup_guard.HOOK_NAME, quiet=True) == 0


# 준비 ───────────────────────────────────────
def test_growth_records_live_outside_the_plugin(home, plugin, capsys):
    """플러그인을 업데이트하거나 지워도 성장 기록이 남고, 예전 폴더의 기록도 이어받는다."""
    old = home / ".gemini" / "config" / "skills" / NAME / "wiki" / "성장"
    old.mkdir(parents=True)
    (old / "규칙개정.md").write_text("예전 기록", encoding="utf-8")
    assert setup.main([]) == 0
    out, wiki = capsys.readouterr().out, home / f".{NAME}" / "wiki"
    assert f"성장 기록 폴더: {wiki.as_posix()}\n" in out and "파이썬: " in out
    assert plugin not in wiki.parents
    assert (wiki / "성장" / "규칙개정.md").read_text(encoding="utf-8") == "예전 기록"
    assert (wiki / "활동이력" / "_템플릿.md").is_file()

    (wiki / "성장" / "규칙개정.md").write_text("새로 승인한 규칙", encoding="utf-8")
    assert setup.main([]) == 0
    assert (wiki / "성장" / "규칙개정.md").read_text(encoding="utf-8") == "새로 승인한 규칙"


def test_new_version_and_old_install_are_announced(home, monkeypatch, capsys):
    monkeypatch.setattr(setup, "newer", lambda _now: "9.9.9")
    place = home / ".agents" / "skills" / NAME
    old_install(place)
    setup.main([])
    out = capsys.readouterr().out
    assert "새 버전 9.9.9" in out and str(place) in out
    assert (place / "SKILL.md").is_file()  # 알리기만 하고 지우지 않는다


def test_remove_clears_old_install_only(home, capsys):
    own = {"hooks": {"PreToolUse": [{"matcher": "X", "hooks": [{"type": "command", "command": "기존 훅"}]}]}}
    codex = home / ".codex" / "hooks.json"
    codex.parent.mkdir()
    codex.write_text(json.dumps(own, ensure_ascii=False), encoding="utf-8")
    place = home / ".agents" / "skills" / NAME
    old_install(place)
    (place / "내 메모.txt").write_text("지우면 안 됨", encoding="utf-8")
    (place / "wiki" / "성장").mkdir(parents=True)
    (place / "wiki" / "성장" / "문체관찰.md").write_text("승인한 규칙", encoding="utf-8")
    assert setup.main(["remove"]) == 0
    assert not (place / "SKILL.md").exists() and (place / "내 메모.txt").is_file()
    assert json.loads(codex.read_text(encoding="utf-8")) == own
    assert (home / f".{NAME}" / "wiki" / "성장" / "문체관찰.md").read_text(encoding="utf-8") == "승인한 규칙"


def test_git_folder_and_links_are_left_alone(home):
    mine = home / ".claude" / "skills" / NAME
    old_install(mine)
    (mine / ".git").mkdir()
    link = home / ".gemini" / "config" / "skills" / NAME
    link.parent.mkdir(parents=True)
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(mine), str(link))
    else:
        link.symlink_to(mine, target_is_directory=True)
    assert not setup.ours(mine) and not setup.ours(link)
    assert setup.main(["remove"]) == 0
    assert (mine / "SKILL.md").is_file() and os.path.samefile(link, mine)


# 플러그인 ─────────────────────────────────────
def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_plugin_describes_one_version_to_every_app(plugin):
    manifests = [load(plugin / f".{app}-plugin" / "plugin.json") for app in ("claude", "codex", "antigravity")]
    assert {(m["name"], m["version"]) for m in manifests} == {(build_plugin.NAME, build_plugin.version())}
    for where in (".claude-plugin", ".agents/plugins"):
        market = load(REPO / where / "marketplace.json")
        assert market["name"] == "onjeom"
        assert [p["name"] for p in market["plugins"]] == [build_plugin.NAME]
        source = market["plugins"][0]["source"]
        assert source.get("ref") == "plugin" or source["url"].endswith("/refs/heads/plugin")
    # 저장소에 두면 git으로 받은 스킬 폴더가 플러그인으로 바뀌어 명령 이름이 달라진다
    assert not (REPO / ".claude-plugin" / "plugin.json").exists()


def test_plugin_runs_only_when_called_by_name(plugin):
    """세특과 상관없는 대화에서 저절로 켜져 파일을 막지 않는다."""
    skill = plugin / "skills" / build_plugin.NAME
    front = (skill / "SKILL.md").read_text(encoding="utf-8").split("---")[1]
    assert "\nname: onjeom\n" in front and "\ndisable-model-invocation: true\n" in front
    assert f'"${{CLAUDE_PLUGIN_ROOT}}"/skills/{build_plugin.NAME}/scripts/pii_guard.cmd' in front
    assert "allow_implicit_invocation: false" in (skill / "agents" / "openai.yaml").read_text(encoding="utf-8")
    assert front.count("${CLAUDE_PLUGIN_ROOT}") == 2 and "~/.claude" not in front
    # Claude가 저절로 읽는 파일이다. 온점 명령어에만 반응해야 다른 대화에 영향을 주지 않는다
    (event, groups), = load(plugin / "hooks" / "hooks.json")["hooks"].items()
    assert event == "UserPromptExpansion"
    assert [bool(re.search(groups[0]["matcher"], name)) for name in ("onjeom:onjeom", "onjeom", "compact")] == [True, True, False]


def test_personal_records_are_never_distributed(plugin):
    skill = plugin / "skills" / build_plugin.NAME
    for part in setup.RECORDS:
        assert [p.name for p in (skill / "wiki" / part).iterdir()] == ["_템플릿.md"]
    names = {p.name for p in plugin.rglob("*")}
    assert not names & {"tests", "__pycache__", "build_plugin.py", ".git"}
    assert (skill / "examples").is_dir()


@pytest.mark.parametrize("app", ["codex", "antigravity"])
def test_plugin_hook_command_blocks_canary(plugin, app, home, tmp_path, monkeypatch):
    """앱이 실행하는 모양 그대로 훅 명령을 돌린다."""
    monkeypatch.setattr(setup_guard.tempfile, "gettempdir", lambda: str(tmp_path))
    windows = os.name == "nt"
    if app == "codex":
        entry = load(plugin / "hooks" / "codex.json")["hooks"]["PreToolUse"][0]["hooks"][0]
        command = entry["commandWindows" if windows else "command"].replace("${PLUGIN_ROOT}", str(plugin))
        runs = [f'cmd.exe /C "{command}"', ["powershell", "-NoProfile", "-Command", command]] if windows else [["sh", "-lc", command]]
        cwd = tmp_path
    else:
        command = load(plugin / "hooks.json")["seteuk-pii-guard"]["PreToolUse"][0]["hooks"][0]["command"]
        runs, cwd = [["cmd.exe", "/C", command] if windows else ["sh", "-c", command]], plugin
    for path, blocked in ((setup_guard.canary(), True), (tmp_path / "a.txt", False)):
        ask = ({"tool_name": "Read", "tool_input": {"file_path": str(path)}} if app == "codex"
               else {"toolCall": {"name": "read_file", "args": {"Path": str(path)}}})
        for run in runs:
            got = subprocess.run(run, input=json.dumps({**ask, "cwd": str(tmp_path)}, ensure_ascii=False).encode("utf-8"),
                                 capture_output=True, cwd=cwd, timeout=60)
            assert got.returncode == 0 and (b'"deny"' in got.stdout) is blocked, (run, got.stdout, got.stderr)


def test_first_steps_are_not_blocked_by_the_hook(plugin, home, tmp_path):
    """준비 명령과 점검 명령은 절대 경로로 불러도 실행된다. 막히면 매번 첫 단계에서 멈춘다."""
    scripts = (plugin / "skills" / build_plugin.NAME / "scripts").as_posix()
    for command in (f'"{scripts}/setup.cmd"', f'& "{scripts}/setup.cmd"', f'sh "{scripts}/setup.sh"', f'& "{scripts}/setup.cmd" remove',
                    f'python "{scripts}/setup_guard.py" check', f'"C:/사용자/python.exe" "{scripts}/setup_guard.py" check'):
        ask = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(tmp_path)}
        got = subprocess.run([sys.executable, "-I", f"{scripts}/{setup_guard.HOOK_NAME}", "--skill"],
                             input=json.dumps(ask, ensure_ascii=False).encode("utf-8"), capture_output=True, timeout=60)
        assert b"deny" not in got.stdout, (command, got.stdout.decode("utf-8"))
    canary = setup_guard.canary()
    check = f'python "{scripts}/setup_guard.py" check'
    for command in (f'{check}; cat "{canary.as_posix()}"', f'{check} && cat {canary.name}', f'cat {canary.name} | {check}'):
        ask = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(canary.parent)}
        got = subprocess.run([sys.executable, "-I", f"{scripts}/{setup_guard.HOOK_NAME}", "--skill"],
                             input=json.dumps(ask, ensure_ascii=False).encode("utf-8"), capture_output=True, timeout=60)
        assert b"deny" in got.stdout, command


def test_check_in_plugin_never_asks_to_register(plugin, home):
    """훅이 플러그인에 들어 있으므로 등록을 권하면 같은 훅이 두 번 돈다."""
    got = subprocess.run([sys.executable, "-I", str(plugin / "skills" / build_plugin.NAME / "scripts" / "setup_guard.py"), "check"], capture_output=True, timeout=60)
    out = got.stdout.decode("utf-8")
    assert "register" not in out and "설정 > Hooks" in out


# 훅 등록(git으로 받아 쓸 때) ──────────────────────────
def test_register_repairs_entry_pointing_to_missing_files(home, tmp_path):
    (home / ".codex").mkdir()
    path = home / ".codex" / "hooks.json"
    dead = f'python -I "{(tmp_path / "없는 곳" / setup_guard.HOOK_NAME).as_posix()}"'
    group = {"matcher": "Bash", "hooks": [{"type": "command", "command": dead}]}
    path.write_text(json.dumps({"hooks": {"PreToolUse": [group]}}, ensure_ascii=False), encoding="utf-8")
    assert not setup_guard.registered("codex")
    assert setup_guard.main(["register", "--host", "codex"]) == 0
    groups = json.loads(path.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
    assert len(groups) == 1 and setup_guard.registered("codex")


def test_check_tells_whether_only_approval_is_left(home, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(setup_guard.tempfile, "gettempdir", lambda: str(tmp_path))
    setup_guard.main(["check"])
    assert "register --host codex" in capsys.readouterr().out
    setup_guard.main(["register", "--host", "codex"])
    capsys.readouterr()
    setup_guard.main(["check"])
    out = capsys.readouterr().out
    assert "register --host codex" not in out and "설정 > Hooks" in out


def test_setup_scripts_keep_their_line_endings(plugin):
    for root in (REPO, plugin / "skills" / build_plugin.NAME):
        cmd, sh = (root / "scripts" / "setup.cmd").read_bytes(), (root / "scripts" / "setup.sh").read_bytes()
        assert cmd.isascii() and cmd.count(b"\n") == cmd.count(b"\r\n")
        assert b"\r" not in sh + (root / "scripts" / "setup_call.txt").read_bytes()


def test_practice_material_columns_are_suggested():
    folder = REPO / "examples" / "환경 문제 해결 제안서 쓰기"
    details = [{"roles": roles, "열목록": prepare_activity._inspect_xlsx_headers(folder / f"{name}.xlsx", "1반")}
               for name, roles in (("제안서 답안", ["answer"]), ("제안서 채점표", ["population", "evaluation"]))]
    got = prepare_activity._suggest_columns(details)
    assert got["총점"]["이름"].startswith("합계") and got["답안"]["이름"] == "답안"
    assert [c["이름"].split("(")[0].strip() for c in got["요소"]] == ["문제 분석", "해결 방안", "글 구성"]
