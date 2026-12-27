#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""온점을 쓸 준비를 하고, 이 컴퓨터에서 쓸 파이썬과 성장 기록 폴더를 알려 준다.

setup.cmd(Windows)와 setup.sh(macOS, Linux)가 전용 파이썬을 마련한 뒤 이 파일을 실행한다.

  (인자 없음)  꾸러미를 확인하고 성장 기록 폴더를 마련한다. 새 버전이 있으면 알린다.
  remove       플러그인이 되기 전에 설치한 스킬 폴더와 훅 등록을 지운다. 성장 기록은 남긴다.

성장 기록은 플러그인 폴더 밖의 ~/.seteuk-harness/wiki에 둔다. 플러그인을 업데이트하거나 지워도 남고
Claude, ChatGPT, Antigravity가 함께 쓴다.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import setup_guard  # noqa: E402

SOURCE = Path(os.path.abspath(__file__)).parents[1]
NAME = "seteuk-harness"  # 기록 폴더와 예전 설치 자리의 이름. 플러그인과 명령어 이름은 onjeom이다
REPO = "onjeom-seteuk"
RAW = f"https://raw.githubusercontent.com/ghga20-ui/{REPO}/plugin/skills/onjeom/pyproject.toml"
GUIDE = f"https://ghga20-ui.github.io/{REPO}/install.md"
MARK = ".설치정보.json"  # 예전 설치 프로그램이 복사한 폴더에 남긴 표시
RECORDS = ("성장", "활동이력")


def base() -> Path:
    return Path.home() / f".{NAME}"


def version(text: str) -> str:
    return re.search(r'^version = "([^"]+)"', text, re.M).group(1)


# 준비 ───────────────────────────────────────
def packages() -> None:
    """전용 파이썬에만 꾸러미를 넣는다. 다른 파이썬은 바꾸지 않는다."""
    if not Path(os.path.realpath(sys.executable)).is_relative_to(os.path.realpath(base())):
        return
    wanted = SOURCE / "requirements.txt"
    done, now = base() / "python" / ".꾸러미", hashlib.sha256(wanted.read_bytes()).hexdigest()
    if done.is_file() and done.read_text(encoding="ascii") == now:
        return
    got = subprocess.run([sys.executable, "-I", "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "--no-warn-script-location",
                          "--only-binary", ":all:", "-r", str(wanted)], capture_output=True)
    if got.returncode:
        sys.stderr.write(got.stderr.decode("utf-8", "replace")[-600:])
        raise SystemExit("필요한 꾸러미를 받지 못했습니다. 인터넷 연결이나 학교 통신망의 차단(pypi.org)을 확인한 뒤 다시 실행하세요.")
    done.write_text(now, encoding="ascii")


def old_places() -> list[Path]:
    """플러그인이 되기 전에 스킬을 두던 자리."""
    roots = [setup_guard.config_path("claude").parent, *(Path.home() / r for r in (".codex", ".agents", ".gemini/config"))]
    return [root / "skills" / NAME for root in roots]


def records() -> Path:
    """성장 기록 폴더. 예전 스킬 폴더에 쌓인 기록 가운데 아직 없는 것을 옮겨 적는다."""
    wiki = base() / "wiki"
    for part in RECORDS:
        (wiki / part).mkdir(parents=True, exist_ok=True)
        for place in [SOURCE, *old_places()]:
            for path in sorted((place / "wiki" / part).glob("*")):
                to = wiki / part / path.name
                if path.is_file() and not path.name.startswith("_") and not to.exists():
                    shutil.copy2(path, to)
        form = SOURCE / "wiki" / part / "_템플릿.md"
        if not (wiki / part / form.name).is_file() or (wiki / part / form.name).read_bytes() != form.read_bytes():
            shutil.copyfile(form, wiki / part / form.name)
    return wiki


def newer(now: str) -> str | None:
    """배포된 새 버전. 확인하지 못하면 지금 버전으로 계속한다."""
    try:
        with urllib.request.urlopen(RAW, timeout=5) as got:
            new = version(got.read().decode("utf-8"))
    except (OSError, AttributeError, UnicodeDecodeError):
        return None
    number = lambda text: [int(x) for x in re.findall(r"\d+", text)]  # noqa: E731
    return new if number(new) > number(now) else None


def prepare() -> int:
    packages()
    wiki, now = records(), version((SOURCE / "pyproject.toml").read_text(encoding="utf-8"))
    print(f"온점 {now} 준비 완료")
    print(f"파이썬: {setup_guard.python_path()}")
    print(f"성장 기록 폴더: {wiki.as_posix()}")
    if (SOURCE / ".git").exists():
        print("git으로 받은 폴더입니다. 업데이트는 git pull로 합니다.")
        return 0
    new = newer(now)
    if new:
        print(f"새 버전 {new}이 있습니다(지금 {now}). 사용자가 승인하면 {GUIDE}의 '업데이트'를 따르세요.")
    left = [str(place) for place in old_places() if ours(place)]
    if left:
        print("예전 방식으로 설치한 온점이 남아 있습니다: " + ", ".join(left))
        print("쓰는 앱마다 플러그인을 설치했는지 사용자에게 확인하고, 승인받아 같은 준비 명령 뒤에 remove를 붙여 실행하면 지워집니다.")
    return 0


# 예전 설치 지우기 ──────────────────────────────
def ours(place: Path) -> bool:
    """예전 설치 프로그램이 복사한 폴더인가. git으로 받은 폴더와 링크는 건드리지 않는다."""
    linked = os.path.realpath(place) != os.path.join(os.path.realpath(place.parent), place.name)
    return (place / MARK).is_file() and not linked and not (place / ".git").exists()


def remove() -> int:
    records()
    for place in filter(ours, old_places()):
        for host in setup_guard.MATCHERS:
            setup_guard.unregister(host, place / "scripts" / setup_guard.HOOK_NAME)
        for rel in [*json.loads((place / MARK).read_text(encoding="utf-8"))["파일"], MARK]:
            (place / rel).unlink(missing_ok=True)
        for folder in sorted((p for p in [place, *place.rglob("*")] if p.is_dir()), key=lambda p: -len(p.parts)):
            if folder.name == "__pycache__":
                shutil.rmtree(folder)
            elif not any(folder.iterdir()):
                folder.rmdir()
        print(f"지웠습니다: {place}")
    print(f"성장 기록은 남겨 두었습니다: {base() / 'wiki'}")
    return 0


def main(argv: list[str]) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    if argv not in ([], ["remove"]):
        print(__doc__)
        return 2
    return remove() if argv else prepare()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
