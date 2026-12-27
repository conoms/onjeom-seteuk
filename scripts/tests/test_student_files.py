# -*- coding: utf-8 -*-
"""학생별 파일로 받은 답안을 준비실에서 묶고 명단의 학생에게 잇는 계약."""
import json
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from openpyxl import Workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import prepare_activity as pa

NAMES = ["김가상", "이나래", "박다온", "최라온", "정마루", "강바다"]
CLASS1 = [(f"101{i:02d}", name) for i, name in enumerate(NAMES, 1)]
CLASS2 = [("10201", "윤하나"), ("10202", "임두리"), ("10203", "장세찬"), ("10204", "김가상")]


def activity(root: Path, files, classes=(CLASS1,)) -> Path:
    wb = Workbook()
    wb.remove(wb.active)
    for number, students in enumerate(classes, 1):
        ws = wb.create_sheet(f"1학년 {number}반")
        ws.append(["학번", "이름", "총점"])
        for sid, name in students:
            ws.append([sid, name, 10])
    wb.save(root / "채점표.xlsx")
    for name in files:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("근거를 두 가지로 나누어 설명함", encoding="utf-8")
    return root


def config(root: Path, picks=None, only=None) -> dict:
    scan = pa.scan_activity(root)
    labels = {s["class_label"] for s in scan["sources"] if s["class_label"]}
    fallback = labels.pop() if len(labels) == 1 else "전체"
    return {"activity_name": "글쓰기", "target_bytes": 600, "max_bytes": 700, "evaluation_complete": True,
            "file_students": picks or {},
            "assignments": [{"source_id": s["source_id"], "class_label": s["class_label"] or fallback,
                             "roles": ["population", "evaluation"] if s["kind"] == "table-sheet" else ["answer"]}
                            for s in scan["sources"] if only is None or only(s)]}


def match(root: Path, picks=None) -> dict:
    return pa.match_answers(pa.scan_activity(root, include_private=True), config(root, picks))


def owners(root: Path) -> dict:
    manifest = pa._load_local_manifest(root)
    return {s["출처"]: (item["반"], s["학번"]) for item in manifest["자료배정"] if "answer" in item["roles"]
            for s in item["학생"]}


def groups(root: Path) -> list:
    return [(s["class_label"], s["file_count"]) for s in pa.scan_activity(root)["sources"]
            if s["kind"] == "individual-files"]


@pytest.mark.parametrize("pattern", [
    "{name}.txt", "제안서 쓰기 - {name}.txt", "수행평가_{name}.txt", "{name}({sid}).txt", "{sid}_독서비평_{name}.txt",
    "1학년 1반 {number}번 {name}.txt", "{number}_{name}.txt", "1-1-{number} {name}.txt", "{sid} {name}/제출.txt",
])
def test_every_naming_style_becomes_one_row_and_links_everyone(tmp_path, pattern):
    files = [pattern.format(sid=sid, name=name, number=int(sid[-2:])) for sid, name in CLASS1]
    activity(tmp_path, files)
    assert [count for _, count in groups(tmp_path)] == [6]
    result = match(tmp_path)
    assert (result["population"], result["linked"], result["files"]) == (6, 6, [])
    assert pa.finalize_preparation(tmp_path, config(tmp_path))["ready"]
    assert owners(tmp_path) == {path: ("1-1", sid) for path, (sid, _) in zip(files, CLASS1)}
    assert pa.tokenize_answers_from_manifest(tmp_path)["텍스트토큰화건수"] == 6


def test_title_that_differs_per_student_is_not_a_name_conflict(tmp_path):
    titles = ["운수좋은날", "메밀꽃필무렵", "광장", "날개", "삼대", "무정"]
    activity(tmp_path, [f"{sid}_{title}_{name}.txt" for (sid, name), title in zip(CLASS1, titles)])
    assert match(tmp_path)["files"] == []


def test_unclear_files_wait_for_the_teacher(tmp_path):
    files = [f"{name}.txt" for _, name in CLASS1[:4]] + ["10105_강바다.txt", "10199_홍길동.txt", "제출.txt"]
    activity(tmp_path, files)
    result = match(tmp_path)
    assert result["linked"] == 4
    assert {f["path"]: (f["reason"], f["later"]) for f in result["files"]} == {
        "10105_강바다.txt": (pa.MISMATCH, False), "10199_홍길동.txt": (pa.NOT_LISTED, False),
        "제출.txt": (pa.NOT_FOUND, False)}
    blocked = pa.finalize_preparation(tmp_path, config(tmp_path))
    assert not blocked["ready"]
    assert {"IDENTITY_CONFLICT", "ROSTER_EXTERNAL_STUDENT", "UNMAPPABLE_ANSWER"} <= set(blocked["summary"]["확인코드"])

    picks = {"10105_강바다.txt": "10106", "10199_홍길동.txt": pa.EXCLUDED, "제출.txt": "10105"}
    done = pa.finalize_preparation(tmp_path, config(tmp_path, picks))
    assert done["ready"] and done["summary"]["반별현황"][0]["미제출추정"] == 0
    linked = owners(tmp_path)
    assert linked["10105_강바다.txt"] == ("1-1", "10106") and linked["제출.txt"] == ("1-1", "10105")
    assert "10199_홍길동.txt" not in linked
    assert pa._load_local_manifest(tmp_path)["학생선택"] == picks
    assert pa.tokenize_answers_from_manifest(tmp_path)["텍스트토큰화건수"] == 6
    safe = (pa._work_dir(tmp_path) / pa.SAFE_SUMMARY_NAME).read_text(encoding="utf-8")
    assert not any(text in safe for sid, name in CLASS1 for text in (sid, name)) and "홍길동" not in safe


def test_two_classes_split_and_same_name_is_never_guessed(tmp_path):
    activity(tmp_path, [f"{name}.txt" for _, name in CLASS1 + CLASS2[:3]], (CLASS1, CLASS2))
    result = match(tmp_path)
    assert (result["population"], result["linked"]) == (10, 8)
    assert [(f["path"], f["reason"]) for f in result["files"]] == [("김가상.txt", pa.SAME_NAME)]
    pa.finalize_preparation(tmp_path, config(tmp_path, {"김가상.txt": "10204"}))
    linked = owners(tmp_path)
    assert linked["김가상.txt"] == ("1-2", "10204")  # 고른 학생의 반으로 옮긴다
    assert linked["이나래.txt"] == ("1-1", "10102") and linked["윤하나.txt"] == ("1-2", "10201")
    previous = pa.scan_activity(tmp_path)["previous"]["assignments"]
    assert {item["class_label"] for item in previous} == {"1-1", "1-2"}


def test_same_name_in_class_folders_is_clear(tmp_path):
    activity(tmp_path, ["1-1/김가상.txt", "1-2/김가상.txt"], (CLASS1, CLASS2))
    assert match(tmp_path)["files"] == []
    pa.finalize_preparation(tmp_path, config(tmp_path))
    assert owners(tmp_path) == {"1-1/김가상.txt": ("1-1", "10101"), "1-2/김가상.txt": ("1-2", "10204")}


def test_class_bundles_and_guides_stay_separate(tmp_path):
    activity(tmp_path, [*(f"{n}반 답안.txt" for n in range(1, 7)), "활동지.txt", "10101-10130.txt"])
    assert groups(tmp_path) == []


def test_numbered_files_without_names_are_one_row(tmp_path):
    activity(tmp_path, [f"제출물({n}).txt" for n in range(1, 7)])
    assert groups(tmp_path) == [("", 6)]
    assert len(match(tmp_path)["files"]) == 6


def test_unknown_scans_go_to_the_masking_screen(tmp_path):
    pymupdf = pytest.importorskip("pymupdf")
    activity(tmp_path, [])
    for number in range(1, 7):
        doc = pymupdf.open()
        doc.new_page()
        (tmp_path / f"스캔_{number:03d}.pdf").write_bytes(doc.tobytes())
    result = match(tmp_path)
    assert len(result["files"]) == 6 and all(f["later"] for f in result["files"])
    done = pa.finalize_preparation(tmp_path, config(tmp_path))
    row = done["summary"]["반별현황"][0]
    assert done["ready"] and row["학생미정답안"] == 6 and row["미제출추정"] is None


def test_student_folders_keep_page_order(tmp_path):
    activity(tmp_path, [])
    for sid, name in CLASS1[:2]:
        for page in (1, 2, 10):
            path = tmp_path / f"{sid} {name}" / f"IMG_{page}.jpg"
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b"x")
    assert groups(tmp_path) == [("1-1", 6)]
    pa.finalize_preparation(tmp_path, config(tmp_path))
    item = next(i for i in pa._load_local_manifest(tmp_path)["자료배정"] if "answer" in i["roles"])
    pages = [p.relative_to(tmp_path).as_posix() for p in pa._scan_files(tmp_path, item)[1]]
    assert pages == [f"{sid} {name}/IMG_{page}.jpg" for sid, name in CLASS1[:2] for page in (1, 2, 10)]


def test_match_api_needs_token_and_scan_hides_students(tmp_path):
    activity(tmp_path, [f"{name}.txt" for _, name in CLASS1])
    server = pa._PreparationServer(("127.0.0.1", 0), tmp_path, "seteuk-test")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"

    def post(token):
        request = urllib.request.Request(f"{base}/api/match", json.dumps(config(tmp_path)).encode("utf-8"),
                                         {"Content-Type": "application/json", "X-Seteuk-Token": token})
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.loads(response.read())

    try:
        scan = json.loads(urllib.request.urlopen(f"{base}/api/scan?token=seteuk-test", timeout=10).read())
        assert scan["file_students"] == {} and all("_students" not in s for s in scan["sources"])
        assert post("seteuk-test")["linked"] == 6
        with pytest.raises(urllib.error.HTTPError):
            post("wrong")
    finally:
        server.shutdown()
        server.server_close()
