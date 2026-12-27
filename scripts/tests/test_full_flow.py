# -*- coding: utf-8 -*-
"""준비부터 확정본, 파기까지 공식 명령을 차례로 이어 돌리는 시험(등장인물 전부 가상).

단계마다 따로 시험하면 앞 단계의 출력과 뒷 단계의 입력이 어긋나도 드러나지 않는다.
여기서는 모델이 쓸 초안만 묶음의 구절로 지어내고, 나머지는 문서에 적힌 명령을 그대로 실행한다.
"""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from openpyxl import Workbook, load_workbook

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))
import prepare_activity  # noqa: E402

EXAMPLE = SCRIPTS.parent / "examples" / "환경 문제 해결 제안서 쓰기"
OPENING = "제안서 쓰기 활동에서"


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
    return path


class Activity:
    """활동 폴더 하나. 명령을 실행할 때마다 화면 출력에 실명과 학번이 없는지 본다."""

    def __init__(self, root: Path, students: dict[str, str]):
        self.root, self.students = root, students
        self.out = root / "세특 결과"
        self.work = self.out / "작업파일"
        self.state = self.work / "세특작성상태.json"

    def run(self, script, *args, code=0):
        proc = subprocess.run([sys.executable, str(SCRIPTS / f"{script}.py"), *map(str, args)],
                              capture_output=True, text=True, encoding="utf-8")
        shown = proc.stdout + proc.stderr
        assert proc.returncode == code, f"{script} {args[0]}: {shown}"
        self.assert_anonymous(shown)
        return proc.stdout

    def assert_anonymous(self, text):
        for sid, name in self.students.items():
            assert name not in text and not re.search(rf"(?<!\d){sid}(?!\d)", text)

    def prepare(self, **score):
        """교사가 준비 화면에서 확정한 것과 같은 설정을 저장하고 토큰화까지 마친다."""
        self.run("prepare_activity", "scan", "--activity", self.root)
        scan = prepare_activity.scan_activity(self.root)
        result = prepare_activity.finalize_preparation(self.root, {
            "activity_name": "제안서 쓰기", "opening_phrase": OPENING, "target_bytes": 300, "max_bytes": 760,
            "evaluation_complete": True,
            "assignments": [{"source_id": s["source_id"], "class_label": s["class_label"],
                             "roles": ["answer"] if "답안" in s["relative_paths"][0] else ["population", "evaluation"]}
                            for s in scan["sources"]]})
        assert result["ready"], result
        self.run("prepare_activity", "sync-roster", "--activity", self.root)
        return json.loads(self.run("prepare_activity", "tokenize-answers", "--activity", self.root))

    def tokenize_score(self, column, option="--column", code=0):
        return self.run("prepare_activity", "tokenize-score", "--activity", self.root, option, column, code=code)

    def plan(self):
        self.run("manage_run", "plan", "--source", self.work / "토큰본.json", "--out", self.work / "배분.json")
        write(self.work / "생성계약.json", {
            "초점": "문제를 정하고 자료를 견준 과정", "변별기준": "총점", "근거범위": "답안과 총점",
            "구조": "관찰에서 제안으로"})

    def prepare_groups(self, code=0):
        return json.loads(self.run(
            "manage_run", "prepare", "--activity", "제안서 쓰기", "--source", self.work / "토큰본.json",
            "--plan", self.work / "배분.json", "--contract", self.work / "생성계약.json",
            "--out-dir", self.work, "--state", self.state, code=code))

    def save_groups(self, draft):
        """묶음 파일만 보고 초안을 써서 저장한다."""
        for number, group in enumerate(read(self.state)["groups"], start=1):
            packet = read(group["packet"])
            self.assert_anonymous(json.dumps(packet, ensure_ascii=False))
            path = write(self.work / f"세특작성결과-{number:02d}.json",
                         {"students": [draft(item) for item in packet["items"]]})
            self.run("manage_run", "save", "--state", self.state, "--batch", group["id"], "--artifact", path)
        merged = self.work / "토큰초안_전체.json"
        self.run("manage_run", "merge", "--state", self.state, "--out", merged)
        return merged

    def verify_tokens(self, merged, *extra, code=0):
        return self.run("verify_seteuk", merged, "--profile", self.work / "활동프로파일.json",
                        "--sources", self.work / "토큰본.json", *extra, code=code)

    def review_packets(self, drafts, *extra):
        """검수 묶음을 만들어 읽는다. 묶음에는 실명과 학번이 없어야 한다."""
        made = json.loads(self.run("manage_run", "prepare-review", "--drafts", drafts, *extra))
        packets = [read(self.work / name) for name in made["packets"]]
        self.assert_anonymous(json.dumps(packets, ensure_ascii=False))
        return made, packets

    def merge_review(self, drafts, students, code=0):
        result = write(self.work / "의미검수결과-01.json", {"students": students})
        return json.loads(self.run("manage_run", "merge-review", "--drafts", drafts, "--review", result,
                                   "--out", self.work / "토큰초안_검수.json", code=code))

    def semantic_review(self, merged):
        """묶음 파일만 보고 신호가 없는 학생은 원문 대조, 나머지는 자세히 검수해 합친다."""
        _made, packets = self.review_packets(merged)
        students = [{"토큰": s["토큰"], "어긋남": []} if packet["검수"] == "대조" else {"토큰": s["토큰"], "의미검수": [
            {"pair_id": p["id"], "verdict": "PASS", "code": None, "reason": None} for p in s["짝"]] + [
            {"pair_id": n["id"], "verdict": "REVIEW", "code": "NO_EVIDENCE", "reason": "답안에서 확인되지 않음"}
            for n in s["짝없음"]]} for packet in packets for s in packet["students"]]
        assert self.merge_review(merged, students)["remaining"] == 0
        out = self.work / "토큰초안_검수.json"
        self.verify_tokens(out, "--require-semantic-review")
        return out

    def finalize(self, merged, code=0):
        return self.run("pseudonymize", "finalize", merged, "--roster", self.work / "명렬.json",
                        "--mapping", self.work / "매핑.json", "--out", self.work / "실명초안.json", code=code)

    def save_draft(self, expected, code=0):
        return self.run("verify_seteuk", self.work / "실명초안.json", "--profile", self.work / "활동프로파일.json",
                        "--roster", self.work / "명렬.json", "--mapping", self.work / "매핑.json",
                        "--submitted", self.work / "매핑.json", "--expected-count", expected,
                        "--save", self.out, code=code)

    def review_bundle(self):
        self.run("pseudonymize", "review-bundle", "--drafts", self.work / "실명초안.json",
                 "--mapping", self.work / "매핑.json", "--sources", self.work / "토큰본.json",
                 "--profile", self.work / "활동프로파일.json", "--out", self.work / "검수번들.json")
        self.run("make_review_html", self.work / "검수번들.json", "--out", self.out / "검수.html")
        return read(self.work / "검수번들.json")

    def export_final(self, *extra, code=0):
        return self.run("pseudonymize", "export-final", self.out / "검수본(실명·보관용).json",
                        "--roster", self.work / "명렬.json", "--profile", self.work / "활동프로파일.json",
                        "--out", self.out, *extra, code=code)


def draft_from(item):
    """답안 끝 구절을 인용한 짝 하나와, 근거를 찾지 못한 문장 하나로 초안을 짓는다."""
    phrase = " ".join(item["본문"].split()[-4:]).rstrip(".")
    return {
        "토큰": item["토큰"],
        "세특": f"{OPENING} '{phrase}'라는 관찰에서 출발하여 문제를 정함. 자료를 견주며 제안의 순서를 정리함.",
        "짝": [{"id": "P01", "출처": "답안", "세특": phrase, "원문": phrase}],
        "짝없음": [{"id": "N01", "세특": "제안의 순서를 정리함", "상태": "승인대기"}],
        "의미검수대상": False, "예외": False,
    }


def reviewed_from(bundle, done=True, waiting=0):
    """검수 화면이 저장하는 검수본과 AI용 기록의 모양."""
    classes: dict[str, list] = {}
    for s in bundle["students"]:
        classes.setdefault(s["반"], []).append({
            "학번": s["학번"], "이름": s["이름"], "세특": s["세특"], "비고": "", "예외": s["예외"],
            "재작성요청": None, "검수완료": done, "미확인": waiting})
    diff = {"활동명": bundle["활동명"], "총원": len(bundle["students"]), "변경": [
        {"토큰": bundle["students"][0]["토큰"], "전": "문제를 정함", "후": "문제를 좁힘", "검수메모": ""}]}
    return {"classes": [{"name": k, "students": v} for k, v in classes.items()]}, diff


def roster_of(path: Path) -> dict[str, str]:
    return {str(row[0]): row[1] for ws in load_workbook(path) for row in ws.iter_rows(min_row=2, values_only=True)
            if row[0]}


def test_practice_activity_runs_from_preparation_to_final_and_destroy(tmp_path):
    root = tmp_path / "제안서"
    shutil.copytree(EXAMPLE, root)
    act = Activity(root, roster_of(root / "제안서 채점표.xlsx"))
    (root / "보고서 점수.ods").write_text("x", encoding="utf-8")
    assert "읽지 못하는 형식의 파일 1개" in act.run("prepare_activity", "scan", "--activity", root)
    act.prepare()
    act.tokenize_score("합계(25)")
    act.plan()
    prepared = act.prepare_groups()
    assert prepared.get("students_without_evaluation", 0) == 0
    items = [item for g in read(act.state)["groups"] for item in read(g["packet"])["items"]]
    assert len(items) == 7 and all(isinstance(item["점수"], (int, float)) for item in items)

    merged = act.save_groups(draft_from)
    # 모델은 의미검수대상이 아니라고 적었지만, 근거 없는 구절이 있으므로 검수 없이는 넘어가지 못한다.
    assert "REVIEW_NEEDED" in act.verify_tokens(merged)
    assert "SEMANTIC_REVIEW_MISSING" in act.finalize(merged, code=1)
    merged = act.semantic_review(merged)
    act.finalize(merged)
    assert "저장 완료" in act.save_draft(8)  # 7명 작성, 1명 미제출
    act.run("manage_run", "finish", "--state", act.state, "--artifact", merged)
    assert (act.out / "제안서 쓰기 세특 초안.xlsx").is_file()

    bundle = act.review_bundle()
    assert len(bundle["students"]) == 7
    assert all(s["짝없음"][0]["상태"] == "승인대기" for s in bundle["students"])

    # 검수를 마치지 않았으면 확정본이 나오지 않는다.
    final = act.out / "제안서 쓰기 세특 확정본.xlsx"
    reviewed, diff = reviewed_from(bundle, done=False, waiting=1)
    write(act.out / "검수본(실명·보관용).json", reviewed)
    act.export_final(code=1)
    assert not final.exists()

    # 학생이 빠진 검수본은 교사가 확정한다고 했어도 저장하지 않는다.
    reviewed, _ = reviewed_from(bundle)
    reviewed["classes"][0]["students"].pop()
    write(act.out / "검수본(실명·보관용).json", reviewed)
    assert "1명이 검수본에 없습니다" in act.export_final("--teacher-confirmed", code=1)
    assert not final.exists()

    reviewed, diff = reviewed_from(bundle)
    write(act.out / "검수본(실명·보관용).json", reviewed)
    write(act.out / "검수diff(AI용).json", diff)
    act.run("pseudonymize", "check-review-diff", act.out / "검수diff(AI용).json", "--roster", act.work / "명렬.json")
    assert "7명(명단 8명)" in act.export_final()
    assert sum(ws.max_row - 1 for ws in load_workbook(final)) == 7

    act.run("pseudonymize", "destroy", "--dir", root, "--yes")
    for name in ("명렬.json", "매핑.json", "점수.json", "토큰본.json", "실명초안.json", "검수번들.json"):
        assert not (act.work / name).exists(), name
    assert final.is_file()


ROWS = {
    "1반": [("10101", "강가상", "빗물을 모으는 통을 세 곳에 두고 넘친 날을 적어 보았다.", 18),
           ("10102", "김하늘", "나는 하늘을 보며 비가 올 날을 헤아리고 물이 넘친 까닭을 찾았다.", 15)],
    "2반": [("10201", "나견본", "강가상은 통이 작다고 했지만 나는 놓은 자리가 문제라고 보았다.", 20),
           ("10202", "다허구", "가상과 함께 재어 보니 옥상 물이 가장 많이 모였다.", 12)],
}


@pytest.fixture
def two_classes(tmp_path):
    root = tmp_path / "빗물"
    root.mkdir()
    for kind, headers in (("답안", ("답안",)), ("채점표", ("총점", "등급", "내용", "표현", "관찰 메모"))):
        wb = Workbook()
        wb.remove(wb.active)
        for label, rows in ROWS.items():
            ws = wb.create_sheet(label)
            ws.append(["학번", "이름", *headers])
            for sid, name, answer, total in rows:
                ws.append([sid, name, answer] if kind == "답안" else [
                    sid, name, total, "A" if total >= 18 else "B", total - 8, 8, "발표에서 질문에 답함"])
        wb.save(root / f"빗물 {kind}.xlsx")
    act = Activity(root, {row[0]: row[1] for rows in ROWS.values() for row in rows})
    act.tokenized = act.prepare()
    return act


def test_two_classes_stay_apart_and_names_stay_hidden(two_classes):
    act = two_classes
    assert act.tokenized["급우로바꾼이름"] == 1  # 다른 학생의 성까지 쓴 이름
    text = json.dumps(read(act.work / "토큰본.json"), ensure_ascii=False)
    act.assert_anonymous(text)
    assert "급우은 통이 작다고" in text
    assert "가상과 함께" in text and "하늘을 보며" in text  # 성을 뺀 이름과 낱말은 그대로 둔다

    act.tokenize_score("총점")
    act.plan()
    act.prepare_groups()
    merged = act.save_groups(draft_from)
    classes = read(merged)["classes"]
    assert [len(c["students"]) for c in classes] == [2, 2]
    act.run("prepare_activity", "tokenize-memo", "--activity", act.root, "--column", "관찰 메모")
    merged = act.semantic_review(merged)
    act.finalize(merged)
    act.save_draft(4)
    assert all(s["관찰메모"] == "발표에서 질문에 답함" for s in act.review_bundle()["students"])
    book = load_workbook(act.out / "제안서 쓰기 세특 초안.xlsx")
    listed = [[str(row[0]) for row in ws.iter_rows(min_row=2, values_only=True)] for ws in book]
    assert listed == [[row[0] for row in rows] for rows in ROWS.values()]


def test_flow_stops_without_scores_and_without_evidence(two_classes):
    act = two_classes
    act.plan()
    contract = read(act.work / "생성계약.json")
    assert act.prepare_groups(code=2)["code"] == "EVALUATION_DATA_MISSING"
    assert not act.state.exists()

    act.tokenize_score("총점")
    write(act.work / "생성계약.json", {})
    assert act.prepare_groups(code=2)["code"] == "CONTRACT_INCOMPLETE"
    write(act.work / "생성계약.json", contract)
    act.prepare_groups()

    def careless(item):
        student = draft_from(item)
        student["세특"] += " 늘 친구를 먼저 돕는 따뜻한 성품을 지님."
        return student

    merged = act.save_groups(careless)
    assert "UNPAIRED_SENTENCE" in act.verify_tokens(merged, code=1)
    assert "UNPAIRED_SENTENCE" in act.finalize(merged, code=1)
    assert not (act.work / "실명초안.json").exists()


def test_grade_and_sum_columns_reach_the_writer(two_classes):
    act = two_classes
    act.tokenize_score("등급", option="--grade-column")
    assert {item["등급"] for item in read(act.work / "점수.json")["items"]} == {"A", "B"}
    act.tokenize_score("E:F", option="--sum-columns")
    assert sorted(item["점수"] for item in read(act.work / "점수.json")["items"]) == [12, 15, 18, 20]
    act.plan()
    assert act.prepare_groups()["students_without_evaluation"] == 0


def test_errors_never_print_student_file_names(tmp_path):
    """읽을 수 없는 파일의 오류 문구에 학번과 이름이 든 파일 이름이 나오지 않는다."""
    act = Activity(tmp_path, {"10101": "김하늘"})
    broken = tmp_path / "10101_김하늘.xlsx"
    broken.write_bytes(b"PK\x03\x04 broken")
    for script, *args in (("pseudonymize", "roster", broken, "--out", tmp_path / "명렬.json"),
                          ("pseudonymize", "score", broken, "--roster", broken, "--mapping", broken, "--out", "x.json"),
                          ("pseudonymize", "finalize", tmp_path / "10101_김하늘.json", "--roster", broken,
                           "--mapping", broken, "--out", "x.json"),
                          ("extract_sources", broken), ("verify_seteuk", broken, "--profile", broken)):
        proc = subprocess.run([sys.executable, str(SCRIPTS / f"{script}.py"), *map(str, args)],
                              capture_output=True, text=True, encoding="utf-8", cwd=tmp_path)
        assert proc.returncode != 0, script
        act.assert_anonymous(proc.stdout + proc.stderr)


def test_student_with_only_a_memo_is_written_when_the_teacher_decides(two_classes):
    act = two_classes
    path = act.root / "빗물 답안.xlsx"
    answers = load_workbook(path)
    answers["2반"].delete_rows(3)  # 10202는 답안을 내지 않았다
    answers.save(path)
    shutil.rmtree(act.out)
    act.prepare()
    memo = ("prepare_activity", "tokenize-memo", "--activity", act.root, "--column", "관찰 메모")
    first = json.loads(act.run(*memo))
    assert (first["수집건수"], first["답안없이메모만있는학생"], first["작성대상에넣음"]) == (3, 1, False)
    second = json.loads(act.run(*memo, "--include-unsubmitted"))
    assert second["수집건수"] == 4 and second["작성대상에넣음"]
    act.run(*memo, "--include-unsubmitted")  # 되풀이해도 늘어나지 않는다
    assert len(read(act.work / "토큰본.json")["items"]) == 4

    act.tokenize_score("총점")
    act.plan()
    assert act.prepare_groups()["students_without_evaluation"] == 0

    def draft(item):
        if item["본문"]:
            return draft_from(item)
        return {"토큰": item["토큰"], "세특": f"{OPENING} 발표에서 질문에 답함.", "예외": True, "짝없음": [],
                "짝": [{"id": "P01", "출처": "관찰 메모", "세특": "발표에서 질문에 답함", "원문": "발표에서 질문에 답함"}]}

    merged = act.semantic_review(act.save_groups(draft))
    act.finalize(merged)
    act.save_draft(4)
    students = act.review_bundle()["students"]
    assert len(students) == 4
    alone = next(s for s in students if not s.get("원문"))
    assert alone["관찰메모"] == "발표에서 질문에 답함" and alone["채점"][0].startswith("총점 12점")


def test_changed_scores_need_a_new_semantic_review(two_classes):
    act = two_classes
    act.tokenize_score("총점")
    act.plan()
    act.prepare_groups()
    merged = act.semantic_review(act.save_groups(draft_from))
    scores = act.work / "점수.json"
    act.verify_tokens(merged)
    data = read(scores)
    data["items"][0]["점수"] = 3
    write(scores, data)
    assert "SEMANTIC_REVIEW_STALE" in act.verify_tokens(merged, code=1)
    assert "SEMANTIC_REVIEW_STALE" in act.finalize(merged, code=1)


def test_every_student_is_compared_with_the_answer(two_classes):
    """위험 신호가 없는 학생도 원문 대조를 거쳐야 저장되고, 어긋난 구절만 검수 화면에 오른다."""
    act = two_classes
    act.tokenize_score("총점")
    act.plan()
    act.prepare_groups()

    def quiet(item):
        phrase = " ".join(item["본문"].split()[-4:]).rstrip(".")
        return {"토큰": item["토큰"], "세특": f"{OPENING} '{phrase}'라는 관찰에서 출발하여 문제를 정함.", "예외": False,
                "짝": [{"id": "P01", "출처": "답안", "세특": phrase, "원문": phrase}], "짝없음": [], "의미검수대상": False}

    merged = act.save_groups(quiet)
    assert "REVIEW_NEEDED" not in act.verify_tokens(merged)
    assert "CROSSCHECK_MISSING" in act.verify_tokens(merged, "--require-semantic-review", code=1)
    assert "CROSSCHECK_MISSING 4건" in act.finalize(merged, code=1)

    made, (packet,) = act.review_packets(merged)
    assert (made["crosscheck"], made["detail"], packet["검수"]) == (4, 0, "대조")
    assert all(s["답안"] and s["세특"] and s["점수"] for s in packet["students"])
    tokens = [s["토큰"] for s in packet["students"]]
    off = {"pair_id": "P01", "code": "SOURCE_MISMATCH", "reason": "답안과 뜻이 반대임"}

    # 형식이 틀리거나, 문체를 지적하거나, 묶음을 만든 뒤 초안이 바뀌면 합치지 않는다.
    for bad, code in (([{**off, "pair_id": "P99"}], "REVIEW_PAIR_UNKNOWN"),
                      ([{**off, "code": "GENERIC_PRAISE"}], "REVIEW_CODE_NOT_ALLOWED")):
        assert act.merge_review(merged, [{"토큰": tokens[0], "어긋남": bad}], code=2)["code"] == code
    original = read(merged)
    changed = read(merged)
    changed["classes"][0]["students"][0]["세특"] += " 고침."
    write(merged, changed)
    first = changed["classes"][0]["students"][0]["토큰"]
    assert act.merge_review(merged, [{"토큰": first, "어긋남": []}], code=2)["code"] == "REVIEW_PACKET_CHANGED"
    write(merged, original)

    # 한 명이라도 빠지면 저장이 막히고, 남은 학생만 다시 묶인다.
    done = act.merge_review(merged, [{"토큰": tokens[0], "어긋남": [off]}] + [
        {"토큰": token, "어긋남": []} for token in tokens[1:3]])
    assert (done["review"], done["remaining"]) == (1, 1)
    out = act.work / "토큰초안_검수.json"
    assert "CROSSCHECK_MISSING 1건" in act.finalize(out, code=1)
    made, (packet,) = act.review_packets(out)
    assert [s["토큰"] for s in packet["students"]] == tokens[3:]
    assert act.merge_review(out, [{"토큰": tokens[3], "어긋남": []}])["remaining"] == 0
    act.finalize(out)
    act.save_draft(4)
    flagged = {s["토큰"]: {r["code"] for r in s["우선검수사유"]} for s in act.review_bundle()["students"]}
    assert [token for token in tokens if "SOURCE_MISMATCH" in flagged[token]] == tokens[:1]

    # 검수 뒤에 답안이 바뀐 학생만 다시 대조한다.
    answers = act.work / "토큰본.json"
    data = read(answers)
    data["items"][0]["본문"] += " 덧붙인 말."
    write(answers, data)
    assert "SEMANTIC_REVIEW_STALE 1건" in act.finalize(out, code=1)
    made, _packets = act.review_packets(out)
    assert made["crosscheck"] == 1
    made, _packets = act.review_packets(out, "--detail", tokens[1], "--detail", tokens[2])
    assert made["detail"] == 2


def test_flagged_students_cannot_pass_with_a_light_check(two_classes):
    act = two_classes
    act.tokenize_score("총점")
    act.plan()
    act.prepare_groups()
    merged = act.save_groups(draft_from)
    made, packets = act.review_packets(merged)
    assert (made["crosscheck"], made["detail"]) == (0, 4)
    assert all(s["검수이유"] for packet in packets for s in packet["students"])
    token = packets[0]["students"][0]["토큰"]
    assert act.merge_review(merged, [{"토큰": token, "어긋남": []}], code=2)["code"] == "REVIEW_DETAIL_REQUIRED"
