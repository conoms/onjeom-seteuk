#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""입력 정규화 폴백 추출기 — 외부 MCP 없이 학생 원본에서 텍스트를 뽑는다.

지원: hwpx·docx(zip+xml, 표준 라이브러리), hwp 5.0(read_hwp), xlsx(openpyxl), 확장자 위장 HTML, 일반 텍스트.
지원 밖 포맷은 SKILL.md의 절차를 따른다: 이미지·스캔 pdf는 serve-mask로 이름과 학번을
가린 사본만 옮겨 적고, 잠긴 hwp와 구형 doc·xls는 새 형식으로 다시 저장하도록 안내한다.
"""
from __future__ import annotations

import re
import sys
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree

import read_hwp
from pseudonymize import _read_text

GUIDANCE = {
    "old-office": "구형 파일(doc, xls, 한글 97 이전 hwp)입니다. docx, xlsx, hwpx 형식으로 다시 저장해 주세요.",
    "hwp-locked": "암호가 걸렸거나 배포용으로 잠근 한글 문서입니다. 잠금을 풀어 다시 저장해 주세요.",
    "image": "이미지 파일입니다. serve-mask로 이름과 학번을 가린 뒤 사본만 전사하세요.",
    "pdf": "pdf 파일입니다. 준비실에서 답안으로 연결하세요. 스캔한 답안은 serve-mask로 가린 사본만 전사합니다.",
    "zip": "알 수 없는 zip 계열 파일입니다. 원본 형식을 확인해 주세요.",
}


class UnsupportedFormatError(Exception):
    def __init__(self, fmt: str):
        self.fmt = fmt
        super().__init__(GUIDANCE.get(fmt, f"지원하지 않는 형식입니다: {fmt}"))


def sniff_format(path) -> str:
    """확장자가 아니라 파일 헤더로 실제 포맷을 판정한다."""
    head = Path(path).open("rb").read(512)
    if head[:4] == b"PK\x03\x04":
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
        if any(n.startswith("Contents/") for n in names):
            return "hwpx"
        if any(n.startswith("xl/") for n in names):
            return "xlsx"
        if any(n.startswith("word/") for n in names):
            return "docx"
        return "zip"
    if head[:8] == read_hwp.OLE_MAGIC:
        return "hwp" if read_hwp.is_hwp(Path(path).read_bytes()) else "old-office"
    if head.startswith(read_hwp.HWP_SIGNATURE):  # 한글 97 이전 형식
        return "old-office"
    if head[:5] == b"%PDF-":
        return "pdf"
    if head[:4] == b"\x89PNG" or head[:3] == b"\xff\xd8\xff":
        return "image"
    upper = head.upper()
    if head.lstrip()[:1] == b"<" or b"<!DOCTYPE" in upper or b"<HTML" in upper:
        return "html"
    return "text"


def _paragraphs(root) -> list[str]:
    """한글·워드 문서의 문단을 순서대로 읽는다. 표 안의 문단은 바깥 문단에 겹쳐 넣지 않는다."""
    out: list[str] = []

    def walk(node, line):
        for child in node:
            tag = child.tag.rsplit("}", 1)[-1] if isinstance(child.tag, str) else ""
            if tag == "p":
                inner: list[str] = []
                place = len(out)
                walk(child, inner)
                if "".join(inner).strip():
                    out.insert(place, "".join(inner))
            elif tag == "t":
                line.append("".join(child.itertext()))
            elif tag in ("br", "lineBreak"):
                line.append("\n")
            elif tag == "tab":
                line.append("\t")
            elif tag != "Fallback":  # 워드가 글상자를 한 번 더 적어 두는 자리
                walk(child, line)

    walk(root, [])
    return out


def _extract_hwpx(path) -> str:
    with zipfile.ZipFile(path) as z:
        sections = sorted((n for n in z.namelist() if re.fullmatch(r"Contents/section\d+\.xml", n)),
                          key=lambda n: int(re.search(r"\d+", n).group()))
        return "\n".join(line for name in sections for line in _paragraphs(ElementTree.fromstring(z.read(name))))


def _extract_docx(path) -> str:
    with zipfile.ZipFile(path) as z:
        return "\n".join(_paragraphs(ElementTree.fromstring(z.read("word/document.xml"))))


class _HtmlText(HTMLParser):
    """표는 탭으로 나눈 줄로, 나머지 글은 나온 순서대로 모은다."""

    def __init__(self):
        super().__init__()
        self.lines = []
        self.row = None
        self.cell = None
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden += 1
        elif tag == "tr":
            self.row = []
        elif tag in ("td", "th"):
            self.cell = []
        elif tag == "br" and self.cell is not None:
            self.cell.append(" ")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.hidden = max(0, self.hidden - 1)
        elif tag in ("td", "th") and self.row is not None and self.cell is not None:
            self.row.append("".join(self.cell).replace("\n", " ").strip())
            self.cell = None
        elif tag == "tr" and self.row:
            self.lines.append("\t".join(self.row))
            self.row = None

    def handle_data(self, data):
        if self.hidden:
            return
        if self.cell is not None:
            self.cell.append(data)
        elif data.strip():
            self.lines.append(data.strip())

    def text(self) -> str:
        return "\n".join(self.lines)


def _extract_html(path) -> str:
    parser = _HtmlText()
    parser.feed(_read_text(path))
    return parser.text()


def _extract_xlsx(path) -> str:
    from openpyxl import load_workbook

    lines = []
    wb = load_workbook(path, read_only=True, data_only=True)
    for ws in wb.worksheets:
        lines.append(f"## 시트: {ws.title}")
        for row in ws.iter_rows(values_only=True):
            cells = ["" if c is None else str(c) for c in row]
            if any(c.strip() for c in cells):
                lines.append("\t".join(cells))
    wb.close()
    return "\n".join(lines)


def extract(path):
    """(포맷, 텍스트)를 반환한다. 지원 밖 포맷은 UnsupportedFormatError."""
    fmt = sniff_format(path)
    if fmt == "hwpx":
        return fmt, _extract_hwpx(path)
    if fmt == "hwp":
        try:
            return fmt, read_hwp.read_hwp(Path(path).read_bytes())
        except read_hwp.LockedError as error:
            raise UnsupportedFormatError("hwp-locked") from error
    if fmt == "html":
        return fmt, _extract_html(path)
    if fmt == "xlsx":
        return fmt, _extract_xlsx(path)
    if fmt == "text":
        return fmt, _read_text(path)
    if fmt == "docx":
        return fmt, _extract_docx(path)
    raise UnsupportedFormatError(fmt)


def main(argv=None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")

    import argparse

    parser = argparse.ArgumentParser(description="학생 원본 텍스트 추출기(폴백)")
    parser.add_argument("file", help="추출할 파일 경로")
    args = parser.parse_args(argv)

    try:
        fmt, text = extract(args.file)
    except UnsupportedFormatError as e:
        print(f"[{e.fmt}] {e}")
        return 2
    print(f"[형식: {fmt}]")
    print(text)
    return 0


if __name__ == "__main__":
    from pseudonymize import run_cli
    raise SystemExit(run_cli(main))
