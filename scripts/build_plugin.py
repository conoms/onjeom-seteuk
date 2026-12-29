#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Claude, ChatGPT(Codex), Antigravity에 설치하는 온점 플러그인 폴더를 만든다.

  python scripts/build_plugin.py <만들 폴더>

저장소의 스킬 파일을 그대로 복사하고 세 앱이 읽는 설정만 더한다. 시험 파일과 개인 기록은 넣지 않는다.
GitHub Actions가 시험을 통과한 새 버전을 이 스크립트로 만들어 plugin 가지에 올린다.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import setup_guard  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
NAME = "onjeom"  # 플러그인과 명령어 이름. 저장소 이름은 onjeom-seteuk이다
REPO_URL = "https://github.com/ghga20-ui/onjeom-seteuk"
SITE = "https://ghga20-ui.github.io/onjeom-seteuk/"
FILES = ("SKILL.md", "AGENTS.md", "LICENSE", "THIRD_PARTY_LICENSES.md", "pyproject.toml", "requirements.txt")
FOLDERS = ("scripts", "tools", "references", "wiki", "examples", "agents")
RECORDS = ("성장", "활동이력")
SKIP = {"tests", "__pycache__", "build_plugin.py"}
ABOUT = "서·논술형 답안과 교사의 채점 결과로 근거가 표시된 세특 초안을 만듭니다."
README = f"""# 온점

{ABOUT} 학생의 이름과 학번은 AI에 보내지 않고, 문장마다 학생 답안의 어느 부분을 근거로 했는지 표시합니다.

이 가지는 Claude, ChatGPT(Codex), Antigravity가 내려받는 플러그인입니다. `scripts/build_plugin.py`가 만들므로 직접 고치지 않습니다.
설치 방법과 사용법은 [온점 저장소]({REPO_URL})와 [소개 페이지]({SITE})에 있습니다.
"""
IN_REPO = re.compile(r'"~/\.claude/skills/seteuk-harness/scripts/pii_guard\.cmd( prompt)?"')
IN_PLUGIN = f'"${{CLAUDE_PLUGIN_ROOT}}"/skills/{NAME}/scripts/pii_guard.cmd'


def version() -> str:
    return re.search(r'^version = "([^"]+)"', (REPO / "pyproject.toml").read_text(encoding="utf-8"), re.M).group(1)


def skill() -> dict[str, bytes]:
    """스킬 파일. 성장 기록은 빈 양식만 넣는다."""
    out = {name: (REPO / name).read_bytes() for name in FILES}
    for folder in FOLDERS:
        for path in sorted((REPO / folder).rglob("*")):
            parts = path.relative_to(REPO).parts
            if path.is_dir() or SKIP & set(parts):
                continue
            if parts[0] == "wiki" and set(parts) & set(RECORDS) and not path.name.startswith("_"):
                continue
            out["/".join(parts)] = path.read_bytes()
    text, count = IN_REPO.subn(lambda m: f"'{IN_PLUGIN}{m.group(1) or ''}'", out["SKILL.md"].decode("utf-8"))
    if count != 2:
        raise SystemExit("SKILL.md에서 훅 경로를 찾지 못했습니다.")
    out["SKILL.md"] = text.encode("utf-8")
    return out


def settings() -> dict[str, dict]:
    """앱마다 읽는 설정 파일. Claude의 훅은 SKILL.md에 있어 온점을 부른 대화에서만 켜진다.

    다만 온점을 부르는 첫 메시지는 SKILL.md의 훅이 켜지기 전에 전송된다. 그 메시지에 @로 붙인 파일은
    hooks/hooks.json의 훅이 본다. 온점 명령어에만 반응하므로 다른 대화에는 영향이 없다.
    """
    about = {"name": NAME, "version": version(), "description": ABOUT, "author": {"name": "ghga20-ui"},
             "homepage": SITE, "repository": REPO_URL, "license": "MIT"}

    def group(host: str, **command: str) -> dict:
        return {"matcher": setup_guard.MATCHERS[host], "hooks": [{"type": "command", **command, "timeout": 10}]}

    return {
        ".claude-plugin/plugin.json": {**about, "displayName": "온점"},
        ".codex-plugin/plugin.json": {
            **about, "skills": "./skills/", "hooks": "./hooks/codex.json",
            "interface": {"displayName": "온점", "shortDescription": "서·논술형 평가 기반 세특", "longDescription": ABOUT,
                          "developerName": "ghga20-ui", "category": "Productivity", "websiteURL": SITE}},
        "hooks/hooks.json": {"hooks": {"UserPromptExpansion": [{
            "matcher": f"^({NAME}:)?{NAME}$",
            "hooks": [{"type": "command", "command": f"{IN_PLUGIN} prompt", "timeout": 20}]}]}},
        # Windows의 Codex는 훅을 cmd나 PowerShell로 실행한다. 두 곳에서 모두 통하는 모양으로 적는다.
        "hooks/codex.json": {"hooks": {"PreToolUse": [group(
            "codex", command=f'sh "${{PLUGIN_ROOT}}/skills/{NAME}/scripts/pii_guard.cmd" always',
            commandWindows=f'cmd /d /c "cd /d ${{PLUGIN_ROOT}}\\skills\\{NAME}\\scripts&&.\\pii_guard.cmd always"')]}},
        # git이 없는 컴퓨터에서는 내려받은 이 폴더를 그대로 Codex의 마켓플레이스로 등록한다.
        ".agents/plugins/marketplace.json": {"name": "onjeom", "interface": {"displayName": "온점"}, "plugins": [
            {"name": NAME, "source": {"source": "local", "path": "./"}, "category": "Productivity",
             "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"}}]},
        ".antigravity-plugin/plugin.json": {"$schema": "https://antigravity.google/schemas/v1/plugin.json", **about, "displayName": "온점"},
        # 훅은 플러그인 폴더에서 실행된다. Windows의 cmd는 앞쪽을, 맥과 리눅스의 sh는 뒤쪽을 실행한다.
        "hooks.json": {"seteuk-pii-guard": {"PreToolUse": [group("antigravity", command=f"cd skills/{NAME}/scripts && (.\\pii_guard.cmd always || sh ./pii_guard.cmd always)")]}},
    }


def build(target: Path) -> None:
    files = {f"skills/{NAME}/{rel}": data for rel, data in skill().items()}
    files.update({rel: (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8") for rel, value in settings().items()})
    files["README.md"], files["LICENSE"] = README.encode("utf-8"), (REPO / "LICENSE").read_bytes()
    files[".gitattributes"] = b"* -text\n"  # 받는 컴퓨터에서 줄바꿈이 바뀌면 훅이 실행되지 않는다
    for rel, data in files.items():
        path = target / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        if rel.endswith((".sh", "pii_guard.cmd")):
            path.chmod(0o755)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    build(Path(sys.argv[1]))
    print(f"온점 {version()} 플러그인을 만들었습니다: {sys.argv[1]}")
