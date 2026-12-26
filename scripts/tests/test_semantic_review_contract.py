# -*- coding: utf-8 -*-
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pseudonymize import build_review_bundle
from verify_seteuk import (bare_clauses, review_basis, review_fingerprint, review_risks,
                           validate_pair_coverage, verify_token_drafts)


PROFILE = {
    "문두": "가상 활동에서", "목표바이트": 20, "상한바이트": 760,
    "평가구조": {
        "평가요소": [{"이름": "해석", "수준": {"상": "충분", "중": "보통", "하": "기초"}}],
        "판정출처": "루브릭",
    },
}


def student(**updates):
    value = {
        "토큰": "S-AB12", "세특": "가상 활동에서 작품을 해석함.", "예외": False,
        "짝": [{"id": "P1", "유형": "근거", "출처": "교사 관찰",
                "평가요소": {"이름": "해석", "수준": "상"},
                "판정출처": "루브릭", "상태": "확정"}],
        "짝없음": [],
        "의미검수": [{"pair_id": "P1", "verdict": "PASS",
                  "code": None, "reason": None}],
    }
    value.update(updates)
    return value


def report_for(value, profile=PROFILE):
    return verify_token_drafts(
        {"classes": [{"name": "1반", "students": [value]}]}, profile,
        require_semantic_review=True,
    )


def issue_codes(report):
    return [code for _, code, _ in report["rows"][0]["issues"]]


def test_legacy_pairs_do_not_activate_semantic_gate():
    legacy = student(짝=[{"n": 1, "세특": "해석함", "원문": "해석했다"}])
    legacy.pop("의미검수")
    assert not any(code.startswith("SEMANTIC_REVIEW") for code in issue_codes(report_for(legacy)))


def test_first_deterministic_pass_allows_structured_pairs_before_semantic_stage():
    value = student()
    value.pop("의미검수")
    report = verify_token_drafts(
        {"classes": [{"name": "1반", "students": [value]}]}, PROFILE
    )
    assert "SEMANTIC_REVIEW_MISSING" not in issue_codes(report)


def test_expensive_semantic_gate_can_skip_explicit_low_risk_student():
    value = student(의미검수대상=False)
    value.pop("의미검수")
    assert "SEMANTIC_REVIEW_MISSING" not in issue_codes(report_for(value))


def test_expensive_semantic_gate_still_requires_explicit_risk_student():
    value = student(의미검수대상=True)
    value.pop("의미검수")
    assert "SEMANTIC_REVIEW_MISSING" in issue_codes(report_for(value))


def test_new_contract_requires_exactly_one_result_per_pair():
    missing = student(의미검수=[])
    duplicate = student(의미검수=[
        {"pair_id": "P1", "verdict": "PASS", "code": "LEAP", "reason": "확인"},
        {"pair_id": "P1", "verdict": "REVIEW", "code": "LEAP", "reason": "재확인"},
    ])
    unknown = student(의미검수=[
        {"pair_id": "P2", "verdict": "PASS", "code": "LEAP", "reason": "확인"}
    ])
    assert "SEMANTIC_REVIEW_MISSING" in issue_codes(report_for(missing))
    assert "SEMANTIC_REVIEW_DUPLICATE" in issue_codes(report_for(duplicate))
    assert "SEMANTIC_REVIEW_UNKNOWN_PAIR" in issue_codes(report_for(unknown))


def test_bad_verdict_and_long_reason_fail_loud():
    bad = student(의미검수=[{
        "pair_id": "P1", "verdict": "OK", "code": "LEAP", "reason": "가" * 241
    }])
    assert issue_codes(report_for(bad)).count("SEMANTIC_REVIEW_INVALID") >= 2


def test_vague_teacher_review_code_is_rejected():
    vague = student(의미검수=[{
        "pair_id": "P1", "verdict": "REVIEW", "code": "TEACHER_REVIEW",
        "reason": "근거의 충분성 또는 예외 상태를 교사가 확인할 필요가 있음",
    }])
    assert "SEMANTIC_REVIEW_VAGUE" in issue_codes(report_for(vague))


def test_unknown_semantic_review_code_is_rejected():
    unknown = student(의미검수=[{
        "pair_id": "P1", "verdict": "REVIEW", "code": "CHECK_THIS",
        "reason": "구체적 원인 없음",
    }])
    assert "SEMANTIC_REVIEW_CODE_UNKNOWN" in issue_codes(report_for(unknown))


def test_structured_unpaired_requires_and_accepts_review_result():
    value = student(
        짝없음=[{"id": "N1", "세특": "근거 미확인 구절", "유형": "해석", "상태": "승인대기"}],
        의미검수=[
            {"pair_id": "P1", "verdict": "PASS", "code": None, "reason": None},
            {"pair_id": "N1", "verdict": "REVIEW", "code": "NO_EVIDENCE",
             "reason": "답안과 관찰메모에서 근거 미확인"},
        ],
    )
    assert "SEMANTIC_REVIEW_UNSTAMPED" in issue_codes(report_for(value))  # 합치는 명령을 거치지 않음
    value["의미검수지문"] = review_fingerprint(value)
    assert not any(code.startswith("SEMANTIC_REVIEW") for code in issue_codes(report_for(value)))
    value["세특"] += " 끝까지 다듬음."
    assert "SEMANTIC_REVIEW_STALE" in issue_codes(report_for(value))


def risky(text, **updates):
    pair = {"id": "P1", "출처": "답안", "세특": text, "원문": text}
    return {"토큰": "S-AB12", "세특": text, "예외": False, "의미검수대상": False, "짝": [pair], "짝없음": [], **updates}


def test_risky_draft_needs_review_even_when_the_writer_says_it_does_not():
    value = risky("가상 활동에서 탁월한 통찰을 드러냄.")
    assert "SEMANTIC_REVIEW_MISSING" in issue_codes(report_for(value))
    first = verify_token_drafts({"classes": [{"name": "1반", "students": [value]}]}, PROFILE)
    assert "REVIEW_NEEDED" in issue_codes(first) and not first["fail"]
    calm = risky("가상 활동에서 자료를 견주어 정리함.")
    assert not any(code.startswith("SEMANTIC") for code in issue_codes(report_for(calm)))


def test_review_risks_are_specific():
    def risks(text, **kwargs):
        updates = kwargs.pop("updates", {})
        return review_risks(risky(text, **updates), PROFILE, **kwargs)

    assert risks("자료를 고르고 표로 정리함.", answer="자료를 골랐다") == []
    assert risks("'최고의 하루'를 읽고 최고 기온을 견줌.") == []
    assert risks("발표 능력이 크게 향상됨.") == ["성장·향상 서술"]
    assert risks("자료 12개를 견줌.", answer="자료 12개를 모았다") == []
    assert risks("자료 30개를 견줌.", answer="자료 12개를 모았다") == ["자료에 없는 숫자"]
    assert risks("근거를 쓰는 솜씨가 우수함.", answer="", evaluation_known=True) == ["평가 자료가 없는 학생의 평가 표현"]
    score = {"토큰": "S-AB12", "점수": 18, "요소점수": {"근거 활용": 5}}
    scored = lambda quote: {"짝": [{"id": "P1", "출처": "채점표", "세특": "근거를 듦", "원문": quote}]}
    for quote, expected in (("근거 활용 5점", []), ("총점 18", []), ("총점 25", ["채점표와 맞지 않는 근거"])):
        assert risks("근거를 듦.", answer="", score=score, evaluation_known=True, updates=scored(quote)) == expected


def test_restricted_terms_are_reported_not_blocked():
    codes = issue_codes(report_for(risky("가상 활동에서 유튜브와 가상대학교 자료를 견줌.")))
    assert "RESTRICTED_TERM" in codes
    allowed = {**PROFILE, "기재확인어": {}, "기재확인패턴": []}
    assert "RESTRICTED_TERM" not in issue_codes(
        report_for(risky("가상 활동에서 유튜브 자료를 견줌."), allowed))


def test_evaluation_element_and_source_are_checked():
    bad_pair = dict(student()["짝"][0])
    bad_pair["평가요소"] = {"이름": "해석", "수준": "최상"}
    bad_pair["판정출처"] = "학생 추정"
    codes = issue_codes(report_for(student(짝=[bad_pair])))
    assert "EVALUATION_ELEMENT" in codes
    assert "EVALUATION_SOURCE" in codes


def test_review_bundle_preserves_pairs_and_normalizes_unpaired_and_reasons():
    named = student()
    named.pop("토큰")
    named.update({"학번": "10101", "이름": "가상", "짝없음": [
        "근거 없음", {"code": "SOURCE_MISMATCH", "설명": "출처 불일치"}
    ]})
    named["의미검수"] = [{"pair_id": "P1", "verdict": "REVIEW",
                       "code": "LEAP", "reason": "추론 비약"}]
    bundle = build_review_bundle(
        {"classes": [{"name": "1반", "students": [named]}]},
        {"map": {"10101": "S-AB12"}}, profile=PROFILE,
        rules={"금지어휘": [], "금지문자패턴": "$^"},
    )
    saved = bundle["students"][0]
    assert saved["짝"][0]["id"] == "P1"
    assert saved["짝"][0]["유형"] == "근거"
    assert saved["짝없음"][0] == "근거 없음"
    assert saved["의미검수"][0]["code"] == "LEAP"
    structured = saved["우선검수사유"]
    assert any(reason["code"] == "NO_EVIDENCE" for reason in structured)
    assert any(reason["code"] == "SOURCE_MISMATCH" for reason in structured)
    assert any(reason["code"] == "LEAP" and reason["pair_id"] == "P1"
               for reason in structured)
    assert saved["우선검토"]


def written(text, *pairs, **more):
    return {"토큰": "S-AB12", "세특": text, "짝없음": [],
            "짝": [{"id": f"P{i}", "출처": source, "세특": claim, "원문": quote}
                  for i, (claim, quote, source) in enumerate(pairs, 1)], **more}


def test_activity_added_after_the_evidence_is_caught():
    pair = ("작품의 배경을 정리하고", "작품의 배경을 정리했다", "답안")
    added = written("작품의 배경을 정리하고, 모둠장으로 토론을 이끌며 설문을 진행함.", pair)
    assert bare_clauses(added) == 1
    assert "근거 표시 없이 덧붙인 서술" in review_risks(added, answer="작품의 배경을 정리했다")
    linked = written("이를 비교하여, 작품의 배경을 정리하고 있음.", pair)
    assert bare_clauses(linked) == 0


def test_quote_that_shares_nothing_with_the_claim_is_caught():
    reason = "원문과 겹치는 말이 없는 근거"
    assert reason in review_risks(written("설문을 진행함.", ("설문을 진행함", "배경이 낯설었다", "답안")), answer="배경이 낯설었다")
    assert reason not in review_risks(written("설문을 진행함.", ("설문을 진행함", "설문을 했다", "답안")), answer="설문을 했다")
    assert reason not in review_risks(written("충실히 해석함.", ("충실히 해석함", "총점 18", "채점표")), answer="읽었다")


def test_praise_is_weighed_against_the_teacher_score():
    text = written("깊이 있게 작품을 해석함.", ("작품을 해석함", "작품을 해석했다", "답안"))
    profile = {"평가구조": {"총점구간": {"상": 16, "중": 10, "하": 0}}}
    low = "낮은 수준으로 평가한 학생의 칭찬"
    assert low in review_risks(text, answer="작품을 해석했다", score={"점수": 6}, profile=profile)
    assert low not in review_risks(text, answer="작품을 해석했다", score={"점수": 12}, profile=profile)
    assert low in review_risks(text, answer="작품을 해석했다", score={"등급": "미흡"})
    for word in ("빼어난", "출중한", "경이로운"):
        assert "강한 평가 표현" in review_risks(written(f"{word} 해석을 보임.", ("해석을 보임", "해석했다", "답안")))


def test_exempt_mark_does_not_excuse_a_student_with_material():
    student_ = written("모둠장으로 토론을 이끌며 설문을 진행함.", 예외=True)
    assert validate_pair_coverage(student_)[0][0] == "WARN"
    assert validate_pair_coverage(student_, has_material=True)[0][0] == "FAIL"
    assert not review_risks(student_)
    assert review_risks(written("탁월한 해석을 보임.", 예외=True), answer="해석했다")


def test_review_is_stale_after_the_rubric_changes():
    value = student()
    value["의미검수지문"] = review_fingerprint(value)
    value["의미검수기준"] = review_basis(PROFILE, None, None)
    assert "SEMANTIC_REVIEW_STALE" not in issue_codes(report_for(value))
    changed = {**PROFILE, "평가구조": {**PROFILE["평가구조"], "판정출처": "총점"}}
    assert "SEMANTIC_REVIEW_STALE" in issue_codes(report_for(value, changed))
