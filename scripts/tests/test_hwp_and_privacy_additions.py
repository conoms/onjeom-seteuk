# -*- coding: utf-8 -*-
"""hwp 읽기, 메시지에 @로 붙인 파일, 관찰 기록의 성을 뺀 이름, 줄이 나뉜 번호(모두 지어낸 자료)."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

import extract_sources  # noqa: E402
import prepare_activity as prep  # noqa: E402
import pseudonymize as ps  # noqa: E402
import read_hwp  # noqa: E402

FIXTURES = Path(__file__).with_name("fixtures")
ROSTER = {"students": [{"학번": "10101", "이름": "김서준"}, {"학번": "10102", "이름": "이하윤"},
                       {"학번": "10103", "이름": "오수정"}, {"학번": "10104", "이름": "남궁민재"}]}
MAPPING = {"map": {"10101": "S-AB12", "10102": "S-CD34"}}


# ── hwp ──

def test_hwp_reads_the_same_text_as_hwpx():
    hwp, hwpx = (extract_sources.extract(FIXTURES / f"가상_신청서.{kind}") for kind in ("hwp", "hwpx"))
    assert hwp[0] == "hwp" and hwpx[0] == "hwpx"
    assert hwp[1] == hwpx[1] and "신청합니다" in hwp[1]


def test_locked_and_broken_hwp_are_reported(tmp_path):
    data = (FIXTURES / "가상_신청서.hwp").read_bytes()
    ole = read_hwp._Ole(data)
    header = ole.children(ole.items[0])["fileheader"]
    at = data.index(ole.read(header)[:40]) + 36
    locked = tmp_path / "잠김.hwp"
    locked.write_bytes(data[:at] + bytes([data[at] | read_hwp.PASSWORD]) + data[at + 1:])
    with pytest.raises(extract_sources.UnsupportedFormatError, match="암호"):
        extract_sources.extract(locked)
    for size in (600, len(data) // 3, len(data) // 2):
        cut = tmp_path / "끊김.hwp"
        cut.write_bytes(data[:size])
        with pytest.raises((ValueError, extract_sources.UnsupportedFormatError)):
            extract_sources.extract(cut)
    old = tmp_path / "옛글.hwp"
    old.write_bytes(b"HWP Document File V3.00 \x1a\x01\x02\x03\x04\x05" + b"\0" * 64)
    with pytest.raises(extract_sources.UnsupportedFormatError, match="다시 저장"):
        extract_sources.extract(old)


def test_hwp_answers_go_through_the_whole_preparation(tmp_path):
    from openpyxl import Workbook
    book = Workbook()
    for row in (("학번", "이름", "총점"), ("10101", "김서준", 10), ("10102", "윤가람", 9)):
        book.active.append(row)
    book.active.title = "1학년 1반"
    book.save(tmp_path / "채점표.xlsx")
    (tmp_path / "1학년 1반").mkdir()
    shutil.copy(FIXTURES / "가상_신청서.hwp", tmp_path / "1학년 1반" / "10102_윤가람.hwp")
    scan = prep.scan_activity(tmp_path)
    result = prep.finalize_preparation(tmp_path, {
        "activity_name": "가상 활동", "evaluation_complete": True, "target_bytes": 700, "max_bytes": 760,
        "assignments": [{"source_id": s["source_id"], "roles": s["suggested_roles"], "class_label": s["class_label"]}
                        for s in scan["sources"]]})
    assert result["ok"]
    out = prep.tokenize_answers_from_manifest(tmp_path)
    assert out["텍스트토큰화건수"] == 1 and not out["경고"]
    text = (prep._work_dir(tmp_path) / "토큰본.json").read_text(encoding="utf-8")
    assert "신청합니다" in text and not any(v in text for v in ("윤가람", "010-0000-1201", "garam@example.com"))


# ── @로 붙인 파일 ──

def send(prompt, cwd, event="UserPromptSubmit"):
    got = subprocess.run([sys.executable, "-I", str(SCRIPTS / "pii_guard_hook.py"), "--skill"], capture_output=True, timeout=30,
                         input=json.dumps({"hook_event_name": event, "prompt": prompt, "cwd": str(cwd)}).encode("utf-8"))
    return json.loads(got.stdout.decode("utf-8"))


def test_attached_originals_are_blocked_before_sending(tmp_path, monkeypatch):
    root = tmp_path / "활동"
    (root / "1반 답안").mkdir(parents=True)
    for name in ("채점표.csv", "1반 답안/10101_김서준.hwp", "수행평가 안내.txt"):
        (root / name).write_text("x", encoding="utf-8")
    (tmp_path / "가계부.csv").write_text("x", encoding="utf-8")
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(root))
    for prompt in ("/onjeom @채점표.csv 로 써 줘", '@"1반 답안/10101_김서준.hwp" 읽어 줘', "@채점표.csv#L1-3", "(@채점표.csv)",
                   "파일은 @1반", f"@{(root / '채점표.csv').as_posix()}"):
        blocked = send(prompt, root)
        assert (blocked.get("decision") == "block") is (prompt != "파일은 @1반"), prompt
        assert "김서준" not in json.dumps(blocked, ensure_ascii=False)
    assert send('@"1반 답안/" 정리', root)["decision"] == "block"  # 폴더는 학생 이름이 든 파일 목록을 넣는다
    assert send("/onjeom @채점표.csv", root, "UserPromptExpansion")["decision"] == "block"
    for prompt in ('@"수행평가 안내.txt" 읽어 줘', "@없는파일.csv", "@../가계부.csv", "채점표.csv로 써 줘", "선생님 메일은 a@b.com"):
        assert send(prompt, root) == {}, prompt


# ── 관찰 기록의 성을 뺀 이름 ──

def memo(text, owner="10101"):
    return ps.pseudonymize_text(text, ROSTER, MAPPING, owner_id=owner, given_names=True)


@pytest.mark.parametrize("text, masked", [
    ("하윤이가 막힌 곳을 서준이 도움.", "급우가 막힌 곳을 S-AB12이 도움."),
    ("민재, 하윤과 역할을 나눔.", "급우, 급우과 역할을 나눔."),
    ("하윤 학생에게 질문함.", "급우 학생에게 질문함."),
    ("수정이가 글을 수정함.", "급우가 글을 수정함."),  # 흔한 낱말은 사람에게 쓰는 말이 붙을 때만
    ("초고를 수정하고 수정 방향을 설명함.", "초고를 수정하고 수정 방향을 설명함."),
])
def test_given_names_are_masked_in_teacher_notes(text, masked):
    assert memo(text)[0] == masked


def test_given_names_are_counted_and_answers_stay_as_written():
    assert ps.replaced_name_count(memo("하윤이가 돕고 민재가 정리함.")[1]) == 2
    text = "소설에서 하윤이가 떠난다."
    assert ps.pseudonymize_text(text, ROSTER, MAPPING, owner_id="10101")[0] == text


# ── 번호 ──

@pytest.mark.parametrize("text, masked", [
    ("010-1234-\n5678로 연락", "[전화번호]로 연락"), ("02-123-\n4567", "[전화번호]"),
    ("a.b@exam\nple.com", "[메일]"), ("ab@example.\ncom 끝", "[메일] 끝"), ("ab@example.com\n다음 줄", "[메일]\n다음 줄"),
    ("990101-1234567", "[주민등록번호]"), ("990101-\n2234567", "[주민등록번호]"),
    ("ISBN 9788936434267", "ISBN 9788936434267"), ("991301-1234567", "991301-1234567"),
    ("010-1234-5678\n2026", "[전화번호]\n2026"),
])
def test_numbers_split_over_lines_are_masked(text, masked):
    assert ps.pseudonymize_text(text, ROSTER, MAPPING)[0] == masked


def test_leak_scan_sees_resident_number():
    assert ("FAIL", "RESIDENT_LEAK") in {issue[:2] for issue in ps.scan_leak("990101-1234567", ROSTER, scope="본문")}
