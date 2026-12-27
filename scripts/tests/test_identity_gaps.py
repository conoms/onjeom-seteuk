# -*- coding: utf-8 -*-
"""이름과 학번이 가려지지 않거나 답안이 다른 학생에게 이어지던 자리(등장인물 전부 가상)."""
import json
import sys
import unicodedata
import zipfile
from pathlib import Path

import pytest
from openpyxl import Workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import extract_sources  # noqa: E402
import prepare_activity as prep  # noqa: E402
import pseudonymize as ps  # noqa: E402
from verify_seteuk import find_name_intrusions  # noqa: E402

ROSTER = {"students": [
    {"학번": "10101", "이름": "김가상"}, {"학번": "10102", "이름": "이허구"},
    {"학번": "10103", "이름": "박미정"}, {"학번": "10104", "이름": "Kim Gasang"}]}
MAPPING = {"map": {"10101": "S-A1B2", "10102": "S-C3D4", "10104": "S-E5F6"}}


def mask(text, owner="10101", roster=ROSTER):
    return ps.pseudonymize_text(text, roster, MAPPING, owner_id=owner)[0]


def book(path, sheets):
    wb = Workbook()
    wb.remove(wb.active)
    for title, rows in sheets.items():
        ws = wb.create_sheet(title)
        for row in rows:
            ws.append(row)
    wb.save(path)
    return path


def hwpx(path, *paragraphs):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("Contents/section0.xml", '<s xmlns:hp="u">%s</s>' % "".join(paragraphs))
    return path


@pytest.mark.parametrize("written", [
    "이 허구", "이  허  구", "이허구(李虛構)", "이\u200b허구", unicodedata.normalize("NFD", "이허구")])
def test_name_variants_are_masked(written):
    out = mask(f"토론에서 {written}의 의견을 들었다.")
    assert "급우" in out and "허구" not in unicodedata.normalize("NFC", out)


@pytest.mark.parametrize("written", ["Kim Gasang", "kim gasang", "KimGasang"])
def test_english_name_is_masked(written):
    assert "gasang" not in mask(f"I agree with {written}.").lower()


def test_roster_marks_do_not_hide_the_name():
    roster = {"students": [{"학번": "10102", "이름": "이허구(전입)"}]}
    assert mask("이허구와 읽었다.", roster=roster).startswith("급우")


def test_ordinary_words_and_given_names_stay():
    text = "조사한 결과를 허구의 이야기와 견주어 7장과 1919년 기록에서 찾았다."
    assert mask(text) == text


def test_ids_are_masked_in_every_form():
    assert mask("10101, 1 0 1 0 1, 1학년 1반 1번").count("S-A1B2") == 3
    assert mask("10103 학생의 글") == "[학번] 학생의 글"  # 미제출 학생은 토큰이 없다


def test_year_is_not_a_four_digit_id():
    roster = {"students": [{"학번": "1919", "이름": "김가상"}]}
    assert mask("1919년의 만세운동", "1919", roster) == "1919년의 만세운동"
    assert "[학번]" in mask("번호는 1919 입니다", "1919", roster)


def test_tokens_always_contain_a_letter():
    roster = {"students": [{"학번": str(10000 + i), "이름": "김가상"} for i in range(300)]}
    tokens = ps.issue_tokens(roster, [s["학번"] for s in roster["students"]])["map"].values()
    assert not any(token[2:].isdigit() for token in tokens)


def test_reidentify_reaches_nested_evidence():
    assert ps.reidentify({"짝": [{"원문": "s-a1b2의 글"}]}, MAPPING) == {"짝": [{"원문": "10101의 글"}]}


@pytest.mark.parametrize("header", [("번호", "학번", "이름"), ("번호", "학번", "성명"), ("번호", "학 번", "이 름")])
def test_id_column_wins_over_number(tmp_path, header):
    path = book(tmp_path / "a.xlsx", {"1반": [header, (1, 10101, "김가상"), (2, 10102, "이허구")]})
    assert [s["학번"] for s in ps.detect_roster(path)["students"]] == ["10101", "10102"]


def test_grade_class_number_columns_become_ids(tmp_path):
    path = book(tmp_path / "a.xlsx", {"명단": [
        ("학년", "반", "번호", "이름"), (1, 1, 1, "김가상"), (None, None, 2, "이허구"), (1, 2, 1, "박미정")]})
    assert [s["학번"] for s in ps.detect_roster(path)["students"]] == ["10101", "10102", "10201"]


def test_korean_excel_csv_is_read(tmp_path):
    path = tmp_path / "명단.csv"
    path.write_bytes("학번,이름\n10101,김가상\n".encode("cp949"))
    assert ps.detect_roster(path)["students"][0]["이름"] == "김가상"


def test_sheet_named_after_a_student_is_not_shown():
    sheets = [("김가상", [["학번", "이름"], ["10101", "김가상"]]), ("1반", [["학번", "이름"], ["10102", "이허구"]])]
    assert ps._public_sheet_names(sheets, sheets) == ["시트 1", "1반"]


def test_final_text_check_sees_spaced_and_decomposed_names():
    assert find_name_intrusions("이 허구와 토론함.", ["이허구"]) == ["이허구"]
    assert find_name_intrusions(unicodedata.normalize("NFD", "이허구와 토론함."), ["이허구"]) == ["이허구"]
    assert find_name_intrusions("과정을 이수하고 조사한 결과를 정리함.", ["이수", "한결과"]) == []


@pytest.mark.parametrize("rows, students", [
    ([["번호", "이름", "총점"], [1, "김가상", 10], [2, "이허구", 9]], []),
    ([["번호", "이름", "비고"], [None, "박미정", "전출"], [2, "이허구", ""]], [{"학번": "10102", "이름": "이허구"}]),
    ([["학번", "이름", "총점"], ["10101", "김 가상", 10]], []),
    ([["채점표"], ["학번", "이름", "내용"], ["", "", "10점"], ["10101", "김가상", 9]], [])])
def test_inspect_headers_never_show_students(tmp_path, rows, students):
    path = book(tmp_path / "a.xlsx", {"1반": rows})
    shown = json.dumps(prep._inspect_xlsx_headers(path, "1반", students), ensure_ascii=False)
    assert "이름" in shown
    assert not any(name in shown for name in ("가상", "이허구", "박미정", "전출", "10101"))


@pytest.fixture
def activity(tmp_path):
    """사진 한 장, 출석번호나 이름만으로 저장한 파일, 손상된 파일이 섞인 한 반."""
    from PIL import Image
    root = tmp_path / "활동"
    folder = root / "1학년 1반"
    folder.mkdir(parents=True)
    book(root / "채점표.xlsx", {"1학년 1반": [
        ("학번", "이름", "총점"), ("10101", "김 가상", 10), ("10102", "이허구", 9),
        ("10103", "박미정", 8), ("10104", "최예시", 7), ("10105", "정모의", 7)]})
    Image.new("RGB", (40, 40), "white").save(folder / "10101_김가상.png")
    hwpx(folder / "10102_이허구.hwpx", "<hp:p><hp:t>이허구의 감상.</hp:t></hp:p>")
    hwpx(folder / "3_박미정.hwpx", "<hp:p><hp:t>박미정의 감상.</hp:t></hp:p>")
    hwpx(folder / "최예시.hwpx", "<hp:p><hp:t>최예시의 감상.</hp:t></hp:p>")
    (folder / "10105_정모의.hwpx").write_bytes(b"PK\x03\x04broken")
    scan = prep.scan_activity(root)
    result = prep.finalize_preparation(root, {
        "activity_name": "가상 활동", "evaluation_complete": True, "target_bytes": 700, "max_bytes": 760,
        "assignments": [{"source_id": s["source_id"], "roles": s["suggested_roles"], "class_label": s["class_label"]}
                        for s in scan["sources"]]})
    assert result["ok"] and "IDENTITY_CONFLICT" not in result["summary"]["확인코드"]  # '김 가상'과 '김가상'은 같다
    return root


def test_one_photo_or_broken_file_does_not_drop_the_rest(activity):
    out = prep.tokenize_answers_from_manifest(activity)
    assert out["텍스트토큰화건수"] == 3
    assert [s["유형"] for s in out["스캔마스킹필요"]] == ["image"]
    assert any("읽지 못한 파일 1개" in line for line in out["경고"])
    work = prep._work_dir(activity)
    assert set(ps.load_mapping(work / "매핑.json")["map"]) == {"10102", "10103", "10104"}
    text = (work / "토큰본.json").read_text(encoding="utf-8")
    assert not any(name in text for name in ("이허구", "박미정", "최예시"))


def test_page_belongs_to_the_student_at_the_top():
    students = ROSTER["students"]
    page = "감상문 김가상\n" + "내용 " * 200 + "친구 이허구와 토론했다."
    assert prep._match_student_in_text(page, students) == "10101"
    assert prep._match_student_in_text("1학년 1반 2번\n본문", students) == "10102"
    assert prep._match_student_in_text("김가상과 이허구", students) is None


def test_hwpx_table_text_is_not_repeated(tmp_path):
    path = hwpx(tmp_path / "a.hwpx", "<hp:p><hp:run><hp:t>제목</hp:t><hp:tbl><hp:p><hp:t>표 안 답안</hp:t></hp:p>"
                                     "</hp:tbl></hp:run></hp:p>")
    assert extract_sources.extract(path) == ("hwpx", "제목\n표 안 답안")


def test_docx_and_cp949_text_are_read(tmp_path):
    path = tmp_path / "a.docx"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", '<w:document xmlns:w="u"><w:body><w:p><w:r><w:t>첫 문단</w:t></w:r></w:p>'
                                        "<w:p><w:r><w:t>둘째</w:t><w:tab/><w:t>문단</w:t></w:r></w:p></w:body></w:document>")
    assert extract_sources.extract(path) == ("docx", "첫 문단\n둘째\t문단")
    text = tmp_path / "a.txt"
    text.write_bytes("김가상의 감상문".encode("cp949"))
    assert extract_sources.extract(text)[1] == "김가상의 감상문"


def test_html_keeps_text_outside_tables(tmp_path):
    path = tmp_path / "a.html"
    path.write_text("<style>.a{b:c}</style><p>감상 본문</p><table><tr><td>표</td></tr></table>", encoding="utf-8")
    assert extract_sources.extract(path)[1] == "감상 본문\n표"


@pytest.mark.parametrize("written", ["010-1234-5678", "010 1234 5678", "01012345678", "+82 10-1234-5678", "02-123-4567",
                                     "010–1234–5678", "010—1234—5678", "010－1234－5678", "02–123–4567", "—010-1234-5678—"])
def test_phone_numbers_are_masked(written):
    out = mask(f"문의는 {written}로 받았다.")
    assert "[전화번호]" in out and "5678" not in out and "4567" not in out
    assert any(code == "PHONE_LEAK" for _, code, _ in ps.scan_leak(written, ROSTER, "본문"))


@pytest.mark.parametrize("text", ["2026-10-12에 1,012명을 조사했다.", "값은 0.1234 5678이다.", "3-1234-5678번 책", "101-1234 문제",
                                  "1910–1945년", "2010–1234쪽", "그는 — 1945년에 — 돌아왔다."])
def test_ordinary_numbers_are_not_phone_numbers(text):
    assert "[전화번호]" not in mask(text)


@pytest.mark.parametrize("written", ["이.허.구", "이·허·구"])
def test_names_split_by_dots_are_masked(written):
    assert "허" not in mask(f"{written}의 의견을 들었다.")


def whole_grade(classes=2, size=6, grade=True):
    """한 시트에 여러 반이 이어진 명단. 반 칸은 병합되어 첫 줄에만 값이 있다."""
    rows = [["학년", "반", "학번", "이름"] if grade else ["반", "학번", "이름"]]
    for c in range(1, classes + 1):
        for n in range(1, size + 1):
            head = [2 if n == 1 else None, c if n == 1 else None] if grade else [f"{c}반" if n == 1 else None]
            rows.append([*head, f"2{c:02d}{n:02d}", "강나도라마바"[n - 1] + "가나다라마"[c] + "상허견본"[n % 4]])
    return rows


@pytest.mark.parametrize("grade", [True, False])
def test_one_sheet_roster_keeps_its_classes(tmp_path, grade):
    result = ps.detect_roster(book(tmp_path / "명단.xlsx", {"전체": whole_grade(grade=grade)}))
    assert [s["반"] for s in result["students"]] == ["2-1"] * 6 + ["2-2"] * 6


def test_elective_roster_is_not_split_by_home_class(tmp_path):
    result = ps.detect_roster(book(tmp_path / "명단.xlsx", {"물리A": whole_grade(classes=4, size=2)}))
    assert len(result["students"]) == 8 and not any(s.get("반") for s in result["students"])


def prepared_with(root, rows, class_label):
    book(root / "명단.xlsx", {"Sheet1": rows})
    source = prep.scan_activity(root)["sources"][0]
    prep.finalize_preparation(root, {
        "activity_name": "가상 활동", "opening_phrase": "가상 활동에서", "target_bytes": 300, "max_bytes": 760,
        "evaluation_complete": True,
        "assignments": [{"source_id": source["source_id"], "class_label": class_label,
                         "roles": ["population", "evaluation"]}]})
    prep.sync_roster_from_manifest(root)
    data = json.loads((root / "세특 결과" / "작업파일" / "명렬.json").read_text(encoding="utf-8"))
    return [s["반"] for s in data["students"]]


def test_blank_class_on_the_page_uses_the_roster_classes(tmp_path):
    assert prepared_with(tmp_path, whole_grade(), "전체") == ["2-1"] * 6 + ["2-2"] * 6


def test_class_typed_by_the_teacher_wins(tmp_path):
    assert set(prepared_with(tmp_path, whole_grade(), "2-3")) == {"2-3"}


def test_long_names_stay_and_unread_names_are_reported(tmp_path):
    long_name = "Alexandria Catherine Gasang-Heogu"
    book(tmp_path / "명단.xlsx", {"1반": [
        ["학번", "이름", "점수"], ["10101", long_name, 10], ["10102", "이허구", 9],
        ["10103", None, 8], ["10104", None, None]]})
    assert long_name in [s["이름"] for s in ps.detect_roster(tmp_path / "명단.xlsx")["students"]]
    warnings = prep.scan_activity(tmp_path)["sources"][0]["warnings"]
    assert any("이름을 읽지 못한 학생 1명" in w for w in warnings), warnings
