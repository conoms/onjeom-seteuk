#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""가명처리 파이프라인 — 명렬 인식, 토큰 발급·치환, 재결합, 유출 검사.

식별정보(실명·학번)는 이 로컬 모듈과 매핑표에만 존재한다. LLM에는 토큰만 노출된다.
매칭 키는 이름이 아니라 학번이다(동명이인 원천 차단).
"""
from __future__ import annotations

import json
import os
import re
import secrets
import sys
import unicodedata
from collections import Counter
from functools import lru_cache
from pathlib import Path

# 4자리(중학교 일반)~6자리(일부 학교) 학번을 모두 받는다. 5자리 하드코딩은
# 다른 학번 체계 학교에서 점수·메모 수집을 통째로 실패시켰다(엣지 실측).
STUDENT_ID = re.compile(r"\b\d{4,6}\b")
# 이메일 — 로마자 실명이 담긴 채 명렬 치환을 통과하는 유일한 실측 경로.
# 뒤쪽 식은 칸이 좁아 주소가 두 줄로 나뉜 경우다. 다음 줄의 글까지 잇지 않게 로마자만 본다.
EMAIL_PATTERN = re.compile(
    r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b"
    r"|\b[A-Za-z0-9._+-]+\s?@\s?[A-Za-z0-9-]+(?:\n[A-Za-z0-9-]+)?(?:\n?\.\n?[A-Za-z0-9-]+)+\b")
_DASH = r"\-\u2010-\u2015\u2212\uff0d"  # 한글·워드가 자동으로 바꾸는 긴 줄표까지
_GAP = rf"(?:\s?[.{_DASH}]\s?|\s)?"  # 숫자 묶음 사이. 줄이 바뀐 자리도 잇는다
PHONE_PATTERN = re.compile(
    rf"(?<![\d-])(?:(?:\+?82{_GAP}1|01)[016789]{_GAP}\d{{3,4}}{_GAP}\d{{4}}"
    rf"|0(?:2|[3-6]\d|70)[{_DASH}.)]\s?\d{{3,4}}[{_DASH}.]\s?\d{{4}})(?![\d-])")
# 앞 여섯 자리가 날짜이고 뒤 일곱 자리가 1~8로 시작하는 수만 본다(외국인등록번호 포함).
RESIDENT_PATTERN = re.compile(
    rf"(?<![\d-])\d{{2}}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01]){_GAP}[1-8]\d{{6}}(?![\d-])")
# 패턴 경로(헤더 없음) 전용 — 추측이므로 오탐 방지가 우선이라 형식을 엄격히 본다.
# {2,4} -> {2,8}: 다문화 성명(예: 응우옌티탄흐엉, 7자)을 놓치지 않기 위해 넓혔다.
# 패턴 경로는 이미 확인필요=True가 붙으므로 사용자 확인으로 오탐을 보완한다.
KOREAN_NAME = re.compile(r"^[가-힣]{2,8}$")
MAX_HEADER_NAME_LEN = 60  # 이름 칸에 들어간 문장을 거르는 상한. 한글과 영문을 함께 적은 이름은 20자를 넘는다


def _char_spaced_pattern(s: str) -> str:
    """글자 사이에 빈칸이 있어도 찾는 식. 예: '김하윤' -> '김\\s*하\\s*윤'."""
    return r"\s*".join(re.escape(ch) for ch in s)


_CLEANUP = {**dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff\u00ad")),
            **{ord("０") + i: str(i) for i in range(10)}}


def clean_text(text: str) -> str:
    """이름과 학번을 놓치지 않게 글자 모양을 맞춘다.

    맥에서 만든 파일은 한글이 자모로 풀려 있고(NFD), 웹에서 복사한 글에는 보이지 않는
    글자가 끼어 있어 눈에는 같은 이름이 다른 글자로 저장된다.
    """
    return unicodedata.normalize("NFC", text or "").translate(_CLEANUP)


@lru_cache(maxsize=None)
def _id_patterns(sid: str) -> tuple[re.Pattern, ...]:
    """학번을 찾는 식. 치환(pseudonymize_text)과 검사(scan_leak)가 함께 쓴다.

    숫자 사이의 빈칸은 허용하되 더 긴 숫자의 일부는 찾지 않는다. 세 자리 이하는
    출석번호라서 본문의 '7장'까지 바꾸므로 다루지 않는다. 네 자리 학번은 연도
    ('1919년')로 쓰인 자리를 건너뛴다. '1학년 3반 12번'처럼 풀어 쓴 학번도 찾는다.
    """
    if not sid.isdigit() or len(sid) < 4:
        return ()
    year = r"(?!\s*년)" if len(sid) == 4 else ""
    patterns = [re.compile(rf"(?<!\d)(?<!S-){_char_spaced_pattern(sid)}(?!\d){year}")]
    parts = re.fullmatch(r"([1-6])(\d{1,2})(\d{2})", sid)
    if parts:
        grade, group, number = (int(x) for x in parts.groups())
        patterns.append(re.compile(rf"(?<!\d){grade}\s*학년\s*0?{group}\s*반\s*0?{number}\s*번(?!째)"))
    return tuple(patterns)


STATUS_WORDS = {
    "자퇴", "전출", "전입", "미등록", "휴학", "제적", "유예", "면제", "결시", "미응시",
}


# 이름이면서 흔한 낱말이기도 한 말. '이슬'이 '이슬비'에, '이하늘'이 '이 하늘'에 걸리지 않게 한다.
WORD_NAMES = frozenset("""
가람 가연 가온 가을 가을이 겨울 경기 경주 경호 고운 고은 광주 기대 기상 기원 기준 기쁨 나라 나래 나무
나은 노을 다래 다솜 다운 다정 단비 대상 대한 도시 도움 동기 동의 동주 두리 마루 마음 무궁 문화 미래 미리
미소 미정 미지 민족 민주 민중 믿음 바다 바람 별 병원 보고 보라 보람 봄 봄이 빛나 사랑 상상 상호 상화 새롬
새벽 샛별 서로 서사 서술 서정 선정 선하 성격 성공 성과 성실 성원 성장 성현 세계 세대 세상 소리 소망 소설
소식 소원 소월 소유 소정 송이 수상 수영 수용 수정 수지 수호 순수 슬기 승리 시간 시대 시민 시온 시인 시작
시정 신뢰 아라 아람 아름 아리 여름 여운 연구 연수 연주 영광 영랑 영상 영웅 영원 영화 예술 예지 온유 우리
우수 우정 우주 원인 유리 유연 유정 유지 육사 윤리 윤슬 은하 은혜 의지 이미 이상 이수 이슬 이용 이유 이제
이하 이해 이후 인성 인자 인정 일상 자신 자연 자유 장미 장수 재능 재미 재원 재현 전진 정도 정리 정보 정상
정성 정수 정원 정의 정화 제안 조국 조화 종교 주민 주연 주의 주인 주장 주제 준비 준수 지구 지금 지도 지성
지수 지연 지용 지우 지원 지은 지음 지향 지형 지혜 진리 진솔 진실 진주 찬미 찬성 철학 초롱 초원 충성 태도
태양 통일 평안 평화 하나 하늘 하루 한결 한글 한나 한별 한빛 한솔 해도 해리 해서 행복 현명 현실 현재 현지
호연 화목 화해 효과 희망 희생
""".split())
# 띄어 쓰면 "한 나라", "이 시대"처럼 꾸미는 말로 읽히는 성.
DETERMINER_SURNAMES = frozenset("한이전")

_PARTICLES = "|".join(sorted(
    ["은", "는", "이", "가", "을", "를", "과", "와", "의", "도", "만", "에게", "에게서",
     "한테", "한테서", "께", "께서", "하고", "랑", "처럼", "보다", "부터", "까지", "마저",
     "조차", "님", "군", "양", "나", "라고", "라는", "라", "며", "네"],
    key=len, reverse=True))
_ANY_TAIL = rf"이?(?:{_PARTICLES}){{0,2}}(?![가-힣])"
_WORD_TAIL = _ANY_TAIL.replace("하고|", "")  # '이수하고'처럼 낱말에 붙은 '하고'는 조사가 아니다


def base_name(name: str) -> str:
    """명단의 이름에서 띄어쓰기와 뒤에 붙인 표시를 뗀다.

    '박 서준', '김  민', '김민재A', '김민재(전입)', '이예린(李藝隣)' -> 이름만.
    """
    words = clean_text(name).split()
    while len(words) > 1 and words[-1] in STATUS_WORDS:
        words.pop()
    name = " ".join(words)
    hangul = re.match(r"[가-힣](?:\s*[가-힣])+", name)
    if not hangul:
        return name
    rest = name[hangul.end():].strip()
    if rest and not re.fullmatch(r"[(\[].*|[A-Za-z0-9]{1,2}|[^\w\s]+", rest):
        return name
    return re.sub(r"\s+", "", hangul.group())


@lru_cache(maxsize=None)
def _full_name_patterns(name: str) -> tuple[re.Pattern, ...]:
    """전체 이름을 찾는 식. 그룹 1은 치환 뒤에도 남길 꼬리다.

    붙여 쓴 이름은 어디에 있든 찾는다. 다만 두 글자 이름이 흔한 낱말이면
    ('이슬'→'이슬비') 낱말 하나로 떨어져 있을 때만 찾는다. 띄어 쓴 이름은
    앞말과 이어진 글자를 이름으로 읽지 않게 앞 경계를 본다('조사한 결과'의
    '한 결'). 영문 이름은 대소문자와 띄어쓰기를 가리지 않는다. 치환과 검사가 함께 쓴다.
    """
    aside = re.search(r"[(\[]\s*([A-Za-z一-鿿][A-Za-z一-鿿\s,.\-]+)[)\]]", clean_text(name))
    extra = _full_name_patterns(aside.group(1)) if aside else ()  # '응우옌(NGUYEN)'의 괄호 안 표기
    name = base_name(name)
    if not re.search(r"[가-힣]", name):
        words = [re.escape(w) for w in re.split(r"[\s,.\-]+", name) if w]
        if not words:
            return extra
        joined = r"[\s,.\-]*".join(words)
        return (re.compile(rf"(?<![A-Za-z]){joined}(?![A-Za-z])()", re.IGNORECASE), *extra)
    solid, spaced = re.escape(name), _char_spaced_pattern(name)
    if len(name) == 2:
        first = standalone_name_pattern(name) if name in WORD_NAMES else re.compile(rf"{solid}()")
        return (first, re.compile(rf"(?<![가-힣]){spaced}({_ANY_TAIL})"), *extra)
    patterns = [re.compile(rf"{solid}()")]
    if not (name[0] in DETERMINER_SURNAMES and name[1:] in WORD_NAMES):
        patterns.append(re.compile(rf"(?<![가-힣]){spaced}()"))
    patterns.append(re.compile(rf"(?<![가-힣]){'[.·ㆍ]'.join(map(re.escape, name))}()"))  # '김.하.린'
    return (*patterns, *extra)


@lru_cache(maxsize=None)
def standalone_name_pattern(name: str) -> re.Pattern:
    """낱말로 떨어져 있는 이름을 찾는 식(조사는 붙어도 된다)."""
    tail = _WORD_TAIL if name in WORD_NAMES else _ANY_TAIL
    return re.compile(rf"(?<![가-힣]){re.escape(name)}({tail})")


DOUBLE_SURNAMES = ("남궁", "황보", "제갈", "선우", "독고", "사공", "서문", "동방")
_AFTER_PERSON = "가|는|를|의|와|과|도|랑|네|만|에게|한테|하고|처럼|보다|까지|부터"
_CALLED = "학생|씨|님|군|양"


def given_name(name: str) -> str:
    """성을 뺀 이름. 한 글자로 남거나 한글 이름이 아니면 빈 문자열."""
    name = base_name(name)
    if not re.fullmatch(r"[가-힣]{3,4}", name):
        return ""
    return name[2:] if len(name) == 4 and name.startswith(DOUBLE_SURNAMES) else name[1:]


@lru_cache(maxsize=None)
def _given_name_pattern(given: str) -> re.Pattern:
    """교사 관찰 기록에서 성을 뺀 이름을 찾는 식. 이름에 붙는 '이'는 버리고 조사만 남긴다.

    흔한 낱말이기도 한 이름은 '수정이가', '지원에게', '하늘 학생'처럼 사람에게만 쓰는
    말이 이어질 때만 찾는다.
    """
    head = rf"(?<![가-힣]){re.escape(given)}"
    person = rf"(?:이(?=(?:{_AFTER_PERSON})(?![가-힣]))|(?=에게|한테|께)|(?=\s?(?:{_CALLED})(?:{_PARTICLES})?(?![가-힣])))()"
    if given in WORD_NAMES:
        return re.compile(head + person)
    return re.compile(rf"{head}(?:{person}|(?:이(?=[가-힣]))?((?:{_CALLED}|{_PARTICLES}|아|야){{0,2}})(?![가-힣]))")


TABLE_SUFFIXES = {".xlsx", ".xlsm", ".csv"}


def is_table(path) -> bool:
    return Path(path).suffix.lower() in TABLE_SUFFIXES


def _sub_patterns(text: str, patterns, replacement: str):
    """꼬리(묶음으로 잡은 부분)를 남기고 치환한다. 반환은 (결과, 치환 건수)."""
    total = 0
    for pattern in patterns:
        text, count = pattern.subn(lambda m: replacement + "".join(g or "" for g in m.groups()), text)
        total += count
    return text, total


def _found(text: str, patterns) -> bool:
    return any(p.search(text) for p in patterns)


def _cell_text(c) -> str:
    """셀 값을 문자열로 만든다. 정수인 실수는 소수점을 떼어 학번을 살린다.

    엑셀이 학번을 숫자 서식으로 저장하면(설문 응답 시트 등) 셀이 30101.0으로
    들어와 str()이 "30101.0"이 되고 isdigit()이 False가 되어 행 전체가 버려졌다.
    실측에서 건너뛴 947행 중 441행(46.6%)이 이 한 가지 원인이었다.
    3.5 같은 진짜 소수는 그대로 둔다 — 점수 열이 훼손되면 안 된다.
    """
    if c is None:
        return ""
    if isinstance(c, float) and c.is_integer():
        return str(int(c))
    return str(c).strip()


def _sheets_from_xlsx(path) -> list:
    """표 파일(xlsx·xlsm·csv)의 시트를 (시트 이름, 행 목록)으로 돌려준다.

    열 순서는 시트마다 다르므로 시트를 이어 붙이지 않는다. 합칠지는 부르는 쪽이 정한다.
    """
    info = Path(path).stat()
    return _load_sheets(str(path), info.st_mtime_ns, info.st_size)


@lru_cache(maxsize=4)
def _load_sheets(path: str, _mtime: int, _size: int) -> list:
    if Path(path).suffix.lower() == ".csv":
        return [("", _fill_student_ids(_rows_from_text(path)))]
    from openpyxl import load_workbook

    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        return [(ws.title, _fill_student_ids([[_cell_text(c) for c in row] for row in ws.iter_rows(values_only=True)]))
                for ws in wb.worksheets]
    finally:
        wb.close()


def _fill_student_ids(rows: list) -> list:
    """학번 없이 학년·반·번호로 나뉜 표는 번호 칸을 학번(1학년 3반 12번 → 10312)으로 바꾼다.

    번호만 학번으로 쓰면 반마다 같은 번호가 되풀이되어 학생이 사라진다. 병합된 학년·반 칸은
    첫 줄에만 값이 있으므로 아래로 이어 쓴다.
    """
    for i, row in enumerate(rows[:20]):
        heads = [_normalize_header(c) for c in row]
        if not {"학년", "반", "번호"} <= set(heads) or ID_HEADERS & set(heads):
            continue
        g, c, n = heads.index("학년"), heads.index("반"), heads.index("번호")
        out = [*rows[:i], ["학번" if j == n else cell for j, cell in enumerate(row)]]
        grade = group = ""
        for line in rows[i + 1:]:
            line = list(line)
            grade = re.sub(r"\D", "", _cell(line, g)) or grade
            group = re.sub(r"\D", "", _cell(line, c)) or group
            number = re.sub(r"\D", "", _cell(line, n))
            if grade and group and 1 <= len(number) <= 2:
                line[n] = f"{int(grade)}{int(group):02d}{int(number):02d}"
            out.append(line)
        return out
    return rows


def _read_text(path) -> str:
    """글자 부호를 가려 읽는다. 한국어 엑셀이 저장하는 CSV는 utf-8이 아니라 cp949다."""
    raw = Path(path).read_bytes()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", errors="replace")
    for encoding in ("utf-8-sig", "cp949"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _rows_from_text(path):
    lines = [l for l in _read_text(path).splitlines() if l.strip()]
    # 탭이 있으면 엑셀 복사, 콤마가 있으면 CSV(구글폼 응답 내보내기 등)다.
    if any("\t" in l for l in lines):
        return [[c.strip() for c in l.split("\t")] for l in lines]
    if any("," in l for l in lines):
        import csv as _csv
        # 답안 칸 안의 줄바꿈이 새 줄이 되지 않게 원문 그대로 넘긴다.
        rows = _csv.reader(_read_text(path).splitlines(keepends=True))
        return [[c.strip() for c in row] for row in rows if any(c.strip() for c in row)]
    return [line.split() for line in lines]


ID_HEADERS = {"학번"}

NUMBER_HEADERS = {"번호", "출석번호"}

NAME_HEADERS = {"이름", "성명", "학생명", "학생이름"}


def _normalize_header(cell) -> str:
    """머리글 비교용. 띄어쓰기를 지운다('관찰 메모', '학 번')."""
    return re.sub(r"\s+", "", clean_text(cell or ""))


def _cell(row, j: int) -> str:
    return (row[j] or "").strip() if j < len(row) else ""


def _id_column(row) -> int | None:
    """학번 열. 번호와 학번이 함께 있으면 학번이고, 학번이 없을 때만 번호를 쓴다."""
    heads = [_normalize_header(c) for c in row]
    for wanted in (ID_HEADERS, NUMBER_HEADERS):
        found = next((j for j, head in enumerate(heads) if head in wanted), None)
        if found is not None:
            return found
    return None


def _find_header_indices(rows):
    """(학번 열, 이름 열, 성 열, 머리글 행). 없으면 (None, None, None, -1).

    성·이름이 나뉜 명렬에서 이름 열만 보면 한 글자 이름이 되어 본문에서 가릴 수 없다.
    """
    for i, row in enumerate(rows):
        heads = [_normalize_header(c) for c in row]
        id_idx = _id_column(row)
        name_idx = next((j for j, head in enumerate(heads) if head in NAME_HEADERS), None)
        if id_idx is not None and name_idx is not None:
            return id_idx, name_idx, next((j for j, head in enumerate(heads) if head in ("성", "성씨")), None), i
    return None, None, None, -1


def _is_status_word(name: str) -> bool:
    """이름 칸 값이 학생 상태 표기어인지 확인한다(공백 제거 후 완전 일치).

    실제 채점표에서 학번은 살아 있는데 이름 칸에 '자퇴' 같은 상태 문구가 적힌
    행이 있었다 — 이런 행은 학생이 아니므로 명렬에 포함하면 안 된다.
    """
    return re.sub(r"\s+", "", name or "") in STATUS_WORDS


def _pairs_from_rows_with_indices(rows, id_idx, name_idx, header_row_idx, surname_idx=None):
    """헤더 행의 열 인덱스를 사용해 (학번, 이름) 쌍을 추출.

    헤더가 "이름"이라고 명시적으로 지목한 열이므로 이름 형식(한글 2~4자 등)을
    검사하지 않는다 — 형식 검사는 헤더 없이 추측하는 패턴 경로에만 필요하다.
    이 검사 때문에 다문화 성명(응우옌티탄흐엉), 공백 포함 이름(박 서준), 영문
    이름(Nguyen), 1자 이름(봄) 등 실재하는 학생이 명렬에서 조용히 누락되는
    버그가 있었다. 이름은 비어 있지 않고 과도하게 길지 않으면 그대로 채택한다.
    학번은 헤더가 지목한 열이므로 숫자인지만 느슨히 확인한다.

    surname_idx가 주어지면(성 열이 이름 열과 함께 있으면) 그 행의 성 셀이
    비어 있지 않은 한 성 + 이름을 합쳐 전체 이름으로 사용한다. 한글 성명은
    성 1자 이상 + 이름 1자 이상이 결합되어야 완전하므로, 분리된 명렬에서
    이름 열만 보면 1자 이름으로 오인되어 본문에서 안전하게 가릴 수 없는
    상태가 된다 — 결합이 그 문제를 원천적으로 없앤다.

    학번·이름 중 하나만 비어 있는 데이터 행은 건너뛰고 건너뛴 행 수를 함께
    반환한다(둘 다 비어 있는 완전한 공백 행은 집계하지 않는다). 이름 칸이
    상태 표기어(자퇴 등)인 행도 학생이 아니므로 건너뜀에 포함한다 — 반환값에
    상태 표기로 건너뛴 건수를 별도로 함께 돌려준다(안내 문구 분기용).

    학번이 앞 행과 겹치는 행은 채택하지 않고 중복 건수로 따로 센다. '번호'
    열(출석번호)을 학번으로 쓰는 표는 반이 바뀔 때마다 번호가 되풀이되므로
    이 경로로 대량의 행이 사라진다 — 실측에서 738행짜리 표가 32명으로,
    805행이 38명으로 보고됐다. 세지 않으면 교사가 알아챌 방법이 없다.

    반환: (쌍 목록, 건너뜀, 상태표기건너뜀, 중복)
    """
    pairs, seen = [], set()
    skipped = 0
    status_skipped = 0
    duplicate = 0
    for i, row in enumerate(rows):
        if i == header_row_idx:  # 헤더 행 자체는 데이터에서 제외
            continue
        # 인덱스 범위 확인
        if id_idx >= len(row) or name_idx >= len(row):
            continue
        sid = row[id_idx]
        name = row[name_idx]
        if surname_idx is not None and surname_idx < len(row):
            surname = row[surname_idx]
            if surname:
                name = surname + name
        if not sid and not name:
            continue  # 완전히 빈 행은 건너뜀 집계 대상이 아니다
        sid_ok = bool(sid) and sid.isdigit()
        name_ok = bool(name) and len(name) <= MAX_HEADER_NAME_LEN
        if not (sid_ok and name_ok):
            skipped += 1
            continue
        if _is_status_word(name):
            skipped += 1
            status_skipped += 1
            continue
        if sid in seen:
            duplicate += 1  # 조용히 버리면 738행이 32명이 된다 — 반드시 센다
            continue
        seen.add(sid)
        pairs.append({"학번": sid, "이름": name})
    return pairs, skipped, status_skipped, duplicate


def _pairs_from_rows_pattern(rows):
    """행 목록에서 (학번, 이름) 쌍을 뽑는다(패턴 기반, 낮은 신뢰도). 긴 본문 셀은 이름 후보에서 제외."""
    pairs, seen = [], set()
    for row in rows:
        sid = next((c for c in row if STUDENT_ID.fullmatch(c or "")), None)
        if not sid or sid in seen:
            continue
        name = next((c for c in row if c and KOREAN_NAME.fullmatch(c)), None)
        if name:
            seen.add(sid)
            pairs.append({"학번": sid, "이름": name})
    return pairs


CLASS_HEADERS = {"반", "학급"}
CLASS_MIN_STUDENTS = 5


def _class_by_id(rows, id_idx: int, header_row: int) -> dict[str, str]:
    """명단의 반 열을 읽어 학번별 반 이름을 돌려준다. 병합된 칸은 첫 줄에만 값이 있어 아래로 이어 쓴다."""
    from prepare_activity import class_from_student_id, infer_class_label

    heads = [_normalize_header(c) for c in rows[header_row]]
    column = next((j for j, head in enumerate(heads) if head in CLASS_HEADERS), None)
    if column is None:
        return {}
    grade_column = heads.index("학년") if "학년" in heads else None
    found, group, grade = {}, "", ""
    for row in rows[header_row + 1:]:
        sid = _cell(row, id_idx)
        group = _cell(row, column) or group
        grade = (re.sub(r"\D", "", _cell(row, grade_column)) if grade_column is not None else "") or grade
        if not sid.isdigit() or not group:
            continue
        number = re.fullmatch(r"0?(\d{1,2})\s*반?", group)
        by_id = class_from_student_id(sid) or ""
        if number and by_id.split("-")[-1] == number.group(1):
            found[sid] = by_id
        elif number:
            found[sid] = f"{grade}-{number.group(1)}" if grade else f"{number.group(1)}반"
        elif infer_class_label(group) or len(group) <= 6:
            found[sid] = infer_class_label(group) or group
    return found


def keep_whole_classes(students: list[dict]) -> list[dict]:
    """여러 반에서 조금씩 모인 명단(선택과목 수강반)은 나누지 않도록 반 표시를 뺀다."""
    classes = {s["반"] for s in students if s.get("반")}
    if classes and len(students) >= CLASS_MIN_STUDENTS * len(classes) and all(s.get("반") for s in students):
        return students
    return [{k: v for k, v in s.items() if k != "반"} for s in students]


def _unnamed_rows(rows, id_idx: int, name_idx: int, header_row: int) -> int:
    """학번이 있고 다른 칸도 채워졌는데 이름만 읽지 못한 줄의 수. 번호만 미리 적어 둔 빈 줄은 세지 않는다."""
    count = 0
    for row in rows[header_row + 1:]:
        name = _cell(row, name_idx)
        others = any(_cell(row, j) for j in range(len(row)) if j not in (id_idx, name_idx))
        if _cell(row, id_idx).isdigit() and (len(name) > MAX_HEADER_NAME_LEN or (not name and others)):
            count += 1
    return count


def _looks_like_legacy_xls(path) -> bool:
    """구형 .xls(OLE2 복합 문서)인지 매직바이트로 판정한다.

    openpyxl은 .xls를 읽지 못하는데, 확장자만 보고 텍스트 경로로 보내면
    바이너리가 깨진 문자열로 읽혀 예외도 없이 0명이 된다. 실측 코퍼스의
    17.3%(59파일)가 여기 해당했고 전부 "0명"이라는 같은 얼굴로 나왔다.
    """
    try:
        with open(path, "rb") as f:
            return f.read(8) == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
    except OSError:
        return False


def _confirm_reasons(students, skipped, duplicate, id_label) -> list[str]:
    """헤더 경로 결과에 확인이 필요한 사유를 모은다(없으면 빈 목록).

    종전에는 헤더가 있으면 확인필요를 False로 박아 두었는데, 실측에서 나온
    조용한 오답 52건이 전부 이 경로에서 나왔다 — 정의상 한 건도 잡을 수
    없는 플래그였다. 사유를 계산해 붙이고, 깨끗한 표에는 붙이지 않는다.

    건너뜀은 사유에 넣지 않는다. 빈 행은 정상 명렬에도 흔해서 사유로 삼으면
    거의 모든 표에 딱지가 붙고, 늘 켜진 경고는 꺼진 경고만큼 쓸모없어진다.
    건너뜀은 별도 경고로 이미 건수와 함께 안내된다.
    """
    reasons = []
    if duplicate > 0:
        reasons.append(
            f"학번 중복으로 {duplicate}개 행을 채택하지 않았습니다. "
            "출석번호를 학번으로 쓰는 표라면 여러 반이 한 반으로 합쳐졌을 수 있습니다."
        )
    if students and re.sub(r"\s+", "", id_label or "") == "번호":
        reasons.append(
            "'번호' 열을 학번으로 사용했습니다. 출석번호라면 학번이 아니므로 "
            "학번 열이 따로 있는지 확인해 주세요."
        )
    return reasons


def _detect_from_rows(rows) -> dict:
    """단일 행 집합(시트 하나 또는 텍스트 파일 전체)에서 명렬을 추출한다.

    detect_roster의 옛 단일-표 로직을 시트별로 재사용할 수 있게 뽑아낸 것이다.
    반환 키: students, header_found(헤더 경로 사용 여부), 건너뜀, 상태표기건너뜀,
    중복, 성이름결합, id_label.
    """
    id_idx, name_idx, surname_idx, header_row_idx = _find_header_indices(rows)
    if id_idx is not None and name_idx is not None:
        students, skipped, status_skipped, duplicate = _pairs_from_rows_with_indices(
            rows, id_idx, name_idx, header_row_idx, surname_idx
        )
        id_label = ""
        if 0 <= header_row_idx < len(rows) and id_idx < len(rows[header_row_idx]):
            id_label = rows[header_row_idx][id_idx]
        classes = _class_by_id(rows, id_idx, header_row_idx)
        students = [{**s, "반": classes[s["학번"]]} if s["학번"] in classes else s for s in students]
        return {
            "students": students, "header_found": True,
            "이름못읽음": _unnamed_rows(rows, id_idx, name_idx, header_row_idx),
            "건너뜀": skipped, "상태표기건너뜀": status_skipped, "중복": duplicate,
            "성이름결합": surname_idx is not None, "id_label": id_label,
        }
    students = _pairs_from_rows_pattern(rows)
    return {
        "students": students, "header_found": False, "이름못읽음": 0,
        "건너뜀": 0, "상태표기건너뜀": 0, "중복": 0,
        "성이름결합": False, "id_label": "",
    }


_SHEET_REPEAT_OVERLAP_RATIO = 0.8  # 교집합/작은쪽 크기 >= 이 값이면 "같은 명렬 반복"


def _merge_sheet_rosters(named_results: list) -> dict:
    """시트별 명렬 추출 결과를 학번 집합 비교로 병합할지·하나만 쓸지 판단한다.

    named_results: [(시트명, _detect_from_rows 반환값), ...] — 학생이 1명 이상
    잡힌(=데이터) 시트만 담겨 있어야 한다.

    실측(다중 데이터시트 17개)에서 9개는 시트 간 학번 교집합이 0이었다(선택과목을
    반별로 나눈 표) — 이 경우 시트 하나만 고르면 14~137명을 잃으므로 합집합이
    정답이다. 반대로 교집합이 큰 경우는 같은 명렬이 반복 등재된 것이므로 가장 큰
    시트만 쓴다. 그 사이는 확인을 요구하며 합집합을 쓴다.

    반환 키: students, extra_reasons(list[str]), sheet_names(합쳤으면 시트명 목록,
    아니면 None), 건너뜀, 상태표기건너뜀, 중복, header_found, 성이름결합, id_label.
    """
    if len(named_results) == 1:
        name, r = named_results[0]
        return {
            "students": r["students"], "extra_reasons": [], "sheet_names": None,
            "건너뜀": r["건너뜀"], "상태표기건너뜀": r["상태표기건너뜀"], "중복": r["중복"],
            "header_found": r["header_found"], "성이름결합": r["성이름결합"],
            "id_label": r["id_label"],
        }

    def ids_of(r):
        return {str(s.get("학번", "")) for s in r["students"]}

    ordered = sorted(named_results, key=lambda nr: len(nr[1]["students"]), reverse=True)
    primary_name, primary = ordered[0]
    primary_ids = ids_of(primary)

    all_disjoint = True
    all_repeat = True
    total_overlap = 0
    for _, r in ordered[1:]:
        ids = ids_of(r)
        inter = primary_ids & ids
        total_overlap += len(inter)
        if inter:
            all_disjoint = False
        smaller = min(len(primary_ids), len(ids)) or 1
        if len(inter) / smaller < _SHEET_REPEAT_OVERLAP_RATIO:
            all_repeat = False

    def _union(order):
        from prepare_activity import infer_class_label
        merged, seen = [], set()
        skipped = status_skipped = duplicate = 0
        for number, (sheet, r) in enumerate(order, start=1):
            label = infer_class_label(sheet) or sheet.strip()
            if any(str(s.get("이름") or "\0") in label for s in r["students"]):
                label = f"시트 {number}"  # 반 이름은 화면에 나오므로 학생 이름이 든 시트 이름은 쓰지 않는다
            skipped += r["건너뜀"]
            status_skipped += r["상태표기건너뜀"]
            duplicate += r["중복"]
            for s in r["students"]:
                sid = str(s.get("학번", ""))
                if sid in seen:
                    continue
                seen.add(sid)
                # 시트를 합치면 어느 반인지 사라지므로 시트 이름을 반으로 남긴다. 'Sheet1'이면 반 열을 쓴다.
                generic = re.fullmatch(r"(?:sheet|시트)\s*\d*", label, re.IGNORECASE)
                merged.append(s if generic and s.get("반") else {**s, "반": label})
        return merged, skipped, status_skipped, duplicate

    sheet_names = [name for name, _ in named_results]
    성이름결합 = any(r["성이름결합"] for _, r in named_results)

    if all_disjoint:
        merged, skipped, status_skipped, duplicate = _union([(primary_name, primary)] + ordered[1:])
        return {
            "students": merged, "extra_reasons": [], "sheet_names": sheet_names,
            "건너뜀": skipped, "상태표기건너뜀": status_skipped, "중복": duplicate,
            "header_found": primary["header_found"], "성이름결합": 성이름결합,
            "id_label": primary["id_label"],
        }

    if all_repeat:
        reason = [
            f"{len(named_results)}개 시트에 같은 명렬이 반복돼 가장 큰 시트만 사용했습니다."
        ]
        return {
            "students": primary["students"], "extra_reasons": reason, "sheet_names": None,
            "건너뜀": primary["건너뜀"], "상태표기건너뜀": primary["상태표기건너뜀"],
            "중복": primary["중복"], "header_found": primary["header_found"],
            "성이름결합": primary["성이름결합"], "id_label": primary["id_label"],
        }

    # 부분 겹침 — 합집합을 쓰되 확인을 요구한다.
    merged, skipped, status_skipped, duplicate = _union([(primary_name, primary)] + ordered[1:])
    reason = [f"시트 간 학번이 {total_overlap}건 겹쳐 합집합으로 처리했습니다. 확인해 주세요."]
    return {
        "students": merged, "extra_reasons": reason, "sheet_names": sheet_names,
        "건너뜀": skipped, "상태표기건너뜀": status_skipped, "중복": duplicate,
        "header_found": primary["header_found"], "성이름결합": 성이름결합,
        "id_label": primary["id_label"],
    }


def detect_roster(path) -> dict:
    """명단 파일에서 학번·이름 쌍을 감지한다. LLM을 거치지 않는 로컬 판정.

    엑셀은 시트를 이어붙이지 않고 시트별로 추출한 뒤 학번 집합을 비교해 합칠지
    (교집합 0), 하나만 쓸지(교집합 커서 반복 등재로 판단), 확인을 요구하며 합칠지
    (부분 겹침)를 결정한다(_merge_sheet_rosters). 데이터가 잡힌 시트가 1개면
    회귀 없이 기존과 동일하게 동작한다.
    """
    path = Path(path)
    읽기오류 = ""
    sheets: list = []
    if _looks_like_legacy_xls(path):
        # 텍스트 경로로 보내면 OLE2 바이너리가 깨진 문자열로 읽혀 예외 없이 0명이 된다.
        읽기오류 = "구형 .xls 형식은 읽을 수 없습니다. 엑셀에서 .xlsx로 다시 저장해 주세요."
    else:
        try:
            sheets = _sheets_from_xlsx(path) if is_table(path) else [("", _rows_from_text(path))]
        except Exception as exc:
            # 사유를 버리면 손상 파일·형식 미지원·학생 없음이 전부 "0명"으로 똑같이 보인다.
            sheets = []
            읽기오류 = f"{type(exc).__name__}: {exc}"

    return _roster_from_sheets(sheets, str(path), 읽기오류)


def _roster_from_sheets(sheets, 출처: str, 읽기오류: str = "") -> dict:
    """(시트명, 행 목록) 쌍의 목록에서 명렬 결과를 조립한다.

    detect_roster(파일)와 클립보드 경로가 같은 판정 로직을 공유하기 위한
    공용 몸통이다 — 입력원만 다르고 헤더/패턴 판정·시트 병합·확인사유는
    한 곳에서만 유지한다.
    """
    per_sheet = [(name, _detect_from_rows(rows)) for name, rows in sheets]
    data_sheets = [(name, r) for name, r in per_sheet if r["students"]]

    if data_sheets:
        merged = _merge_sheet_rosters(data_sheets)
        students = merged["students"]
        skipped = merged["건너뜀"]
        status_skipped = merged["상태표기건너뜀"]
        duplicate = merged["중복"]
        성이름결합 = merged["성이름결합"]
        시트합침 = merged["sheet_names"]
        students = students if 시트합침 else keep_whole_classes(students)
        if merged["header_found"]:
            방식 = "표헤더"
            확인사유 = list(merged["extra_reasons"]) + _confirm_reasons(
                students, skipped, duplicate, merged["id_label"]
            )
        else:
            방식 = "패턴"
            확인사유 = ["표 헤더를 찾지 못해 패턴으로 추정했습니다."] + list(merged["extra_reasons"])
    else:
        students = []
        시트합침 = None
        성이름결합 = False
        skipped = sum(r["건너뜀"] for _, r in per_sheet)
        status_skipped = sum(r["상태표기건너뜀"] for _, r in per_sheet)
        duplicate = sum(r["중복"] for _, r in per_sheet)
        방식 = "실패"
        header_found_any = any(r["header_found"] for _, r in per_sheet)
        if header_found_any:
            id_label = next((r["id_label"] for _, r in per_sheet if r["header_found"]), "")
            확인사유 = _confirm_reasons(students, skipped, duplicate, id_label)
        else:
            확인사유 = ["표 헤더를 찾지 못해 패턴으로 추정했습니다."]

    result = {
        "students": students, "출처": 출처, "방식": 방식,
        "확인필요": bool(확인사유), "확인사유": 확인사유,
        "건너뜀": skipped, "상태표기건너뜀": status_skipped, "중복": duplicate,
    }
    if 읽기오류:
        result["읽기오류"] = 읽기오류
    if 성이름결합:
        result["성이름결합"] = True
    if 시트합침:
        result["시트합침"] = 시트합침
    return result


def issue_tokens(roster: dict, submitted_ids, existing: dict | None = None) -> dict:
    """제출자에게만 무작위 토큰을 발급한다. 순번이 아닌 난수여야 역추적이 어렵다."""
    mapping = {"활동": (existing or {}).get("활동"), "map": dict((existing or {}).get("map", {}))}
    submitted = {str(s) for s in submitted_ids}
    used = set(mapping["map"].values())
    for student in roster.get("students", []):
        sid = str(student.get("학번", ""))
        if sid not in submitted or sid in mapping["map"]:
            continue
        while True:
            token = "S-" + secrets.token_hex(2).upper()
            if token not in used and not token[2:].isdigit():  # 네 자리 학번과 헷갈리지 않게
                break
        used.add(token)
        mapping["map"][sid] = token
    return mapping


SHORT_NAME_WARNING = "1자 이름은 일반명사 충돌 위험으로 본문 치환에서 제외함"

# CLI 계층 fail-closed 정책용. pseudonymize_text 자체는(품질 보호를 위해) 1자
# 이름을 치환하지 않는 현재 동작을 유지하지만, 그 결과 실명이 본문에 그대로
# 남아 LLM에 전송되는 것은 별개의 심각한 개인정보 문제다. 따라서 CLI(mask,
# memo)는 파이프라인 진입 전에 명렬을 검사해, 성 결합 후에도 1자 이름이
# 남아 있으면 저장 자체를 차단한다(경고-후-진행이 아니라 중단).
DETECTION_LIMIT_WARNING = (
    "⚠ 탐지 한계: 한자·영문 표기, 별명, 3자 이상 띄어쓰기, 명렬에 없는 사람"
    "(교사·가족·친구)의 이름은 탐지하지 못합니다. 이 도구는 위험을 줄일 뿐 "
    "0으로 만들지 않습니다."
)
# 골든리포트 §6 — "경고 0건"을 "안전하다"로 오인하지 않도록, mask 실행마다
# 경고 건수와 무관하게 이 문구를 항상 stdout에 출력한다(_cmd_mask 참고).

SHORT_NAME_BLOCK_MESSAGE = (
    "중단: 1자 이름 {n}건이 명렬에 있습니다. 1자 이름은 본문에서 안전하게 가릴 수 "
    "없어(일반명사 충돌) 그대로 전송될 위험이 있습니다. 명렬의 이름 열을 성이 포함된 "
    "전체 이름으로 고쳐 주세요(성·이름이 분리된 명렬이면 합쳐 주세요)."
)


def count_short_names(roster: dict) -> int:
    """본문에서 안전하게 가릴 수 없는 한 글자 이름의 수. 1건이라도 있으면 가명화를 멈춘다."""
    return sum(1 for s in roster.get("students", []) if len(base_name(s.get("이름", ""))) < 2)


def replaced_name_count(warnings: list[str]) -> int:
    """명단과 같은 이름을 '급우'로 바꾼 횟수. 이름은 돌려주지 않는다."""
    total = 0
    for warning in warnings:
        if "급우로 치환함" in warning:
            count = re.search(r"(\d+)회\)$", warning)
            total += int(count.group(1)) if count else 1
    return total


def pseudonymize_text(text: str, roster: dict, mapping: dict, owner_id=None, given_names: bool = False):
    """학번과 명렬 이름을 치환한다. 반환은 (글, 경고 목록)이다. 경고에는 이름이 들어 있으므로 출력하지 않는다.

    - 학번: 그 학생의 토큰으로 바꾼다. 토큰이 없는 미제출 학생의 학번은 [학번]으로 가린다.
    - 이름: 글쓴이(owner_id)의 이름만 자기 토큰으로 바꾸고, 다른 이름은 모두 '급우'로
      바꾼다. 동명이인이 있어 이름만으로는 누구의 토큰인지 정할 수 없다.
    - 성을 뺀 이름('하윤')은 가리지 않는다. 그것만으로는 누구인지 알기 어렵고, 이름이 같은
      작가나 작품 속 인물까지 바꿔 답안을 망가뜨린다. 교사의 관찰 기록에서는 대개 그 반
      학생이므로 given_names로 부르면 함께 가린다.
    - 한 글자 이름은 흔한 낱말과 겹쳐 바꾸지 않는다. CLI가 count_short_names로 먼저 막는다.
    """
    warnings: list[str] = []
    # 학번보다 먼저 가려야 번호가 쪼개지지 않는다.
    out, resident_count = RESIDENT_PATTERN.subn("[주민등록번호]", clean_text(text))
    if resident_count:
        warnings.append(f"본문에서 주민등록번호 {resident_count}건을 가림")
    out, phone_count = PHONE_PATTERN.subn("[전화번호]", out)
    if phone_count:
        warnings.append(f"본문에서 전화번호 {phone_count}건을 가림")
    owner_id = str(owner_id) if owner_id is not None else None
    tokens = mapping.get("map", {})
    # 글쓴이를 먼저 처리해야 동명이인이 있어도 자기 토큰을 받는다.
    students = sorted(roster.get("students", []), key=lambda s: str(s.get("학번", "")) != owner_id)

    for sid in {**tokens, **{str(s.get("학번", "")): None for s in students}}:
        for pattern in _id_patterns(str(sid)):
            out = pattern.sub(tokens.get(sid) or "[학번]", out)

    for student in students:
        name = student.get("이름", "")
        sid = str(student.get("학번", ""))
        if len(base_name(name)) < 2:
            if name and name in out:
                warnings.append(SHORT_NAME_WARNING)
            continue
        if sid == owner_id:
            if tokens.get(sid):
                out, count = _sub_patterns(out, _full_name_patterns(name), tokens[sid])
                if count:
                    warnings.append(f"본문에서 이름 '{name}'을 토큰으로 치환함(학번 {sid}, {count}회)")
            continue
        out, count = _sub_patterns(out, _full_name_patterns(name), "급우")
        if count:
            warnings.append(f"본문에서 급우 이름 '{name}'을 급우로 치환함(학번 {sid}, {count}회)" if tokens.get(sid)
                            else f"본문에서 미제출자 이름 '{name}'을 급우로 치환함({count}회)")

    if given_names:  # 모두 성과 이름을 먼저 바꾼 뒤에 본다
        for student in students:
            sid, given = str(student.get("학번", "")), given_name(student.get("이름", ""))
            if not given:
                continue
            own = tokens.get(sid) if sid == owner_id else None
            out, count = _sub_patterns(out, [_given_name_pattern(given)], own or "급우")
            if count and not own:
                warnings.append(f"본문에서 성을 뺀 이름 '{given}'을 급우로 치환함({count}회)")

    # 구글폼 응답 등에 로마자 실명이 담긴 이메일이 따라온다.
    out, mail_count = EMAIL_PATTERN.subn("[메일]", out)
    if mail_count:
        warnings.append(f"본문에서 이메일 주소 {mail_count}건을 가림")
    return out, warnings


def id_leak_count(texts, roster: dict) -> int:
    """가명화한 글에 남은 학번의 수. 1건이라도 있으면 저장하지 않는다."""
    return sum(1 for text in texts for level, code, _ in scan_leak(text, roster, scope="본문")
               if level == "FAIL" and code == "ID_LEAK")


TOKEN_PATTERN = re.compile(r"(?<![0-9A-Za-z])S-[0-9A-Fa-f]{4}(?![0-9A-Fa-f])")


def reidentify(value, mapping: dict):
    """토큰을 학번으로 되돌린다(로컬 재결합). 목록과 객체 안의 글도 함께 바꾼다."""
    back = {str(token).upper(): sid for sid, token in mapping.get("map", {}).items()}

    def restore(item):
        if isinstance(item, str):  # 모델이 토큰을 소문자로 적을 수 있다
            return re.sub(TOKEN_PATTERN.pattern, lambda m: back.get(m.group().upper(), m.group()), item, flags=re.I)
        if isinstance(item, list):
            return [restore(v) for v in item]
        if isinstance(item, dict):
            return {k: restore(v) for k, v in item.items()}
        return item

    return restore(value)


def scan_leak(text: str, roster: dict, scope: str = "구조"):
    """AI에 보내는 글에서 식별정보를 찾는다.

    학번, 이메일, 전화번호, 주민등록번호는 어디서든 FAIL이다. 이름은 구조 필드에서만 FAIL이고 본문에서는
    WARN이다. 흔한 낱말과 같은 이름이 있어 본문을 이름만으로 막을 수 없다.
    """
    text = clean_text(text)
    issues: list[tuple[str, str, str]] = []
    for sid in {str(s.get("학번", "")) for s in roster.get("students", [])}:
        if _found(text, _id_patterns(sid)):
            issues.append(("FAIL", "ID_LEAK", f"학번 {sid} 노출"))
    level = "FAIL" if scope == "구조" else "WARN"
    for name in {s.get("이름", "") for s in roster.get("students", [])}:
        if name and _found(text, _full_name_patterns(name)):
            issues.append((level, "NAME_LEAK", f"이름 '{name}' 노출({scope})"))
    if EMAIL_PATTERN.search(text):
        issues.append(("FAIL", "EMAIL_LEAK", f"이메일 주소 노출({scope})"))
    if PHONE_PATTERN.search(text):
        issues.append(("FAIL", "PHONE_LEAK", f"전화번호 노출({scope})"))
    if RESIDENT_PATTERN.search(text):
        issues.append(("FAIL", "RESIDENT_LEAK", f"주민등록번호 노출({scope})"))
    return issues


def scan_token_residue(text: str) -> list[str]:
    """최종 산출물에 남은 토큰을 찾는다(재결합 누락 감지)."""
    return TOKEN_PATTERN.findall(text)


def scan_id_in_narrative(text: str, roster: dict) -> list[str]:
    """서술문에 남은 학번. 재결합이 토큰을 학번으로 되돌리므로 토큰 검사로는 잡히지 않는다."""
    ids = {str(student.get("학번", "")) for student in roster.get("students", [])}
    return [sid for sid in ids if _found(clean_text(text), _id_patterns(sid))]


MEMO_HEADER_ALIASES = {"관찰메모", "메모", "특기사항"}
ANSWER_HEADER_ALIASES = {"본문", "답안", "답안내용", "작성내용", "응답"}


def _pick_data_sheet(sheets, has_data, sheet=None):
    """처리할 시트를 고른다. 반환은 (종류, 시트 목록)이다.

    - ("ok", [(이름, 행)]): 하나로 정해짐
    - ("multi", [(이름, 행), ...]): 데이터가 있는 시트가 둘 이상
    - ("invalid_sheet", [이름, ...]): --sheet로 지정한 시트가 없음
    - ("none", []): 데이터가 있는 시트가 없음
    """
    if sheet is not None:
        match = next(((name, rows) for i, (name, rows) in enumerate(sheets, start=1)
                      if sheet in (name, f"시트 {i}")), None)
        return ("ok", [match]) if match else ("invalid_sheet", _public_sheet_names(sheets, sheets))
    data = [(name, rows) for name, rows in sheets if has_data(rows)]
    return ("none" if not data else "ok" if len(data) == 1 else "multi", data)


def _public_sheet_names(chosen, sheets) -> list[str]:
    """화면에 낼 시트 이름. 학생마다 시트를 나눈 표처럼 이름이 든 시트는 '시트 N'으로 바꾼다."""
    out = []
    for name, rows in chosen:
        number = next(i for i, (title, _) in enumerate(sheets, start=1) if title == name)
        students = [base_name(s["이름"]) for _, r in sheets for s in _detect_from_rows(r)["students"]]
        hidden = any(student and student in re.sub(r"\s+", "", name) for student in students)
        out.append(f"시트 {number}" if hidden else name)
    return out


def _sheet_student_ids(rows, id_idx, header_row_idx) -> set:
    """시트에서 학번 형식(다섯 자리 숫자)에 맞는 값만 학번 집합으로 모은다."""
    ids = set()
    for i, row in enumerate(rows):
        if i == header_row_idx or id_idx >= len(row):
            continue
        sid = row[id_idx]
        if sid and STUDENT_ID.fullmatch(sid):
            ids.add(sid)
    return ids


def _merge_keyed_sheets(resolved, read):
    """학번이 열쇠인 시트 여러 개를 합쳐도 되는지 본다.

    학번이 겹치면 어느 값이 맞는지 알 수 없고, 열의 뜻이 다르면 다른 점수가 섞인다.
    둘 다 아니면 합친다. 반환은 ("id_overlap",) | ("label_mismatch",) | ("ok", 쌍, 빈 값 수).
    """
    seen: set[str] = set()
    for _name, rows, r in resolved:
        ids = _sheet_student_ids(rows, r["id_idx"], r["header_row_idx"])
        if seen & ids:
            return ("id_overlap",)
        seen |= ids
    if len({r["label"] for _, _, r in resolved}) > 1:
        return ("label_mismatch",)
    parts = [_keyed_pairs(rows, r, read) for _, rows, r in resolved]
    return ("ok", [pair for pairs, _ in parts for pair in pairs], sum(missing for _, missing in parts))


def _keyed_pairs(rows, r: dict, read) -> tuple[list, int]:
    """(학번, 값) 목록과 값이 비어 뺀 줄 수. read(행)이 None이면 빈 값이다."""
    pairs, missing = [], 0
    for i, row in enumerate(rows):
        sid = _cell(row, r["id_idx"])
        if i == r["header_row_idx"] or not STUDENT_ID.fullmatch(sid):
            continue
        value = read(row, r)
        if value is None:
            missing += 1
        else:
            pairs.append((sid, value))
    return pairs, missing


def _read_keyed_xlsx(path, sheet, resolve, read):
    """표에서 학번별 값을 읽는다. 답안·메모·점수·등급·합산이 함께 쓴다.

    resolve(행 목록)은 어느 열을 읽을지 정하고, read(행, 정한 열)은 값 하나를 읽는다.
    열은 시트마다 따로 정한다. 정할 수 없으면 고르지 않고 멈춘다.

    반환: None(열을 찾지 못함) | {"invalid_sheet"·"sheet_ambiguous"·"label_mismatch"·"ambiguous": True, ...}
          | (쌍, 빈 값 수, 열 문자, 열 이름, 합친 시트 이름 또는 None)
    """
    sheets = _sheets_from_xlsx(path)
    kind, chosen = _pick_data_sheet(sheets, lambda rows: resolve(rows)["status"] in ("ok", "ambiguous"), sheet=sheet)
    if kind == "invalid_sheet":
        return {"invalid_sheet": True, "sheets": chosen}
    resolved = [(name, rows, resolve(rows)) for name, rows in chosen]
    unclear = next((r for _, _, r in resolved if r["status"] == "ambiguous"), None)
    if unclear:
        return {"ambiguous": True, "candidates": unclear["candidates"]}
    if not resolved or any(r["status"] != "ok" for _, _, r in resolved):
        return None
    first = resolved[0][2]
    names = _public_sheet_names(chosen, sheets) if kind == "multi" else None
    merged = _merge_keyed_sheets(resolved, read)
    if merged[0] == "id_overlap":
        return {"sheet_ambiguous": True, "sheets": names}
    if merged[0] == "label_mismatch":
        return {"label_mismatch": True, "sheets": [
            {"sheet": name, "letter": r["letter"], "label": r["label"]}
            for name, (_, _, r) in zip(names, resolved)]}
    return merged[1], merged[2], first["letter"], first["label"], names


def _column_index(rows, header_row_idx: int, spec) -> int | None:
    """열 문자(J, AA)나 머리글로 지정한 열을 찾는다."""
    spec = str(spec or "").strip()
    if _COLUMN_LETTER_RE.fullmatch(spec):
        index = _col_index_from_letter(spec)
        if index < max((len(r) for r in rows), default=0):
            return index
    target = _normalize_header(spec)
    return next((j for j, c in enumerate(rows[header_row_idx]) if _normalize_header(c) == target), None)


def _column_found(rows, id_idx: int, header_row_idx: int, col_idx: int, label: str = "", letter: str = "",
                  **extra) -> dict:
    letter = letter or _col_letter(col_idx)
    return {"status": "ok", "id_idx": id_idx, "header_row_idx": header_row_idx, "col_idx": col_idx,
            "letter": letter, "label": label or _cell(rows[header_row_idx], col_idx) or letter, **extra}


def _resolve_memo_column(rows, aliases=MEMO_HEADER_ALIASES, column=None) -> dict:
    """메모(또는 답안 본문) 열을 정한다. column이 없으면 aliases의 머리글을 찾는다."""
    if column is not None and str(column).strip():
        id_idx, header = _find_label_row(rows)
        col_idx = _column_index(rows, header, column) if id_idx is not None else None
        return {"status": "not_found"} if col_idx is None else _column_found(rows, id_idx, header, col_idx)
    for i, row in enumerate(rows):
        id_idx = _id_column(row)
        col_idx = next((j for j, c in enumerate(row) if _normalize_header(c) in aliases), None)
        if id_idx is not None and col_idx is not None:
            return _column_found(rows, id_idx, i, col_idx)
    return {"status": "not_found"}


def _memo_has_data(rows, aliases=MEMO_HEADER_ALIASES, column=None) -> bool:
    return _resolve_memo_column(rows, aliases, column=column)["status"] == "ok"


def parse_memo_xlsx(path, sheet=None, aliases=MEMO_HEADER_ALIASES, column=None):
    """(학번, 글) 쌍과 합친 시트 이름을 읽는다. 읽지 못한 경우는 _read_keyed_xlsx와 같다."""
    result = _read_keyed_xlsx(path, sheet, lambda rows: _resolve_memo_column(rows, aliases, column=column),
                              lambda row, r: _cell(row, r["col_idx"]) or None)
    return (result[0], result[4]) if isinstance(result, tuple) else result


_MEMO_LINE = re.compile(r"^(\d+)\s*[:]?\s*(.*)$")


def parse_memo_text(path):
    """`학번: 메모` 또는 `학번 메모` 형식의 텍스트에서 (학번, 메모) 쌍을 추출한다."""
    found = (_MEMO_LINE.match(line.strip()) for line in _read_text(path).splitlines())
    return [(m.group(1), m.group(2).strip()) for m in found if m and m.group(2).strip()]


SCORE_HEADER_ALIASES = {"점수", "총점", "합계", "평가점수"}

# '총점'은 그 자체로 전체 합계를 뜻하므로 상위 병합 라벨(예: "소설 비평하기")을
# 붙이지 않는다. 반대로 '점수'/'합계'/'평가점수'는 여러 하위 영역(소설 비평하기,
# 시 비평하기 등)에 반복해서 나타날 수 있는 일반 라벨이라, 왼쪽에서 가장 가까운
# 상위 구간 라벨과 결합해야만("소설 비평하기 > 점수") 서로 구별된다.
GROUP_TERMINAL_ALIASES = {"총점"}

_COLUMN_LETTER_RE = re.compile(r"[A-Za-z]{1,3}")


def _col_letter(idx: int) -> str:
    """0-based 열 인덱스를 엑셀 열 문자로 변환한다(0->A, 25->Z, 26->AA)."""
    idx += 1
    letters = ""
    while idx > 0:
        idx, rem = divmod(idx - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def _col_index_from_letter(letter: str) -> int:
    """엑셀 열 문자를 0-based 인덱스로 변환한다(A->0, Z->25, AA->26)."""
    letter = letter.strip().upper()
    idx = 0
    for ch in letter:
        idx = idx * 26 + (ord(ch) - 64)
    return idx - 1


def _find_label_row(rows):
    """(학번 열, 그 행 번호). 제목 줄이나 문항 줄과 가려내는 기준이 학번 열이다. 없으면 (None, -1)."""
    for i, row in enumerate(rows):
        id_idx = _id_column(row)
        if id_idx is not None:
            return (id_idx, i)
    return (None, -1)


def _find_score_candidates(rows):
    """점수 열 후보를 [(열 번호, 이름), ...]으로 모두 찾는다.

    '점수'·'합계'는 영역마다 되풀이되므로 왼쪽에서 가장 가까운 구간 이름을 붙여
    구별한다("소설 비평하기 > 점수"). 병합된 칸은 첫 칸에만 값이 있어 구간 이름이 이어진다.
    """
    id_idx, header_row_idx = _find_label_row(rows)
    if id_idx is None:
        return []
    candidates = []
    current_group = None
    for j, cell in enumerate(rows[header_row_idx]):
        normalized = _normalize_header(cell)
        if j == id_idx or not normalized or normalized in NAME_HEADERS | NUMBER_HEADERS:
            continue
        if normalized in SCORE_HEADER_ALIASES:
            label = cell.strip()
            if normalized not in GROUP_TERMINAL_ALIASES and current_group:
                label = f"{current_group} > {label}"
            candidates.append((j, label))
        else:
            current_group = cell.strip()
    return candidates


def _resolve_score_column(rows, column=None):
    """점수 열을 정한다. 후보가 여럿이면 고르지 않는다(반 전체의 등급이 틀린 열에서 나온다)."""
    id_idx, header_row_idx = _find_label_row(rows)
    if id_idx is None:
        return {"status": "no_id"}
    candidates = dict(_find_score_candidates(rows))
    if column:
        col_idx = _column_index(rows, header_row_idx, column)
        return ({"status": "not_found"} if col_idx is None else
                _column_found(rows, id_idx, header_row_idx, col_idx, label=candidates.get(col_idx, "")))
    if not candidates:
        return {"status": "not_found"}
    if len(candidates) > 1:
        return {"status": "ambiguous", "candidates": [
            {"letter": _col_letter(idx), "label": label, "col_idx": idx} for idx, label in candidates.items()]}
    col_idx, label = next(iter(candidates.items()))
    return _column_found(rows, id_idx, header_row_idx, col_idx, label=label)


def _parse_column_range(spec: str):
    """'E:J' 형식의 열 범위를 (시작 col_idx, 끝 col_idx) 0-based 포함 구간으로
    변환한다. 형식이 올바르지 않으면 None."""
    m = re.fullmatch(r"\s*([A-Za-z]{1,3})\s*:\s*([A-Za-z]{1,3})\s*", spec or "")
    if not m:
        return None
    start = _col_index_from_letter(m.group(1))
    end = _col_index_from_letter(m.group(2))
    if start > end:
        start, end = end, start
    return start, end


def _parse_number(cell):
    """숫자 문자열을 float로 변환한다. 비었거나 숫자가 아니면 None."""
    try:
        return float(cell) if cell else None
    except ValueError:
        return None


def parse_score_xlsx(path, column=None, sheet=None):
    """(쌍, 점수 없는 줄 수, 열 문자, 열 이름, 합친 시트 이름). 실패는 _read_keyed_xlsx와 같다."""
    return _read_keyed_xlsx(path, sheet, lambda rows: _resolve_score_column(rows, column=column),
                            lambda row, r: _parse_number(_cell(row, r["col_idx"])))


def _resolve_grade_column(rows, column) -> dict:
    id_idx, header_row_idx = _find_label_row(rows)
    col_idx = _column_index(rows, header_row_idx, column) if id_idx is not None else None
    return {"status": "not_found"} if col_idx is None else _column_found(rows, id_idx, header_row_idx, col_idx)


def parse_grade_xlsx(path, column, sheet=None):
    """점수 대신 등급(A/B/C, 상/중/하)을 그대로 읽는다. (쌍, 등급 없는 줄 수, 합친 시트 이름)."""
    result = _read_keyed_xlsx(path, sheet, lambda rows: _resolve_grade_column(rows, column),
                              lambda row, r: _cell(row, r["col_idx"]) or None)
    return (result[0], result[1], result[4]) if isinstance(result, tuple) else result


def _resolve_sum_column(rows, bounds) -> dict:
    id_idx, header_row_idx = _find_label_row(rows)
    if id_idx is None:
        return {"status": "not_found"}
    start, end = bounds
    headers = [_cell(rows[header_row_idx], c) for c in range(start, end + 1)]
    # 같은 범위라도 시트마다 다른 문항이면 이름이 달라져 합치지 않는다.
    return _column_found(rows, id_idx, header_row_idx, start, label=" · ".join(h for h in headers if h),
                         letter=f"{_col_letter(start)}~{_col_letter(end)}", end=end)


def _sum_cells(row, r: dict) -> float | None:
    values = [_parse_number(_cell(row, c)) for c in range(r["col_idx"], r["end"] + 1)]
    values = [v for v in values if v is not None]
    return sum(values) if values else None


def parse_sum_columns_xlsx(path, column_range, sheet=None):
    """문항별 점수만 있는 표에서 범위(E:J)의 숫자를 더한다. (쌍, 점수 없는 줄 수, 합친 시트 이름)."""
    bounds = _parse_column_range(column_range)
    if bounds is None:
        return None
    result = _read_keyed_xlsx(path, sheet, lambda rows: _resolve_sum_column(rows, bounds), _sum_cells)
    return (result[0], result[1], result[4]) if isinstance(result, tuple) else result


def _xlsx_is_empty(path) -> bool:
    return not any(any(c.strip() for c in row) for _, rows in _sheets_from_xlsx(path) for row in rows)


def _mask_pairs(pairs, roster: dict, mapping: dict, field: str, given_names: bool = False) -> tuple[list[dict], int, int]:
    """(학번, 글)을 토큰 항목으로 바꾼다. 반환은 (항목, 토큰이 없어 뺀 수, 이름 치환 경고 수)."""
    items, excluded, warned = [], 0, 0
    for sid, text in pairs:
        token = mapping.get("map", {}).get(str(sid))
        if token is None:
            excluded += 1
            continue
        masked, warnings = pseudonymize_text(text, roster, mapping, owner_id=str(sid), given_names=given_names)
        warned += len(warnings)
        items.append({"토큰": token, field: masked})
    return items, excluded, warned


MAPPING_GLOB = "매핑*.json"

# 가명처리 파이프라인이 로컬에 남기는 모든 중간 산출물. 명렬(전체 학급 실명
# 원장)도 매핑표와 마찬가지로 무기한 평문으로 남으면 안 되므로 파기·잔존
# 감지 대상에 포함한다. 확인*.html(confirm-html 산출)·검수*.html(검수 화면
# 산출)은 실명을 담은 보기용 파일이라 같은 그물에 넣는다 — 스킬 폴더의
# 템플릿(tools/*.html)은 활동 폴더 밖이므로 이 글롭에 걸리지 않는다.
# 활동준비(로컬전용)는 실제 경로와 학생 연결을 담으므로 같은 파기 그물에 둔다.
SENSITIVE_GLOBS = ("매핑*.json", "명렬*.json", "관찰메모*.json", "참고메모*.json", "점수*.json",
                   "토큰본*.json", "제출자*.json", "제출자*.txt", "검수번들*.json", "검수본*.json",
                   "배분*.json", "생성계약*.json", "세특실행*.json", "세특작성*.json",
                   "세특학생묶음*.json", "토큰초안*.json", "토큰확정*.json",
                   "의미검수*.json", "실명초안*.json", "검수diff(AI용)*.json", ".review_diff_verified.json",
                   "활동준비(로컬전용)*.json", ".세특활동진행중.json", "생성입력*.json", "책정보*.json",
                   "페이지매핑*.json", "마스킹안내*.json", "전사*.json", "마스킹요약*.json",
                   "확인*.html", "검수*.html")

# 활동 폴더를 지정해도 결과·작업 폴더에 남은 민감 파일까지 찾는다.
SENSITIVE_SUBDIRS = ((), ("세특 결과",), ("세특 결과", "작업파일"), ("작업파일",))
SENSITIVE_WORK_DIRS = ("마스킹사본", "인적크롭", "스캔원본")


def load_mapping(path):
    try:
        with open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def detect_stale_artifacts(dir_path) -> list:
    """이전 실행이 비정상 종료돼 남은 가명처리 중간 산출물(매핑표·명렬·관찰메모·
    점수·토큰본)을 찾는다(실행 전 점검용). 이름·학번 등 내용은 반환하지 않고
    파일 경로만 반환한다.
    """
    found: set[Path] = set()
    for parts in SENSITIVE_SUBDIRS:
        base = Path(dir_path).joinpath(*parts)
        for pattern in SENSITIVE_GLOBS:
            found.update(base.glob(pattern))
            found.update(base.glob(pattern + ".tmp"))  # 저장하다 멈춘 흔적에도 같은 내용이 있다
        for dname in SENSITIVE_WORK_DIRS:
            sub = base / dname
            if sub.is_dir():
                found.update(p for p in sub.rglob("*") if p.is_file())
    return sorted(found)


def destroy_artifacts(dir_path) -> list[Path]:
    """민감 산출물을 모두 지우고 지운 경로를 돌려준다."""
    destroyed = detect_stale_artifacts(dir_path)
    for path in destroyed:
        path.unlink()
    for parts in SENSITIVE_SUBDIRS:
        for dname in SENSITIVE_WORK_DIRS:
            sub = Path(dir_path).joinpath(*parts, dname)
            for folder in [*sorted((p for p in sub.rglob("*") if p.is_dir()), reverse=True), sub] if sub.is_dir() else []:
                try:
                    folder.rmdir()
                except OSError:
                    pass
    return destroyed


# ---------------------------------------------------------------------------
# 잠금 파일 감지 — 엑셀은 파일을 여는 동안 같은 폴더에 "~$파일명" 잠금 파일을
# 만든다. 잠금이 보이면 교사가 아직 저장하지 않은 옛 저장본을 읽을 위험이
# 있으므로 경고 한 줄을 내되, 차단하지는 않는다(읽기 자체는 가능하다).
# ---------------------------------------------------------------------------

LOCK_WARNING = "이 파일이 엑셀에 열려 있습니다. 저장하셨는지 확인해 주세요."


def _warn_if_excel_lock(path) -> None:
    path = Path(path)
    try:
        if path.with_name("~$" + path.name).exists():
            print(LOCK_WARNING)
    except OSError:
        pass


# ---------------------------------------------------------------------------
# 구조 지문 — "어느 파일·버전이 진본인가"는 CLI fail-closed가 작동하지 않는
# 유일한 계층이다(백업본 오선택·작년 파일·미저장 엑셀). 확정한 파일명과 구조
# (시트명 목록·헤더행 해시·인원수)를 활동프로파일에 기록해 두고, 다음 실행에서
# 대조해 불일치면 멈춘다. 지문에는 실명·학번이 절대 들어가지 않는다 — 헤더
# 행(열 이름)만 해시하고, 나머지는 집계값이다.
# ---------------------------------------------------------------------------

def _structure_fingerprint(path, roster: dict) -> dict:
    """명단 파일의 구조 지문을 만든다: 시트명 목록·헤더행 해시·인원수."""
    import hashlib

    path = Path(path)
    시트명: list[str] = []
    header_lines: list[str] = []
    sheet_list = _sheets_from_xlsx(path) if is_table(path) else [("", _rows_from_text(path))]
    for name, rows in sheet_list:
        시트명 += _public_sheet_names([(name, rows)], sheet_list)
        _, _, _, header_row_idx = _find_header_indices(rows)
        if 0 <= header_row_idx < len(rows):
            header_lines.append("\t".join(rows[header_row_idx]))
    digest = hashlib.sha256("\n".join(header_lines).encode("utf-8")).hexdigest()[:16]
    return {
        "시트명": 시트명,
        "헤더행해시": digest,
        "인원수": len(roster.get("students", [])),
    }


def _fingerprint_diffs(profile: dict, file_name: str, fingerprint: dict) -> list[str]:
    """기록된 지문과 이번 실행을 대조해 사람이 읽을 차이 목록을 만든다.

    빈 목록이면 일치. 파일명·학생 이름이 아닌 시트명은 출력해도 되고,
    인원수는 집계값이라 안전하다.
    """
    recorded = profile.get("구조지문")
    if not isinstance(recorded, dict):
        return []
    diffs: list[str] = []
    old_file = profile.get("명단파일")
    if old_file and old_file != file_name:
        diffs.append(f"명단 파일이 지난번과 다릅니다: {old_file} → {file_name}.")
    old_n = recorded.get("인원수")
    new_n = fingerprint["인원수"]
    if old_n is not None and old_n != new_n:
        diffs.append(f"인원수가 {old_n}명→{new_n}명으로 달라졌습니다.")
    old_sheets = recorded.get("시트명")
    if old_sheets is not None and list(old_sheets) != fingerprint["시트명"]:
        diffs.append(
            "시트 구성이 달라졌습니다: "
            f"{', '.join(old_sheets) or '(없음)'} → {', '.join(fingerprint['시트명']) or '(없음)'}."
        )
    if recorded.get("헤더행해시") and recorded["헤더행해시"] != fingerprint["헤더행해시"]:
        diffs.append("표의 머리글(열 구성)이 지난번과 다릅니다.")
    return diffs


# ---------------------------------------------------------------------------
# CLI — 명렬(실명·학번)이 LLM 컨텍스트로 들어가지 않도록, 에이전트는 이 CLI를
# subprocess로 실행하고 stdout의 요약(인원수·건수)만 읽는다.
# stdout/stderr에는 이름·학번을 절대 출력하지 않는다 — 이 계약이 기능의 전부다.
# ---------------------------------------------------------------------------

def _read_json(path):
    # utf-8-sig: 교사가 명렬.json/활동프로파일.json 등을 메모장에서 열어 다시
    # 저장하면 BOM이 붙는다 — 붙어 있으면 제거하고, 없으면 그대로 읽는다.
    with open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def _open_private(path):
    """민감 파일을 소유자 전용 권한(0o600)으로 만들어 여는 텍스트 쓰기 헬퍼.

    일반 open(..., "w")은 POSIX(macOS/Linux)에서 umask 기본값 기준 0644가 되어
    같은 컴퓨터의 다른 계정이 명렬·매핑표를 읽을 수 있다. os.open에 0o600을
    직접 주면 파일이 생기는 순간부터 소유자만 읽고 쓴다. Windows에서는 mode
    비트가 무시되지만 사용자 프로필 폴더의 ACL이 이미 계정별로 보호하므로
    그대로 두면 된다. O_CREAT의 mode는 신규 생성에만 적용되므로 — 구버전이
    0644로 만든 확인.html을 다시 쓰거나, 크래시가 남긴 0644짜리 .tmp 잔재를
    _write_json이 재사용하는 경우 — 기존 파일·잔존 tmp의 낡은 권한을 열린
    fd에 대한 fchmod로 0o600으로 좁힌다(Windows엔 fchmod가 없어 건너뛴다).
    """
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    if hasattr(os, "fchmod"):
        os.fchmod(fd, 0o600)
    return os.fdopen(fd, "w", encoding="utf-8")


def _write_json(obj, path) -> None:
    """임시 파일에 쓰고 원자적으로 교체한다.

    절단 쓰기(open "w")는 쓰는 도중 죽으면 파일을 반쯤 남긴다. 매핑표가 그렇게
    깨지면 토큰을 실명으로 되돌릴 방법이 사라져 그 활동의 산출물이 통째로
    쓸모없어진다 — 되돌릴 수 없는 손실이라 원자적 저장이 맞다.

    임시 파일은 _open_private로 0o600으로 만든다 — os.replace는 임시 파일의
    권한을 그대로 넘기므로 최종 파일도 0o600이 된다(예전에 0644로 만들어진
    파일도 다시 쓰는 순간 좁혀진다).
    """
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    with _open_private(tmp) as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    _replace(tmp, path)


def _replace(tmp: Path, path: Path) -> None:
    """윈도우는 다른 곳에서 읽는 중인 파일을 바꾸지 못하므로 잠깐 기다려 다시 한다.

    끝내 못 바꾸면 임시 파일을 남기지 않는다(학생 자료가 들어 있다).
    """
    import time
    for wait in (0.02, 0.05, 0.1, 0.2, 0.4, 0):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if not wait:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(wait)


def _apply_roster_profile(input_path, profile_path, roster) -> int:
    """활동프로파일에 명단 파일·구조 지문을 기록하고, 기록이 있으면 대조한다.

    불일치면 exit 1 — 명렬.json을 새로 쓰기 전에 호출해야 낡은 지문과 다른
    명단이 조용히 하류로 흐르지 않는다(fail-closed). 프로파일의 다른 키
    (활동명·목표바이트 등)는 그대로 보존한다.
    """
    profile_path = Path(profile_path)
    profile: dict = {}
    if profile_path.exists():
        try:
            loaded = _read_json(profile_path)
        except (OSError, ValueError):
            print("활동프로파일을 읽지 못해 구조 지문을 대조할 수 없습니다. 파일이 온전한지 확인해 주세요.")
            return 1
        if isinstance(loaded, dict):
            profile = loaded

    file_name = Path(input_path).name
    fingerprint = _structure_fingerprint(input_path, roster)
    diffs = _fingerprint_diffs(profile, file_name, fingerprint)
    if diffs:
        print("중단: 지난번에 확정한 명단 파일과 다릅니다.")
        for diff in diffs:
            print(f"  - {diff}")
        print(
            "일부러 바꾸신 것이면(전입·전출, 파일 교체 등) 활동프로파일의 '구조지문'을 "
            "지운 뒤 다시 실행해 주세요."
        )
        return 1

    first_time = "구조지문" not in profile
    profile["명단파일"] = file_name
    profile["구조지문"] = fingerprint
    _write_json(profile, profile_path)
    if first_time:
        print("활동프로파일에 명단 파일과 구조 지문을 기록했습니다. 다음부터는 자동으로 대조합니다.")
    else:
        print("지난번과 같은 명단 파일·구조입니다(구조 지문 일치).")
    return 0


def _cmd_roster(args) -> int:
    _warn_if_excel_lock(args.input)
    roster = detect_roster(args.input)

    n = len(roster.get("students", []))
    if n == 0:
        읽기오류 = roster.get("읽기오류")
        if 읽기오류:
            # 0명의 원인을 밝히지 않으면 손상·미지원·빈 표가 구별되지 않는다.
            print(f"명렬 인식: 0명. 파일을 읽지 못했습니다 — {읽기오류}")
        else:
            print("명렬 인식: 0명. 학번·이름 두 열이 있는 표(엑셀) 또는 '학번 이름' 형식의 "
                  "텍스트로 다시 붙여넣어 주세요.")
        return 1

    if args.profile:
        rc = _apply_roster_profile(args.input, args.profile, roster)
        if rc != 0:
            return rc

    _write_json(roster, args.out)
    print(f"명렬 인식: {n}명 (방식: {roster.get('방식', '?')}). 이름은 출력하지 않습니다.")
    시트합침 = roster.get("시트합침")
    if 시트합침:
        print(f"{len(시트합침)}개 시트를 합쳐 {n}명 인식했습니다.")
    if roster.get("성이름결합"):
        print("성 열과 이름 열을 합쳐 전체 이름으로 사용합니다.")
    duplicate = roster.get("중복", 0)
    if duplicate > 0:
        print(f"경고: 학번 중복으로 {duplicate}개 행을 채택하지 않았습니다. "
              f"원본의 학생 수가 {n}명이 맞는지 확인해 주세요.")
    for reason in roster.get("확인사유", []):
        print(f"확인필요: {reason}")
    skipped = roster.get("건너뜀", 0)
    if skipped > 0:
        msg = f"경고: {skipped}개 행을 건너뛰었습니다(학번 또는 이름이 비어 있음). 명단을 확인해 주세요."
        if roster.get("상태표기건너뜀", 0) > 0:
            msg += " (상태 표기 행 포함)"
        print(msg)
    short = count_short_names(roster)
    if short > 0:
        print(
            f"경고: 1자 이름 {short}건이 명렬에 있습니다. 본문에서 안전하게 가릴 수 없어"
            "(일반명사 충돌) mask/memo 단계에서 저장이 차단됩니다. 명렬의 이름 열을 성이 "
            "포함된 전체 이름으로 고쳐 주세요(성·이름이 분리된 명렬이면 합쳐 주세요)."
        )
    return 0


def _load_submitted_ids(args, roster: dict) -> list[str]:
    if getattr(args, "submitted_all", False):
        return [str(s.get("학번", "")) for s in roster.get("students", []) if s.get("학번")]
    if getattr(args, "submitted_from_answers", None):
        ans_path = Path(args.submitted_from_answers)
        result = parse_memo_xlsx(ans_path, sheet=getattr(args, "sheet", None), aliases=ANSWER_HEADER_ALIASES)
        if result is None or isinstance(result, dict):
            raise ValueError("답안 xlsx에서 제출자 학번을 추출하지 못했습니다(학번·본문 열과 시트를 확인하세요).")
        pairs, _ = result
        return [str(sid).strip() for sid, body in pairs if str(sid).strip() and str(body).strip()]
    if args.submitted:
        return [s.strip() for s in args.submitted.split(",") if s.strip()]
    with open(args.submitted_from, encoding="utf-8-sig") as f:
        return [line.strip() for line in f if line.strip()]


def _cmd_issue(args) -> int:
    roster = _read_json(args.roster)
    submitted_ids = _load_submitted_ids(args, roster)
    existing = None
    if Path(args.out).exists():
        existing = _read_json(args.out)
    mapping = issue_tokens(roster, submitted_ids, existing=existing)
    _write_json(mapping, args.out)
    total = len(roster.get("students", []))
    issued = len(mapping.get("map", {}))
    not_issued = max(total - issued, 0)
    print(f"토큰 발급: 제출자 {issued}명, 미발급(미제출) {not_issued}명.")
    return 0


def _cmd_mask(args) -> int:
    roster = _read_json(args.roster)
    mapping = _read_json(args.mapping)
    short = count_short_names(roster)
    if short > 0:
        print(SHORT_NAME_BLOCK_MESSAGE.format(n=short))
        return 1

    pairs = [(str(item.get("학번", "")), item.get("본문", "")) for item in _read_json(args.input).get("items", [])]
    out_items, missing, total_warnings = _mask_pairs(pairs, roster, mapping, "본문")
    if missing > 0:
        print(
            f"가명화 중단: 매핑(토큰)이 없는 학번 {missing}건. "
            "명렬 인식에서 누락되었을 수 있습니다 — roster 출력의 인원수를 확인하세요."
        )
        return 1
    leak_count = id_leak_count((item["본문"] for item in out_items), roster)
    if leak_count > 0:
        print(f"가명화 중단: 학번 유출 {leak_count}건이 발견되어 저장하지 않았습니다.")
        return 1

    _write_json({"items": out_items}, args.out)
    print(f"가명화: {len(out_items)}건 처리, 본문 이름 치환 경고 {total_warnings}건, 학번 유출 0건.")
    # 경고가 0건이어도 안전하다는 뜻이 아니므로 매번 알린다.
    print(DETECTION_LIMIT_WARNING)
    return 0


def _sheet_error_message(result):
    """parse_memo_xlsx/parse_score_xlsx 등의 시트 선택 오류 반환값을 안내 문구로
    바꾼다. 시트 관련 오류가 아니면 None(호출부가 기존 처리를 계속하게 한다).

    데이터가 있는 시트가 여럿이어도 학번이 겹치지 않고 라벨이 같으면 호출부가
    이미 자동으로 합쳐 정상 반환했을 것이므로, 여기 도달하는 두 경우는 진짜
    확인이 필요한 경우뿐이다: 학번이 겹쳐 병합이 안전하지 않거나(sheet_ambiguous),
    시트마다 같은 열이 다른 의미를 가리키거나(label_mismatch)."""
    if not isinstance(result, dict):
        return None
    if result.get("invalid_sheet"):
        lines = ["지정한 시트를 찾을 수 없습니다. 유효한 시트명:"]
        lines.extend(f"  {name}" for name in result["sheets"])
        return "\n".join(lines)
    if result.get("sheet_ambiguous"):
        names = result["sheets"]
        lines = [
            f"시트 간 학번이 겹쳐 {len(names)}개 시트를 자동으로 합칠 수 없습니다. "
            "--sheet 로 지정해 주세요."
        ]
        lines.extend(f"  {name}" for name in names)
        lines.append(f"예: --sheet {names[0]}")
        return "\n".join(lines)
    if result.get("label_mismatch"):
        entries = result["sheets"]
        letters = {e["letter"] for e in entries}
        if len(letters) == 1:
            headline = f"시트마다 {next(iter(letters))}열의 의미가 다릅니다. --sheet 로 지정해 주세요."
        else:
            headline = "시트마다 열의 의미가 다릅니다. --sheet 로 지정해 주세요."
        lines = [headline]
        lines.extend(f"  {e['sheet']}  {e['letter']}열 — {e['label']}" for e in entries)
        return "\n".join(lines)
    return None


def _cmd_memo(args) -> int:
    """교사 관찰 메모 파일을 토큰화한다. 대화창에 실명·학번을 적지 않게 하려는 명령이다."""
    roster = _read_json(args.roster)
    mapping = _read_json(args.mapping)
    short = count_short_names(roster)
    if short > 0:
        print(SHORT_NAME_BLOCK_MESSAGE.format(n=short))
        return 1

    input_path = Path(args.input)
    merged_sheets = None
    if is_table(input_path):
        if _xlsx_is_empty(input_path):
            print("메모 파일이 비어 있습니다.")
            return 1
        result = parse_memo_xlsx(input_path, sheet=args.sheet, column=args.column)
        sheet_error = _sheet_error_message(result)
        if sheet_error is not None:
            print(sheet_error)
            return 1
        if result is None:
            print(f"지정한 메모 열('{args.column}')을 찾지 못했습니다." if args.column
                  else "메모 열 헤더를 '관찰 메모'로 지정해 주세요")
            return 1
        pairs, merged_sheets = result
    elif input_path.suffix.lower() in (".txt", ".md"):
        if not _read_text(input_path).strip():
            print("메모 파일이 비어 있습니다.")
            return 1
        pairs = parse_memo_text(input_path)
    else:
        print("지원하지 않는 입력 형식입니다. xlsx 또는 txt/md 파일을 사용해 주세요.")
        return 1
    if not pairs:
        print(
            "메모를 한 건도 읽지 못했습니다. 텍스트 파일은 '학번: 메모' 형식인지, "
            "엑셀은 메모 열 헤더가 '관찰 메모'인지 확인해 주세요."
        )
        return 1

    out_items, excluded, total_warnings = _mask_pairs(pairs, roster, mapping, "메모", given_names=True)
    leak_count = id_leak_count((item["메모"] for item in out_items), roster)
    if leak_count > 0:
        print(f"관찰 메모 중단: 학번 유출 {leak_count}건이 발견되어 저장하지 않았습니다.")
        return 1

    _write_json({"items": out_items}, args.out)
    merge_note = f" ({len(merged_sheets)}개 시트 합침)" if merged_sheets else ""
    if not out_items:
        print(f"수집 0건{merge_note} — 읽은 메모 {excluded}건이 모두 매핑에 없는 학번입니다(미제출자 확인 필요).")
        return 0
    print(
        f"관찰 메모: {len(out_items)}건 수집{merge_note}({excluded}건은 매핑 없음으로 제외). "
        f"본문 이름 치환 경고 {total_warnings}건, 학번 유출 0건."
    )
    return 0


def _cmd_answers(args) -> int:
    """반 전체가 한 표(학번·본문 열)로 정리된 답안을 바로 토큰화한다."""
    roster = _read_json(args.roster)
    mapping = _read_json(args.mapping)
    short = count_short_names(roster)
    if short > 0:
        print(SHORT_NAME_BLOCK_MESSAGE.format(n=short))
        return 1

    input_path = Path(args.input)
    if _looks_like_legacy_xls(input_path):
        print("구형 .xls 파일입니다. 엑셀에서 xlsx로 다시 저장해 주세요.")
        return 1
    if not is_table(input_path):
        print("지원하지 않는 입력 형식입니다. xlsx 파일을 사용해 주세요.")
        return 1
    if _xlsx_is_empty(input_path):
        print("답안 파일이 비어 있습니다.")
        return 1

    result = parse_memo_xlsx(input_path, sheet=args.sheet, aliases=ANSWER_HEADER_ALIASES)
    sheet_error = _sheet_error_message(result)
    if sheet_error is not None:
        print(sheet_error)
        return 1
    if result is None:
        print(f"답안 본문 열 헤더를 {sorted(ANSWER_HEADER_ALIASES)} 중 하나로 지정해 주세요")
        return 1
    pairs, merged_sheets = result
    if not pairs:
        print(
            "답안을 한 건도 읽지 못했습니다. 답안 본문 열 헤더가 "
            f"{sorted(ANSWER_HEADER_ALIASES)} 중 하나인지 확인해 주세요."
        )
        return 1

    titled = parse_memo_xlsx(input_path, sheet=args.sheet, column=args.title_column) if args.title_column else None
    titles = dict(titled[0]) if isinstance(titled, tuple) else {}
    pairs = [(sid, with_title(titles.get(sid), body)) for sid, body in pairs]
    out_items, excluded, total_warnings = _mask_pairs(pairs, roster, mapping, "본문")
    leak_count = id_leak_count((item["본문"] for item in out_items), roster)
    if leak_count > 0:
        print(f"답안 처리 중단: 학번 유출 {leak_count}건이 발견되어 저장하지 않았습니다.")
        return 1

    classes = {mapping["map"].get(str(s.get("학번"))): str(s.get("반") or "").strip() for s in roster.get("students", [])}
    for item in out_items:
        if classes.get(item["토큰"]):
            item["반"] = classes[item["토큰"]]
    if Path(args.out).exists():
        merged = {item["토큰"]: item for item in _read_json(args.out).get("items", [])}
        merged.update({item["토큰"]: item for item in out_items})
        out_items = list(merged.values())
    _write_json({"items": out_items}, args.out)

    merge_note = f" ({len(merged_sheets)}개 시트 합침)" if merged_sheets else ""
    if not out_items:
        print(f"수집 0건{merge_note} — 읽은 답안 {excluded}건이 모두 매핑에 없는 학번입니다(미제출자 확인 필요).")
        return 0
    print(
        f"답안 토큰화: {len(out_items)}건 처리{merge_note}({excluded}건은 매핑 없음으로 제외). "
        f"본문 이름 치환 경고 {total_warnings}건, 학번 유출 0건."
    )
    print(DETECTION_LIMIT_WARNING)
    return 0


def with_title(title, body) -> str:
    title = str(title or "").strip()
    return f"[제목] {title}\n\n{body}" if title else str(body)


def _save_values(args, pairs, missing: int, key: str, source: str, lead: str = "") -> int:
    """학번별 점수·등급을 토큰으로 바꿔 저장하고 인원과 분포만 출력한다."""
    if not pairs and missing == 0:
        print(f"{key}를 한 건도 읽지 못했습니다. 학번 열과 {key} 열이 있는지 확인해 주세요." if key == "점수" else
              f"{key}을 한 건도 읽지 못했습니다. 학번 열과 {key} 열이 있는지 확인해 주세요.")
        return 1
    tokens = _read_json(args.mapping).get("map", {})
    found = [(tokens.get(str(sid)), value) for sid, value in pairs]
    items = [{"토큰": token, key: _to_json_number(value) if key == "점수" else value} for token, value in found if token]
    _write_json({"items": items}, args.out)

    counts = Counter(item[key] for item in items)
    if key == "점수":
        spread = ", ".join(f"{v}점 {n}명" for v, n in sorted(counts.items(), reverse=True))
    else:
        spread = ", ".join(f"{v} {n}명" for v, n in counts.most_common())
    print(f"{lead}{key} 수집: {len(items)}명{f'(열: {source})' if source else ''}. "
          + (f"분포 — {spread}. " if items else "")
          + f"제외: 매핑 없음 {len(found) - len(items)}건, {key} 없음 {missing}건.")
    return 0


def _to_json_number(v: float):
    """정수값이면 int로, 아니면 float 그대로 저장한다(15.0 -> 15, 15.5 -> 15.5)."""
    return int(v) if float(v).is_integer() else v


def _parse_element_column_specs(specs) -> tuple[list[tuple[str, str]], str | None]:
    """`평가요소=열` 반복 인자를 검증해 (이름, 열) 목록으로 바꾼다."""
    parsed: list[tuple[str, str]] = []
    seen: set[str] = set()
    for raw in specs or []:
        if not isinstance(raw, str) or "=" not in raw:
            return [], "--element-column은 '평가요소=열' 형식이어야 합니다(예: 해석=C)."
        name, column = (part.strip() for part in raw.split("=", 1))
        if not name or not column:
            return [], "--element-column의 평가요소 이름과 열은 비울 수 없습니다."
        if name in seen:
            return [], f"--element-column 평가요소 이름이 중복되었습니다: {name}"
        seen.add(name)
        parsed.append((name, column))
    return parsed, None


def _resolve_explicit_score_pairs(input_path, column, sheet=None):
    """명시한 한 점수 열을 읽고 공통 오류 문구와 함께 반환한다."""
    result = parse_score_xlsx(input_path, column=column, sheet=sheet)
    sheet_error = _sheet_error_message(result)
    if sheet_error is not None:
        return None, sheet_error
    if result is None:
        return None, f"'{column}' 점수 열을 찾을 수 없습니다. 열 문자나 헤더 이름을 확인해 주세요."
    if isinstance(result, dict) and result.get("ambiguous"):
        return None, f"'{column}' 지정으로 점수 열을 하나로 확정하지 못했습니다. 열 문자를 사용해 주세요."
    pairs, no_score, letter, label, merged_sheets = result
    display = f"{letter} — {label}"
    if merged_sheets:
        display += f", {len(merged_sheets)}개 시트 합침"
    return {str(sid): score for sid, score in pairs}, (display, no_score)


def _cmd_score_elements(args, mapping, input_path) -> int:
    """문항·평가요소별 점수 열을 토큰별 `요소점수`로 수집한다."""
    specs, error = _parse_element_column_specs(args.element_column)
    if error:
        print(error)
        return 1

    element_scores: dict[str, dict[str, float]] = {}
    labels: list[dict] = []
    for name, column in specs:
        pairs, meta = _resolve_explicit_score_pairs(input_path, column, sheet=args.sheet)
        if pairs is None:
            print(meta)
            return 1
        display, no_score = meta
        labels.append({"이름": name, "열": display})
        for sid, score in pairs.items():
            element_scores.setdefault(sid, {})[name] = score

    totals = None
    total_label = None
    if args.column:
        totals, meta = _resolve_explicit_score_pairs(input_path, args.column, sheet=args.sheet)
        if totals is None:
            print(meta)
            return 1
        total_label, _ = meta

    out_items = []
    excluded_unmapped = 0
    for sid in sorted(element_scores):
        token = mapping.get("map", {}).get(sid)
        if token is None:
            excluded_unmapped += 1
            continue
        item = {
            "토큰": token,
            "요소점수": {
                name: _to_json_number(value)
                for name, value in element_scores[sid].items()
            },
        }
        if totals is not None and sid in totals:
            item["점수"] = _to_json_number(totals[sid])
        out_items.append(item)

    payload = {"items": out_items, "평가요소": labels}
    if total_label:
        payload["총점열"] = total_label
    _write_json(payload, args.out)
    print(
        f"요소별 점수 수집: {len(out_items)}명(평가요소 {len(labels)}개). "
        f"제외: 매핑 없음 {excluded_unmapped}건."
    )
    return 0


def _cmd_score(args) -> int:
    """채점표의 점수를 토큰화한다. 학번·이름이 있는 채점표 대신 점수.json만 AI가 읽는다.

    점수 열 후보가 여럿이면 고르지 않고 선택지를 보여 준 뒤 멈춘다.
    """
    if sum(1 for v in (args.column, args.grade_column, args.sum_columns) if v) > 1:
        print("--column, --grade-column, --sum-columns 중 하나만 지정해 주세요.")
        return 1
    if args.element_column and (args.grade_column or args.sum_columns):
        print("--element-column은 --grade-column/--sum-columns와 함께 쓸 수 없습니다.")
        return 1

    input_path = Path(args.input)
    if not is_table(input_path):
        print("지원하지 않는 입력 형식입니다. xlsx 파일을 사용해 주세요.")
        return 1
    _warn_if_excel_lock(input_path)
    if _xlsx_is_empty(input_path):
        print("채점표 파일이 비어 있습니다.")
        return 1

    if args.element_column:
        return _cmd_score_elements(args, _read_json(args.mapping), input_path)
    if args.grade_column:
        result = parse_grade_xlsx(input_path, args.grade_column, sheet=args.sheet)
        failed = f"'{args.grade_column}' 열을 찾을 수 없습니다. 열 문자나 헤더 이름을 확인해 주세요."
    elif args.sum_columns:
        result = parse_sum_columns_xlsx(input_path, args.sum_columns, sheet=args.sheet)
        failed = "합산할 열 범위를 확인해 주세요(예: --sum-columns E:J)."
    else:
        result = parse_score_xlsx(input_path, column=args.column, sheet=args.sheet)
        failed = "점수 열 헤더를 '점수'로 지정하거나 --column 으로 알려 주세요."

    sheet_error = _sheet_error_message(result)
    if sheet_error is not None or result is None:
        print(sheet_error or failed)
        return 1
    if isinstance(result, dict):
        candidates = result["candidates"]
        print(f"점수 열 후보가 {len(candidates)}개입니다. --column 으로 지정해 주세요.")
        for c in candidates:
            print(f"  {c['letter']}열  — {c['label']}")
        print("예: --column R")
        return 1

    pairs, missing, merged_sheets = result[0], result[1], result[-1]
    merge_note = f", {len(merged_sheets)}개 시트 합침" if merged_sheets else ""
    if args.sum_columns:
        span = args.sum_columns.strip().upper().replace(" ", "").replace(":", "~")
        return _save_values(args, pairs, missing, "점수", "", lead=f"합산: {span}열{merge_note}. ")
    if args.grade_column:
        return _save_values(args, pairs, missing, "등급", args.grade_column + merge_note)
    return _save_values(args, pairs, missing, "점수", f"{result[2]} — {result[3]}{merge_note}")


def _artifact_names(paths) -> str:
    """파기 목록에 낼 이름. 스캔 원본의 파일 이름에는 학생 이름이 있을 수 있어 장수만 센다."""
    folders = Counter(next(d for d in SENSITIVE_WORK_DIRS if d in p.parts)
                      for p in paths if set(SENSITIVE_WORK_DIRS) & set(p.parts))
    return ", ".join([p.name for p in paths if not set(SENSITIVE_WORK_DIRS) & set(p.parts)]
                     + [f"{folder} {count}개" for folder, count in folders.items()])


def _cmd_detect(args) -> int:
    """채점표 후보 탐지 — 폴더의 엑셀 파일을 수정시각순(최신 먼저)으로 나열한다.

    파일명·수정시각·시트 수만 출력한다. 셀 내용(이름·학번)은 절대 열지도
    출력하지도 않는다. 후보가 몇 개든 선택은 사람이 대화에서 한다 — 이 명령은
    고르지 않는다(파일 오선택은 fail-closed가 작동하지 않는 유일한 계층이라
    자동 선택이 곧 사고다).
    """
    from datetime import datetime

    base = Path(args.dir)
    if not base.is_dir():
        print("폴더를 찾을 수 없습니다. --dir 경로를 확인해 주세요.")
        return 1

    candidates = []
    for p in base.iterdir():
        if not p.is_file():
            continue
        if p.name.startswith("~$"):  # 엑셀 잠금 파일은 채점표가 아니다
            continue
        if p.suffix.lower() in (".xlsx", ".xls"):
            candidates.append(p)
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)

    if not candidates:
        print("이 폴더에 채점표로 보이는 엑셀 파일이 보이지 않습니다. "
              "채점표를 폴더에 넣고 다시 말씀해 주세요.")
        return 1

    def describe(p: Path) -> str:
        mtime = datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
        if p.suffix.lower() == ".xls" or _looks_like_legacy_xls(p):
            note = "구형 .xls — 쓰려면 엑셀에서 .xlsx로 다시 저장해 주세요"
        else:
            try:
                from openpyxl import load_workbook

                wb = load_workbook(p, read_only=True)
                note = f"시트 {len(wb.sheetnames)}개"
                wb.close()
            except Exception:
                note = "시트 수 확인 불가"
        return f"{p.name} (수정: {mtime}, {note})"

    if len(candidates) == 1:
        print(f"채점표 후보가 1개 있습니다: {describe(candidates[0])}")
        return 0

    print(f"채점표 후보가 {len(candidates)}개 있습니다. 어느 파일인지 알려 주세요.")
    for i, p in enumerate(candidates, start=1):
        print(f"  {i}. {describe(p)}")
    return 0


CONFIRM_HTML_NOTICE = (
    "명단을 확인하세요. 수정할 내용은 대화창에 "
    "'3번째 학생 이름 수정'처럼 순번으로 입력하고, 실제 이름은 입력하지 마세요. "
    "확인이 끝나면 이 파일은 삭제해도 됩니다."
)


def _build_confirm_html(roster: dict, mapping: dict | None = None) -> str:
    """읽기 전용 명단 확인 HTML을 만든다(순번·학번·이름, 매핑이 있으면 제출 여부).

    가린 확인("김○○")만으로는 끝내 실명을 눈으로 대조하는 순간이 없다 — 그
    역설을 이 화면 하나가 해소한다. JS 없음, 밝은 배경 단순 표. 실명을 담으므로
    로컬 전용이고 SENSITIVE_GLOBS(확인*.html)로 파기된다.
    """
    import html as html_mod

    token_map = mapping.get("map", {}) if mapping else None
    header_cells = "<th>순번</th><th>학번</th><th>이름</th>"
    if token_map is not None:
        header_cells += "<th>제출 여부</th>"

    students = roster.get("students", [])
    body_rows = []
    for i, s in enumerate(students, start=1):
        sid = str(s.get("학번", ""))
        cells = [
            f"<td>{i}</td>",
            f"<td>{html_mod.escape(sid)}</td>",
            f"<td>{html_mod.escape(str(s.get('이름', '')))}</td>",
        ]
        if token_map is not None:
            cells.append(f"<td>{'제출' if sid in token_map else '미제출'}</td>")
        body_rows.append("      <tr>" + "".join(cells) + "</tr>")

    # 명단 확인의 첫 판정은 '수가 맞나'다 — 합계를 세는 일은 화면이 맡는다.
    n = len(students)
    if token_map is not None:
        submitted = sum(
            1 for s in students if str(s.get("학번", "")) in token_map
        )
        total_line = f"모두 {n}명 — 제출 {submitted}명, 미제출 {n - submitted}명입니다."
    else:
        total_line = f"모두 {n}명 — 반 명렬의 인원과 일치하는지 확인하세요."

    rows_html = "\n".join(body_rows)
    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<title>명단 확인</title>
<style>
  :root {{ color-scheme: light dark; }}
  body {{ background: #ffffff; color: #1a1a1a; font-family: "Malgun Gothic", sans-serif;
         margin: 2rem auto; max-width: 40rem; padding: 0 1rem; }}
  p.안내 {{ background: #eef1f4; border: 1px solid #c8cfd6; padding: 0.8rem 1rem; }}
  p.합계 {{ font-weight: 700; margin-top: 1rem; }}
  table {{ border-collapse: collapse; width: 100%; margin-top: 1rem; }}
  th, td {{ border: 0; border-bottom: 1px solid #e2e5e9; padding: 0.5rem 0.6rem; text-align: left; }}
  th {{ font-weight: 700; border-bottom-color: #848d96; background: transparent; }}
  @media (prefers-color-scheme: dark) {{
    body {{ background: #171c22; color: #e8ecf0; }}
    p.안내 {{ background: #10151a; border-color: #333c45; }}
    th, td {{ border-bottom-color: #333c45; }}
    th {{ border-bottom-color: #6e7883; }}
  }}
</style>
</head>
<body>
  <h1>명단 확인</h1>
  <p class="안내">{CONFIRM_HTML_NOTICE}</p>
  <p class="합계">{total_line}</p>
  <table>
    <thead><tr>{header_cells}</tr></thead>
    <tbody>
{rows_html}
    </tbody>
  </table>
</body>
</html>
"""


def _cmd_confirm_html(args) -> int:
    import fnmatch

    out = Path(args.out)
    if not fnmatch.fnmatch(out.name, "확인*.html"):
        # 실명 파일이 파기 그물 밖에 남는 것 자체가 사고다 — 이름을 강제한다.
        print("확인 화면 파일명은 '확인'으로 시작하는 .html이어야 합니다(예: 확인.html). "
              "그래야 destroy가 이 실명 파일을 함께 지웁니다.")
        return 1

    roster = _read_json(args.roster)
    students = roster.get("students", [])
    if not students:
        print("명렬에 학생이 없습니다. roster부터 다시 실행해 주세요.")
        return 1

    mapping = _read_json(args.mapping) if args.mapping else None
    # 실명 화면이므로 생성 순간부터 소유자 전용 권한으로 쓴다(_open_private).
    with _open_private(out) as f:
        f.write(_build_confirm_html(roster, mapping))
    print(f"확인 화면을 만들었습니다: {len(students)}명. 브라우저로 열어 훑어보기만 하면 됩니다. 저장: {args.out}")
    print("주의: 이 파일은 실명을 담은 보기용 화면입니다 — 확인이 끝나면 destroy로 파기하세요.")
    return 0


def _cmd_destroy(args) -> int:
    """중간 산출물을 파기한다. 되돌릴 수 없으므로 --yes가 없으면 목록만 보여 준다."""
    found = detect_stale_artifacts(args.dir)
    if not found:
        print("파기할 중간 산출물이 없습니다.")
        return 0
    if not args.yes:
        print(f"파기 대상 {len(found)}건: {_artifact_names(found)}")
        print("실제로 지우려면 --yes 를 붙여 다시 실행해 주세요(되돌릴 수 없습니다).")
        return 0

    destroyed = destroy_artifacts(args.dir)
    remaining = detect_stale_artifacts(args.dir)
    print(f"파기 완료: {len(destroyed)}건 — {_artifact_names(destroyed)}")
    if remaining:
        print(f"경고: {len(remaining)}건이 남아 있습니다 — {_artifact_names(remaining)}")
        return 1
    return 0


def _has_identifier(text: str, roster: dict) -> bool:
    """확정본에 남으면 안 되는 이름·학번·토큰·이메일이 있는지 본다."""
    from verify_seteuk import name_issues

    names = [str(s.get("이름") or "") for s in roster.get("students", [])]
    return bool(scan_token_residue(text) or scan_id_in_narrative(text, roster)
                or EMAIL_PATTERN.search(text) or PHONE_PATTERN.search(text) or RESIDENT_PATTERN.search(text)
                or any(level == "FAIL" for level, _code, _message in name_issues(text, names)))


def _cmd_export_final(args) -> int:
    """교사 검수본을 초안과 같은 양식의 확정본 엑셀로 저장한다.

    검수본은 실명 산출물이라 에이전트가 열 수 없다 — 이 명령이 로컬에서 읽고
    화면에는 인원과 건수만 낸다.
    """
    from verify_seteuk import check_text, write_xlsx_file, xlsx_path

    try:
        reviewed = _read_json(args.input)
        roster = _read_json(args.roster)
        profile = _read_json(args.profile)
    except (OSError, ValueError):
        print("검수본, 명렬, 활동프로파일 중 하나를 읽지 못했습니다. 경로를 확인해 주세요.")
        return 1
    classes = reviewed.get("classes") if isinstance(reviewed, dict) else None
    students = [s for cls in classes or [] for s in cls.get("students", [])]
    if not students:
        print("검수본에 학생이 없습니다. 검수 화면에서 저장한 검수본인지 확인해 주세요.")
        return 1
    drafted = None
    draft_path = Path(args.roster).with_name("실명초안.json")
    if draft_path.is_file():
        try:
            drafted = {str(s.get("학번")) for cls in _read_json(draft_path).get("classes", [])
                       for s in cls.get("students", [])}
        except (OSError, ValueError, AttributeError):
            print("초안 파일을 읽지 못해 빠진 학생을 확인할 수 없습니다. 초안을 다시 저장한 뒤 실행하세요.")
            return 1
    names = {str(s.get("학번")): s.get("이름") for s in roster.get("students", [])}
    ids = [str(s.get("학번")) for s in students]
    wrong = sum(1 for s in students if names.get(str(s.get("학번"))) != s.get("이름"))
    if wrong or len(set(ids)) != len(ids):
        print(f"저장 차단: 명렬과 다른 학생 {wrong}명, 학번 중복 {len(ids) - len(set(ids))}건. "
              "이 활동의 검수본과 명렬이 맞는지 확인해 주세요.")
        return 1
    lost = len((drafted or set()) - set(ids))
    if lost:
        print(f"저장 차단: 초안에 있던 학생 {lost}명이 검수본에 없습니다. "
              "검수 화면에서 전체 학생을 다시 저장한 뒤 실행하세요.")
        return 1
    pending = sum(1 for s in students if s.get("재작성요청"))
    if pending:
        print(f"저장 차단: 처리하지 않은 재작성 요청이 {pending}건 있습니다. "
              "검수를 마치거나 요청을 취소한 뒤 다시 실행하세요.")
        return 1
    leaked = sum(1 for s in students if _has_identifier(str(s.get("세특") or ""), roster))
    if leaked:
        print(f"저장 차단: 세특에 이름·학번·토큰이 남은 학생이 {leaked}명 있습니다. "
              "검수 화면에서 지운 뒤 다시 저장하세요.")
        return 1
    if any("검수완료" not in s for s in students):
        unfinished = "검수를 마쳤는지 알 수 없는 검수본입니다."
    else:
        unread = sum(1 for s in students if not s["검수완료"])
        waiting = sum(int(s.get("미확인") or 0) for s in students)
        unfinished = (f"검수를 마치지 않은 학생 {unread}명, 교사가 정하지 않은 문장 {waiting}건이 있습니다."
                      if unread or waiting else "")
    emptied = sum(1 for s in students if not str(s.get("세특") or "").strip() and not s.get("예외"))
    if emptied:
        unfinished = f"{unfinished} 세특이 빈 학생 {emptied}명이 있습니다.".strip()
    if unfinished and not args.teacher_confirmed:
        print(f"저장 차단: {unfinished} 검수 화면에서 마친 뒤 다시 실행하세요. "
              "교사가 이대로 확정한다고 말했으면 --teacher-confirmed를 붙입니다.")
        return 1
    out = xlsx_path(args.out, profile, "확정본")
    if os.path.exists(out):
        print("같은 이름의 확정본이 이미 있습니다. 직접 고친 내용이 있을 수 있어 덮어쓰지 않았습니다. "
              "기존 파일의 이름을 바꾸거나 --out에 다른 .xlsx 경로를 지정하세요.")
        return 1
    write_xlsx_file(reviewed, {}, out)
    blank = sum(1 for s in students if not str(s.get("세특") or "").strip())
    print(f"확정본 저장: {len(classes)}개 반 {len(students)}명(명단 {len(names)}명), 세특이 빈 학생 {blank}명")
    if len(names) > len(students):
        print(f"명단에 있지만 세특이 없는 학생 {len(names) - len(students)}명. 미제출 인원과 맞는지 교사에게 확인받으세요.")
    if drafted is None:
        print("초안 파일이 없어 빠진 학생이 있는지는 명단 인원으로만 확인했습니다.")
    if unfinished:
        print(f"교사 확인으로 저장함: {unfinished}")
    codes = [code for s in students for level, code, _ in
             check_text(str(s.get("세특") or ""), profile, exempt=True)[1] if level == "FAIL"]
    if codes:
        print(f"확인할 점: 분량 상한 초과 {codes.count('BYTE_OVER')}명, "
              f"금지 어휘·문자 {len(codes) - codes.count('BYTE_OVER')}건")
    print(f"저장 위치: {out}")
    return 0


def _evidence_failures(draft: dict, work: Path) -> tuple[dict[str, int], bool]:
    """초안의 근거 표시를 매핑과 같은 폴더의 토큰본·관찰메모와 대조한다.

    반환은 (코드별 FAIL 건수, 토큰본이 있어 원문까지 대조했는지)다. 검증 명령을
    건너뛰거나 --sources를 빠뜨려도 근거 없는 문장이 실명 초안이 되지 않게 한다.
    모든 학생이 원문 대조나 의미 검수를 거쳤고 그 뒤에 바뀌지 않았는지도 본다.
    """
    from verify_seteuk import (_texts_by_token, load_scores, review_basis, review_risks, validate_crosscheck,
                               validate_pair_coverage, validate_pair_spans, validate_review_basis, validate_review_freshness,
                               validate_semantic_review)

    answers, memos = work / "토큰본.json", work / "관찰메모.json"
    sources = _texts_by_token(answers, ("제목", "본문")) if answers.is_file() else None
    memo_texts = _texts_by_token(memos, ("메모",)) if memos.is_file() else None
    scores = load_scores(work / "점수.json") if (work / "점수.json").is_file() else None
    profile_path = work / "활동프로파일.json"
    profile = _read_json(profile_path) if profile_path.is_file() else {}
    counts: dict[str, int] = {}
    for cls in draft.get("classes", []):
        for student in cls.get("students", []):
            token = str(student.get("토큰", ""))
            has_material = bool((sources or {}).get(token) or (memo_texts or {}).get(token))
            issues = validate_pair_coverage(student, has_material=has_material) + validate_pair_spans(
                student,
                answer=None if sources is None else sources.get(token, ""),
                memo=None if memo_texts is None else memo_texts.get(token, ""))
            risks = review_risks(
                student, profile, answer=None if sources is None else sources.get(token, ""),
                memo=(memo_texts or {}).get(token), score=(scores or {}).get(token),
                evaluation_known=scores is not None or memo_texts is not None)
            needed = bool(risks) or student.get("의미검수대상") is True
            issues += validate_semantic_review(student, require_complete=needed, risks=risks)
            issues += validate_review_freshness(student, required=needed)
            basis = review_basis(profile, (scores or {}).get(token), (memo_texts or {}).get(token),
                                 answer=None if sources is None else sources.get(token, ""))
            known = {"평가구조": profile_path.is_file(), "점수": scores is not None,
                     "메모": memo_texts is not None, "답안": True}
            issues += validate_review_basis(student, {name: mark for name, mark in basis.items() if known[name]})
            issues += validate_crosscheck(student, risks, has_material, issues)
            for level, code, _message in issues:
                if level == "FAIL":
                    counts[code] = counts.get(code, 0) + 1
    return counts, sources is not None


def _group_by_roster(classes: list[dict], roster: dict) -> tuple[list[dict], int]:
    """명렬의 반과 순서로 다시 묶는다. 반환은 (반 목록, 반이 바로잡힌 인원)이다."""
    listed = {str(x.get("학번", "")): (i, str(x.get("반") or "").strip())
              for i, x in enumerate(roster.get("students", []))}
    drafted = [(c.get("name", ""), x) for c in classes for x in c["students"]]
    if any(not listed.get(x["학번"], (0, ""))[1] for _name, x in drafted):
        return classes, 0  # 반 정보가 없는 명렬 — 초안의 반을 그대로 쓴다
    drafted.sort(key=lambda pair: listed[pair[1]["학번"]][0])
    groups: dict[str, list] = {}
    moved = 0
    for name, student in drafted:
        group = listed[student["학번"]][1]
        moved += group != name
        groups.setdefault(group, []).append(student)
    return [{"name": name, "students": members} for name, members in groups.items()], moved


def _cmd_finalize(args) -> int:
    draft = _read_json(args.input)
    roster = _read_json(args.roster)
    mapping = _read_json(args.mapping)

    if not any(cls.get("students") for cls in draft.get("classes", [])):
        print("재결합 실패: 초안에 학생이 없습니다. manage_run.py merge로 만든 토큰 초안인지 확인하세요.")
        return 1
    failures, compared = _evidence_failures(draft, Path(args.mapping).parent)
    if failures:
        listed = ", ".join(f"{code} {count}건" for code, count in sorted(failures.items()))
        print(f"재결합 중단: 근거 표시에 문제가 있습니다({listed}). "
              "verify_seteuk.py --require-semantic-review로 토큰 초안을 검증해 고친 뒤 다시 실행하세요.")
        return 1
    if not compared:
        print("근거 구절의 원문 대조는 하지 못했습니다(매핑과 같은 폴더에 토큰본.json 없음).")

    token_to_sid = {t: s for s, t in mapping.get("map", {}).items()}
    sid_to_name = {str(s.get("학번", "")): s.get("이름", "") for s in roster.get("students", [])}

    new_classes = []
    restored = 0
    for cls in draft.get("classes", []):
        new_students = []
        for student in cls.get("students", []):
            token = student.get("토큰")
            sid = token_to_sid.get(token)
            if sid is None:
                print("재결합 실패: 매핑에 없는 토큰이 있어 1:1 복원을 완료할 수 없습니다.")
                return 1
            new_student = {"학번": sid, "이름": sid_to_name.get(sid, "")}
            for key, value in student.items():
                if key == "토큰":
                    continue
                new_student[key] = reidentify(value, mapping)
            new_students.append(new_student)
            restored += 1
        new_classes.append({"name": cls.get("name", ""), "students": new_students})

    new_classes, moved = _group_by_roster(new_classes, roster)
    _write_json({"classes": new_classes}, args.out)
    print(f"재결합: {restored}명 복원 완료.")
    if moved:
        print(f"반 이름은 명렬을 따랐습니다(초안과 달랐던 학생 {moved}명).")
    return 0


# ---------------------------------------------------------------------------
# review-bundle — 회고(SKILL.md §9-2)가 요구하는 "초안과 검수용을 학번 키로
# 매칭해 diff를 만든다"는 지금까지 CLI가 없어 에이전트가 실명 두 파일을 직접
# 열어야 했다. 검수 자체를 브라우저로 옮기고 에이전트에게는 토큰 기준 diff만
# 주기 위한 첫 조각이 이 번들이다 — 산출 파일은 실명을 담지만(로컬 전용),
# 이 CLI의 stdout에는 이름·학번이 절대 등장하지 않는다.
# ---------------------------------------------------------------------------

_BIGO_REVIEW_KEYWORDS = ("검토 필요", "추정", "교정", "확인")
_VAGUE_SEMANTIC_REVIEW_CODES = {"TEACHER_REVIEW"}


def _normalize_review_contract(student: dict) -> tuple[list, list, list[dict]]:
    """신규 객체는 보존하되 구형 짝없음 문자열의 출력 형태도 유지한다."""
    raw_pairs = student.get("짝", [])
    pairs = [dict(item) if isinstance(item, dict) else item
             for item in raw_pairs] if isinstance(raw_pairs, list) else []

    raw_unpaired = student.get("짝없음", [])
    unpaired: list = []
    if isinstance(raw_unpaired, list):
        for item in raw_unpaired:
            if isinstance(item, str):
                unpaired.append(item)
            elif isinstance(item, dict):
                normalized = dict(item)
                normalized.setdefault(
                    "설명",
                    str(item.get("reason", item.get("내용", item.get("세특", "")))),
                )
                unpaired.append(normalized)

    raw_semantic = student.get("의미검수", [])
    semantic = [dict(item) for item in raw_semantic
                if isinstance(item, dict)] if isinstance(raw_semantic, list) else []
    return pairs, unpaired, semantic


def _legacy_priority_reasons(structured: list[dict]) -> list[str]:
    """구조화 사유에서 기존 문자열 배열을 결정론적으로 파생한다."""
    reasons = []
    for reason in structured:
        text = reason["설명"]
        if reason.get("pair_id"):
            text = f"[{reason['pair_id']}] {text}"
        reasons.append(text)
    return reasons


SIMILAR_RATIO = 0.82  # manage_run.py quality의 기본 기준과 같다


def _count_similar(texts: list[str]) -> list[int]:
    """글마다 문장 구성과 표현이 매우 비슷한 다른 글이 몇 편인지 센다."""
    from difflib import SequenceMatcher
    counts = [0] * len(texts)
    for i, left in enumerate(texts):
        match = SequenceMatcher(None, "", left, autojunk=False)
        for j in range(i + 1, len(texts)):
            if not left or not texts[j]:
                continue
            match.set_seq1(texts[j])
            if (match.real_quick_ratio() >= SIMILAR_RATIO and match.quick_ratio() >= SIMILAR_RATIO
                    and match.ratio() >= SIMILAR_RATIO):
                counts[i] += 1
                counts[j] += 1
    return counts


def build_review_bundle(drafts: dict, mapping: dict, sources: dict | None = None,
                         profile: dict | None = None, rules: dict | None = None,
                         scan_pages: dict[str, list[str]] | None = None,
                         memos: dict[str, str] | None = None,
                         scores: dict[str, dict] | None = None) -> dict:
    """실명 초안에 토큰을 붙여 브라우저 검수용 번들을 만든다.

    드라프트의 각 학생에 매핑표의 토큰을 붙인다(브라우저가 나중에 토큰 기준
    diff를 만들 수 있게). 매핑에 토큰이 없는 학번(미제출자 등)도 제외하지
    않고 토큰을 None으로 두며, 조용히 검수 대상에서 빠지지 않도록 우선검토
    사유를 붙인다.

    sources가 주어지면(토큰본.json) 토큰으로 원문을 찾아 함께 싣는다. 원문
    속 토큰은 reidentify로 학번으로 되돌린다 — 이 산출 파일 자체가 로컬 전용
    이므로 학번이 보여도 안전하고, 검수자가 문맥을 읽기에도 그 편이 낫다.

    profile은 활동명·목표바이트·상한바이트를 담는다(없으면 700/760 기본값).
    rules는 wiki/규칙.json에서 읽은 금지어휘·금지문자패턴이다(없으면
    verify_seteuk.load_rules()로 직접 읽는다) — 브라우저가 같은 규칙으로
    금지어·금지문자를 표시할 수 있게 그대로 싣는다.

    우선검토(판단이 필요해 검수 순서를 앞당길 사유)에는 최소한 다음을 담는다:
    예외 답안 확인, 비고에 '검토 필요'/'추정'/'교정'/'확인' 포함, 바이트가 상한을
    넘거나 목표의 60% 이하, 매핑에 토큰이 없음. 해당 없으면 빈 목록.
    """
    profile = profile or {}
    target = int(profile.get("목표바이트", 700))
    from verify_seteuk import byte_limit, restricted_terms, unpaired_sentences
    limit = byte_limit(profile)
    activity = profile.get("활동명") or mapping.get("활동") or ""

    if rules is None:
        from verify_seteuk import load_rules
        rules = load_rules()

    금지어 = list(rules.get("금지어휘", []))
    if rules.get("이는_경계검사", True) and "이는" not in 금지어:
        금지어 = 금지어 + ["이는"]
    # 정규식 패턴을 문자 목록처럼 실으면 소비자가 부분일치로 검사하다 아무것도
    # 잡지 못한다(패턴 문자열 자체가 본문에 나올 일이 없다). 패턴은 패턴으로 싣고,
    # 소비자가 정규식으로 쓰게 한다.
    금지문자패턴 = rules.get("금지문자패턴", "")

    token_map = mapping.get("map", {})
    source_by_token = {}
    reading_by_token = {}
    if sources is not None:
        for item in sources.get("items", []):
            tok = item.get("토큰")
            if tok:
                source_by_token[tok] = item.get("본문", "")
                reading_by_token[tok] = item

    students_out = []
    for cls in drafts.get("classes", []):
        반 = cls.get("name", "")
        for s in cls.get("students", []):
            sid = str(s.get("학번", ""))
            token = token_map.get(sid)
            entry = {
                "토큰": token,
                "학번": sid,
                "이름": s.get("이름", ""),
                "반": 반,
                "평가수준": s.get("평가수준", s.get("톤등급", "")),
                "톤등급": s.get("평가수준", s.get("톤등급", "")),  # 구형 UI 호환
                "핵심소재": s.get("핵심소재", ""),
                "세특": s.get("세특", ""),
                "비고": s.get("비고", ""),
                "예외": bool(s.get("예외", False)),
            }

            structured_reasons: list[dict] = []

            def add_reason(code: str, description: str, pair_id=None) -> None:
                reason = {"code": code, "설명": description}
                if pair_id:
                    reason["pair_id"] = pair_id
                if reason not in structured_reasons:
                    structured_reasons.append(reason)

            if entry["예외"]:
                add_reason("EXEMPT", "예외 답안 확인")
            비고 = entry["비고"] or ""
            for kw in _BIGO_REVIEW_KEYWORDS:
                if kw in 비고:
                    code = "TONE_ADJUSTED" if "톤" in 비고 else "REWRITE_LIMIT"
                    add_reason(code, f"비고에 '{kw}' 포함")

            세특 = entry["세특"] or ""
            nbytes = len(세특.encode("utf-8"))
            if nbytes > limit:
                add_reason("BYTE_OVER", "분량 상한 초과")
            elif nbytes <= target * 0.6:
                add_reason("BYTE_UNDER", "분량 목표 대비 크게 미달")

            opening = str(profile.get("문두") or "")
            terms = restricted_terms(세특.removeprefix(opening), rules, profile)
            if terms:
                add_reason("RESTRICTED", f"기재할 수 있는지 확인: {', '.join(terms)}")

            if token is None:
                add_reason("NO_EVIDENCE", "매핑에 토큰 없음")

            if sources is not None:
                본문 = source_by_token.get(token, "") if token else ""
                if 본문:
                    entry["원문"] = reidentify(본문, mapping)
                reading = reading_by_token.get(token, {})
                notes = [str(n) for n in reading.get("판독주의") or []]
                if notes:
                    entry["판독주의"] = notes
                if notes or reading.get("신뢰도") == "낮음":
                    add_reason("LOW_CONFIDENCE", "전사 확인: " + (", ".join(notes) or "신뢰도 낮음"))
            memo = (memos or {}).get(token) if token else None
            if memo:
                entry["관찰메모"] = reidentify(memo, mapping)
            score = (scores or {}).get(token) if token else None
            lines = score_lines(score, profile)
            if lines:
                entry["채점"] = lines
            if token and scores is not None and not lines and not memo and 세특.strip():
                add_reason("NO_EVALUATION", "점수와 관찰 메모 없음")
            if token and (scan_pages or {}).get(token):
                entry["원본쪽"] = list(scan_pages[token])

            # 근거 짝 — 생성 루프가 초안에 실어 둔 짝 데이터를 화면까지 흘려보낸다.
            # 이걸 싣지 않으면 검수 화면의 짝 표시(이 도구의 핵심 장치)가 실전에서
            # 항상 0명이 된다(엣지 실측 — 리허설의 짝은 수동 주입이었다).
            pairs, unpaired, semantic = _normalize_review_contract(s)
            for item in pairs + unpaired:
                # 승인은 교사만 한다. 초안에 적혀 온 승인 표시는 믿지 않는다.
                if isinstance(item, dict) and item.get("상태") == "교사승인":
                    item["상태"] = "승인대기"
            if not entry["예외"] or entry.get("원문") or memo:
                # 근거 표시가 없는 문장은 조용히 지나가지 않게 교사가 정할 항목으로 올린다.
                unpaired += [{"id": f"AUTO-{i}", "세특": sentence, "상태": "승인대기",
                              "설명": "근거 표시가 없는 문장"}
                             for i, sentence in enumerate(unpaired_sentences(s), start=1)]
            if "짝" in s:
                entry["짝"] = pairs
            if unpaired or "짝없음" in s:
                entry["짝없음"] = unpaired
                for item in unpaired:
                    if isinstance(item, str):
                        add_reason("NO_EVIDENCE", item)
                    else:
                        add_reason(str(item.get("code") or "NO_EVIDENCE"),
                                   str(item.get("설명") or "근거와 짝지어지지 않은 내용"),
                                   item.get("pair_id") or item.get("id"))
            if "의미검수" in s:
                entry["의미검수"] = semantic
                for result in semantic:
                    if result.get("verdict") == "REVIEW":
                        code = str(result.get("code") or "REWRITE_LIMIT")
                        # 구형 포괄 판정은 감사 이력에는 남기되 우선 검수
                        # 딱지로 승격하지 않는다. 예외은 학생 단위 EXEMPT 하나로 표시한다.
                        if code in _VAGUE_SEMANTIC_REVIEW_CODES:
                            continue
                        add_reason(code, str(result.get("reason") or "의미 검수 필요"),
                                   result.get("pair_id"))

            entry["우선검수사유"] = structured_reasons
            students_out.append(entry)

    opening = str(profile.get("문두") or "")  # 모두 같은 문두는 빼고 견준다
    similar = _count_similar([str(e["세특"] or "").removeprefix(opening).strip() for e in students_out])
    for entry, count in zip(students_out, similar):
        if count:
            entry["우선검수사유"].append({
                "code": "SIMILAR", "설명": f"문장 구성과 표현이 매우 비슷한 글이 {count}편 더 있습니다."})
        entry["우선검토"] = _legacy_priority_reasons(entry["우선검수사유"])

    return {
        "활동명": activity,
        "목표바이트": target,
        "상한바이트": limit,
        "금지어": 금지어,
        "금지문자패턴": 금지문자패턴,
        "students": students_out,
    }


def score_lines(score: dict | None, profile: dict | None) -> list[str]:
    """검수 화면에 보일 채점 결과. '총점 8점 · 중', '자료 해석 8점'처럼 한 줄에 하나씩 적는다."""
    from verify_seteuk import _band_name
    if not score:
        return []

    def shown(value) -> str:
        return f"{value}점" if isinstance(value, (int, float)) and not isinstance(value, bool) else str(value)

    level = score.get("등급") or _band_name(score, profile)
    total = score.get("점수")
    lines = [" · ".join(part for part in (f"총점 {shown(total)}" if total not in (None, "") else "",
                                          str(level or "")) if part)]
    lines += [f"{name} {shown(value)}" for name, value in (score.get("요소점수") or {}).items()]
    return [line for line in lines if line]


def _scan_pages_beside(sources_path) -> dict[str, list[str]]:
    """토큰본 옆의 마스킹 요약에서 학생별 마스킹 사본 위치를 쪽 순서로 읽는다(없으면 빈 값)."""
    if not sources_path:
        return {}
    work = Path(sources_path).parent
    try:
        listed = _read_json(work / "마스킹요약(AI용).json").get("마스킹파일목록", [])
        pages: dict[str, list[str]] = {}
        for page in sorted(listed, key=lambda x: int(x["쪽"])):
            if (work / page["파일"]).is_file():
                pages.setdefault(page["토큰"], []).append(page["파일"])
        return pages
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def _cmd_review_bundle(args) -> int:
    try:
        drafts = _read_json(args.drafts)
    except (OSError, ValueError):
        print("검수번들 생성 실패: 초안 파일을 읽지 못했습니다.")
        return 1

    total = sum(len(cls.get("students", [])) for cls in drafts.get("classes", []))
    if total == 0:
        print("검수번들 생성 실패: 초안에 학생이 없습니다.")
        return 1

    mapping = _read_json(args.mapping)
    sources = _read_json(args.sources) if args.sources else None
    profile = _read_json(args.profile) if args.profile else None

    from verify_seteuk import _texts_by_token, load_scores

    memo_path = Path(args.sources or args.drafts).with_name("관찰메모.json")
    memos = _texts_by_token(memo_path, ("메모",)) if memo_path.is_file() else None
    score_path = memo_path.with_name("점수.json")
    scores = load_scores(score_path) if score_path.is_file() else None
    bundle = build_review_bundle(drafts, mapping, sources=sources, profile=profile,
                                 scan_pages=_scan_pages_beside(args.sources), memos=memos, scores=scores)
    _write_json(bundle, args.out)

    n = len(bundle["students"])
    priority = sum(1 for s in bundle["students"] if s.get("우선검토"))
    with_source = sum(1 for s in bundle["students"] if s.get("원문"))
    with_memo = sum(1 for s in bundle["students"] if s.get("관찰메모"))
    print(f"검수번들: {n}명(우선 검토 {priority}명, 원문 포함 {with_source}명, 관찰 메모 포함 {with_memo}명). "
          f"저장: {args.out}")
    print("주의: 이 파일은 실명을 담은 민감 산출물입니다 — 로컬 전용, 검수 후 destroy로 파기하세요.")
    return 0


def _walk_review_diff(value, path="$"):
    """AI용 diff의 모든 키와 문자열을 (경로, 값, 키 여부)로 순회한다."""
    if isinstance(value, dict):
        for key, item in value.items():
            yield f"{path}.{key}", str(key), True
            yield from _walk_review_diff(item, f"{path}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _walk_review_diff(item, f"{path}[{index}]")
    elif isinstance(value, str):
        yield path, value, False


def check_review_diff_privacy(diff: dict, roster: dict) -> dict:
    """교사 수정문·메모까지 포함해 AI용 diff의 재가명화 안전성을 검사한다.

    본문 스코프의 이름 WARN도 외부 전송 단계에서는 차단한다. 탐지된 실제 값은
    반환하지 않고 코드별 건수만 돌려 stdout에서 개인정보가 재노출되지 않게 한다.
    """
    forbidden_keys = {"이름", "학번", "성명", "학생명"}
    counts: dict[str, int] = {}
    for _path, text, is_key in _walk_review_diff(diff):
        if is_key and text in forbidden_keys:
            counts["PII_FIELD"] = counts.get("PII_FIELD", 0) + 1
        if not is_key:
            for _level, code, _detail in scan_leak(text, roster, scope="본문"):
                counts[code] = counts.get(code, 0) + 1
    return {"ok": not counts, "counts": counts}


def _cmd_check_review_diff(args) -> int:
    diff = _read_json(args.input)
    roster = _read_json(args.roster)
    if not isinstance(diff, dict):
        print("검수 diff 검사 중단: JSON 최상위는 객체여야 합니다.")
        return 1
    result = check_review_diff_privacy(diff, roster)
    if not result["ok"]:
        summary = ", ".join(
            f"{code} {count}건" for code, count in sorted(result["counts"].items())
        )
        print(f"검수 diff 전송 차단: 개인정보 의심 {sum(result['counts'].values())}건({summary}).")
        print("검수 화면에서 수정문·메모의 실명·학번·이메일을 제거한 뒤 다시 저장하세요.")
        return 1
    import hashlib
    from datetime import datetime, timezone

    diff_path = Path(args.input).resolve()
    sha = hashlib.sha256(diff_path.read_bytes()).hexdigest()
    work_dir = diff_path.parent / "작업파일"
    stamp_dir = work_dir if work_dir.is_dir() else diff_path.parent
    stamp_path = stamp_dir / ".review_diff_verified.json"
    stamp_path.write_text(
        json.dumps(
            {
                "file": diff_path.name,
                "sha256": sha,
                "verified_at": datetime.now(timezone.utc).isoformat(),
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print("검수 diff 개인정보 검사: 구조 필드·수정문·메모 노출 0건. AI용 diff만 회수할 수 있습니다.")
    print(DETECTION_LIMIT_WARNING)
    return 0


def run_cli(main) -> int:
    """예상하지 못한 오류에서 파일 경로와 내용을 빼고 알린다.

    파이썬의 오류 추적에는 '10101_이름.hwp' 같은 원본 파일 이름이 그대로 찍히고,
    화면 출력은 에이전트가 읽는다.
    """
    import sys
    import traceback
    try:
        return main()
    except Exception as exc:  # noqa: BLE001
        here = Path(__file__).resolve().parent
        frames = [f for f in traceback.extract_tb(exc.__traceback__) if Path(f.filename).resolve().parent == here]
        where = f"{Path(frames[-1].filename).name} {frames[-1].lineno}행" if frames else "알 수 없음"
        hints = {"PermissionError": "다른 프로그램에서 열려 있는 파일을 닫고 다시 실행하세요.",
                 "BadZipFile": "손상되었거나 암호가 걸린 엑셀·한글 파일이 있습니다. 원본을 열어 다시 저장하세요.",
                 "FileNotFoundError": "지정한 파일이 없습니다. 경로를 확인하세요."}
        print(f"처리 중단: {type(exc).__name__} (위치: {where}). {hints.get(type(exc).__name__, '')}".rstrip())
        print("파일 이름에 학생 정보가 있을 수 있어 자세한 내용은 표시하지 않습니다.", file=sys.stderr)
        return 1


def main(argv=None) -> int:
    import argparse
    import sys

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(
        description="가명처리 CLI — 명렬(실명·학번)을 로컬에서만 다루고, "
                    "에이전트는 stdout 요약(인원수·건수)만 읽는다."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_roster = sub.add_parser("roster", help="명렬 감지")
    p_roster.add_argument("input", help="명단 원본 파일(xlsx, csv 또는 텍스트)")
    p_roster.add_argument("--out", required=True, help="명렬.json 저장 경로")
    p_roster.add_argument(
        "--profile",
        help="활동프로파일.json 경로. 성공 시 명단 파일명과 구조 지문(시트명 목록·"
             "헤더행 해시·인원수)을 기록하고, 기록이 이미 있으면 대조해 불일치 시 "
             "exit 1로 멈춘다(백업본 오선택·명단 변경 감지). 다른 키는 보존한다",
    )
    p_roster.set_defaults(func=_cmd_roster)

    p_detect = sub.add_parser("detect", help="채점표 후보 탐지(파일명·수정시각·시트 수만 출력)")
    p_detect.add_argument("--dir", default=".", help="검사할 폴더(기본: 현재 폴더)")
    p_detect.set_defaults(func=_cmd_detect)

    p_issue = sub.add_parser("issue", help="제출자 토큰 발급")
    p_issue.add_argument("--roster", required=True, help="명렬.json 경로")
    group = p_issue.add_mutually_exclusive_group(required=True)
    group.add_argument("--submitted", help="쉼표로 구분한 제출자 학번 목록")
    group.add_argument("--submitted-from", help="제출자 학번이 한 줄에 하나씩 있는 텍스트 파일")
    group.add_argument(
        "--submitted-from-answers",
        help="답안 원본 xlsx에서 본문이 채워진 제출자 학번을 직접 추출한다(중간 텍스트 파일 불필요)",
    )
    group.add_argument("--submitted-all", action="store_true",
                        help="명단 전원을 제출자로 처리한다(교사가 전원 제출·평가완료를 확인한 경우 전용)")
    p_issue.add_argument("--sheet", help="--submitted-from-answers 사용 시 처리할 시트명(선택)")
    p_issue.add_argument("--out", required=True, help="매핑.json 저장 경로(기존 파일이 있으면 재사용·추가 발급)")
    p_issue.set_defaults(func=_cmd_issue)

    p_mask = sub.add_parser("mask", help="본문·학번 가명화")
    p_mask.add_argument("input", help='입력 JSON({"items":[{"학번","본문"}]})')
    p_mask.add_argument("--roster", required=True, help="명렬.json 경로")
    p_mask.add_argument("--mapping", required=True, help="매핑.json 경로")
    p_mask.add_argument("--out", required=True, help="토큰본.json 저장 경로")
    p_mask.set_defaults(func=_cmd_mask)

    p_memo = sub.add_parser("memo", help="교사 관찰 메모 토큰화(파일 입력 전용)")
    p_memo.add_argument("input", help="관찰 메모 원본 파일(xlsx 또는 txt/md)")
    p_memo.add_argument("--roster", required=True, help="명렬.json 경로")
    p_memo.add_argument("--mapping", required=True, help="매핑.json 경로")
    p_memo.add_argument("--out", required=True, help="관찰메모.json 저장 경로")
    p_memo.add_argument(
        "--column",
        help="메모 열(엑셀 열 문자 T 등 또는 헤더 이름, 기본: 관찰 메모/메모 등 자동 탐지)",
    )
    p_memo.add_argument(
        "--sheet",
        help="처리할 시트명을 지정한다(xlsx 입력 전용). 지정하지 않으면 메모 데이터가 있는 "
             "시트가 1개일 때 자동 진행하고, 2개 이상이면 학번이 겹치지 않고 헤더가 같을 때 "
             "자동으로 합쳐 진행한다. 학번이 겹치거나 헤더가 다르면 exit 1로 멈춘 뒤 안내한다",
    )
    p_memo.set_defaults(func=_cmd_memo)

    p_answers = sub.add_parser(
        "answers", help="학번·본문 열이 있는 답안 xlsx를 곧장 토큰화(파일 입력 전용)"
    )
    p_answers.add_argument("input", help="답안 원본 xlsx(학번·본문 열 포함, 예: OCR 결과 종합본)")
    p_answers.add_argument("--roster", required=True, help="명렬.json 경로")
    p_answers.add_argument("--mapping", required=True, help="매핑.json 경로")
    p_answers.add_argument("--out", required=True, help="토큰본.json 저장 경로(기존 파일이 있으면 토큰 단위로 병합)")
    p_answers.add_argument(
        "--title-column",
        help="제목 열(엑셀 열 문자 D 또는 '제목' 등). 지정하면 '[제목] ...' 형태로 본문 앞에 합쳐 함께 가명화한다",
    )
    p_answers.add_argument(
        "--sheet",
        help="처리할 시트명을 지정한다. 지정하지 않으면 답안 데이터가 있는 시트가 1개일 때 "
             "자동 진행하고, 2개 이상이면 학번이 겹치지 않고 헤더가 같을 때 자동으로 합쳐 "
             "진행한다. 학번이 겹치거나 헤더가 다르면 exit 1로 멈춘 뒤 안내한다",
    )
    p_answers.set_defaults(func=_cmd_answers)

    p_score = sub.add_parser("score", help="채점표 점수 토큰화(파일 입력 전용)")
    p_score.add_argument("input", help="채점표 원본 파일(xlsx, csv)")
    p_score.add_argument("--roster", required=True, help="명렬.json 경로")
    p_score.add_argument("--mapping", required=True, help="매핑.json 경로")
    p_score.add_argument("--out", required=True, help="점수.json 저장 경로")
    p_score.add_argument(
        "--column",
        help="점수 열(엑셀 열 문자 J/R/AA 또는 헤더 이름, 기본: 점수/총점/합계/평가점수 자동 탐지, "
             "공백 무시). 후보가 여럿이면 이 옵션 없이는 exit 1로 멈추고 선택지를 안내한다",
    )
    p_score.add_argument(
        "--grade-column",
        help="점수 열이 없는 채점표용 — 지정 열(문자 또는 헤더 이름)의 값을 등급 문자열 그대로 담는다",
    )
    p_score.add_argument(
        "--sum-columns",
        help="점수 열이 없는 채점표용 — 지정 범위(예: E:J)의 숫자를 합산해 점수로 쓴다",
    )
    p_score.add_argument(
        "--element-column", action="append",
        help="평가요소별 점수 열. '평가요소=열' 형식으로 반복 지정한다(예: --element-column 해석=C). "
             "--column 총점과 함께 쓸 수 있지만 --grade-column/--sum-columns와는 함께 쓸 수 없다",
    )
    p_score.add_argument(
        "--sheet",
        help="처리할 시트명을 지정한다. 지정하지 않으면 점수(또는 등급·합산) 데이터가 있는 "
             "시트가 1개일 때 자동 진행하고, 2개 이상이면 학번이 겹치지 않고 열의 의미(라벨)가 "
             "같을 때 자동으로 합쳐 진행한다(예: 반별로 나뉜 채점표). 학번이 겹치거나 시트마다 "
             "열의 의미가 다르면 exit 1로 멈춘 뒤 안내한다",
    )
    p_score.set_defaults(func=_cmd_score)

    p_confirm = sub.add_parser(
        "confirm-html",
        help="읽기 전용 명단 확인 HTML 생성(실명 포함 — 로컬 전용, destroy 파기 대상)",
    )
    p_confirm.add_argument("--roster", required=True, help="명렬.json 경로")
    p_confirm.add_argument(
        "--mapping",
        help="매핑.json 경로(선택). 있으면 학생별 제출 여부 열을 함께 표시한다",
    )
    p_confirm.add_argument(
        "--out", required=True,
        help="저장 경로. 파일명은 '확인'으로 시작하는 .html이어야 한다(예: 확인.html) — "
             "파기(destroy) 그물에 걸리게 하기 위해서다",
    )
    p_confirm.set_defaults(func=_cmd_confirm_html)

    p_finalize = sub.add_parser("finalize", help="토큰 → 실명 재결합")
    p_finalize.add_argument("input", help='토큰 초안 JSON({"classes":[{"name","students":[{"토큰",...}]}]})')
    p_finalize.add_argument("--roster", required=True, help="명렬.json 경로")
    p_finalize.add_argument("--mapping", required=True, help="매핑.json 경로")
    p_finalize.add_argument("--out", required=True, help="실명초안.json 저장 경로")
    p_finalize.set_defaults(func=_cmd_finalize)

    p_final = sub.add_parser("export-final", help="교사 검수본을 확정본 엑셀로 저장(실명 산출물)")
    p_final.add_argument("input", help="검수본(실명·보관용).json 경로(로컬에서만 읽는다)")
    p_final.add_argument("--roster", required=True, help="명렬.json 경로(학번·이름 대조용)")
    p_final.add_argument("--profile", required=True, help="활동프로파일.json 경로(파일 이름에 쓸 활동명)")
    p_final.add_argument("--out", required=True,
                         help="저장할 폴더. 파일 이름은 '<활동명> 세특 확정본.xlsx'가 된다"
                              "(.xlsx 경로를 주면 그 이름을 쓴다)")
    p_final.add_argument("--teacher-confirmed", action="store_true",
                         help="검수를 마치지 않은 학생이나 정하지 않은 문장이 있어도 저장한다. "
                              "교사가 대화에서 이대로 확정한다고 말했을 때만 쓴다")
    p_final.set_defaults(func=_cmd_export_final)

    p_review = sub.add_parser("review-bundle", help="브라우저 검수용 번들 생성(실명 산출물)")
    p_review.add_argument("--drafts", required=True,
                          help='실명 초안 JSON({"classes":[{"name","students":[{"학번","이름",...}]}]})')
    p_review.add_argument("--mapping", required=True, help="매핑.json 경로(토큰을 붙이는 데 필요)")
    p_review.add_argument("--sources",
                          help='토큰본.json 경로(선택, {"items":[{"토큰","본문"}]}). 있으면 학생별 '
                               "원문을 함께 싣는다(원문 속 토큰은 학번으로 되돌려 싣는다)")
    p_review.add_argument("--profile",
                          help="활동프로파일.json 경로(선택). 없으면 기본값(700/760)을 쓴다")
    p_review.add_argument("--out", required=True, help="검수번들.json 저장 경로(실명 포함 — 로컬 전용)")
    p_review.set_defaults(func=_cmd_review_bundle)

    p_diff = sub.add_parser(
        "check-review-diff",
        help="AI용 검수 diff의 수정문·메모까지 명렬과 대조해 개인정보 재노출을 차단",
    )
    p_diff.add_argument("input", help="검수diff(AI용).json 경로")
    p_diff.add_argument("--roster", required=True, help="명렬.json 경로(로컬 대조 전용)")
    p_diff.set_defaults(func=_cmd_check_review_diff)

    p_destroy = sub.add_parser("destroy", help="가명처리 중간 산출물 파기")
    p_destroy.add_argument("--dir", default=".", help="검사할 폴더(기본: 현재 폴더)")
    p_destroy.add_argument("--yes", action="store_true",
                           help="실제로 삭제한다(없으면 목록만 보여준다)")
    p_destroy.set_defaults(func=_cmd_destroy)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(run_cli(main))
