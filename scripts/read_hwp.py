# -*- coding: utf-8 -*-
"""옛 한글 문서(hwp 5.0)에서 글을 읽는다. 표준 라이브러리만 쓴다.

기록을 풀고 짜임을 읽는 방법은 syhwp(https://github.com/sysphere/syhwp)에서, 파일 안의 스트림을 꺼내는
방법은 korean-privacy-guard(https://github.com/1000ssam/korean-privacy-guard)에서 가져와 줄였다.
둘 다 MIT 라이선스이며 전문은 THIRD_PARTY_LICENSES.md에 있다.
본 제품은 한글과컴퓨터의 한글 문서 파일(.hwp) 공개 문서를 참고하여 개발하였습니다.
"""
from __future__ import annotations

import re
import struct
import zlib

OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
HWP_SIGNATURE = b"HWP Document File"
END = 0xFFFFFFFA  # 이 값부터는 섹터 번호가 아니라 끝이나 빈자리 표시다
MAX_SECTION = 64 * 1024 * 1024
MAX_DEPTH = 60
PASSWORD, DISTRIBUTION, COMPRESSED = 0x02, 0x04, 0x01
PARA_HEADER, PARA_TEXT = 66, 67
# 글 사이의 조절 문자. 여기 있는 것은 한 자리를, 나머지 1~23은 여덟 자리를 차지한다.
SHORT_CONTROLS = {10: "\n", 24: "-", 30: " ", 31: " "}


class LockedError(ValueError):
    """암호가 걸렸거나 배포용으로 잠근 문서."""


class _Ole:
    """OLE 복합 파일에서 이름으로 스트림을 꺼낸다."""

    def __init__(self, data: bytes):
        if data[:8] != OLE_MAGIC:
            raise ValueError("한글 문서가 아닙니다.")
        self.data = data
        self.size = 1 << struct.unpack_from("<H", data, 30)[0]
        if self.size not in (512, 4096):
            raise ValueError("파일이 깨졌습니다.")
        self.cutoff, mini_fat, _, extra = struct.unpack_from("<4I", data, 56)
        table = list(struct.unpack_from("<109I", data, 76))
        seen = set()
        while extra < END:
            if extra in seen:
                raise ValueError("파일이 깨졌습니다.")
            seen.add(extra)
            *more, extra = self._numbers(self._sector(extra))
            table += more
        self.fat = [n for sector in table if sector < END for n in self._numbers(self._sector(sector))]
        folder = self._chain(struct.unpack_from("<I", data, 48)[0])
        self.items = [self._entry(folder[i:i + 128]) for i in range(0, len(folder) - 127, 128)]
        root = self.items[0]
        self.mini = self._chain(root["start"]) if root["start"] < END else b""
        self.mini_fat = self._numbers(self._chain(mini_fat)) if mini_fat < END else []

    @staticmethod
    def _numbers(raw: bytes) -> tuple[int, ...]:
        return struct.unpack(f"<{len(raw) // 4}I", raw[:len(raw) // 4 * 4])

    @staticmethod
    def _entry(raw: bytes) -> dict:
        length, = struct.unpack_from("<H", raw, 64)
        left, right, child = struct.unpack_from("<3I", raw, 68)
        start, size = struct.unpack_from("<2I", raw, 116)
        return {"name": raw[:max(0, min(length, 64) - 2)].decode("utf-16-le", "replace").lower(),
                "left": left, "right": right, "child": child, "start": start, "size": size}

    def _sector(self, number: int) -> bytes:
        return self.data[(number + 1) * self.size:(number + 2) * self.size]

    def _chain(self, number: int) -> bytes:
        parts = []
        while number < END:
            if number >= len(self.fat) or len(parts) > len(self.fat):
                raise ValueError("파일이 깨졌습니다.")
            parts.append(self._sector(number))
            number = self.fat[number]
        return b"".join(parts)

    def children(self, item: dict) -> dict[str, dict]:
        out, todo, seen = {}, [item["child"]], set()
        while todo:
            number = todo.pop()
            if number >= len(self.items) or number in seen:
                continue
            seen.add(number)
            found = self.items[number]
            out[found["name"]] = found
            todo += [found["left"], found["right"]]
        return out

    def read(self, item: dict) -> bytes:
        if item["size"] >= self.cutoff:
            out = self._chain(item["start"])
        else:
            parts, number = [], item["start"]
            while number < END:
                if number >= len(self.mini_fat) or len(parts) > len(self.mini_fat):
                    raise ValueError("파일이 깨졌습니다.")
                parts.append(self.mini[number * 64:number * 64 + 64])
                number = self.mini_fat[number]
            out = b"".join(parts)
        if len(out) < item["size"]:
            raise ValueError("파일이 중간에서 끊겼습니다.")
        return out[:item["size"]]


def _inflate(raw: bytes) -> bytes:
    unpack = zlib.decompressobj(-15)
    try:
        out = unpack.decompress(raw, MAX_SECTION)
    except zlib.error as error:
        raise ValueError("파일이 깨졌습니다.") from error
    if unpack.unconsumed_tail:
        raise ValueError("파일이 너무 큽니다.")
    return out


def _tree(data: bytes) -> list:
    """이어진 기록을 깊이에 따라 (종류, 내용, 하위 기록)으로 엮는다."""
    root: list = []
    stack = [root]
    at = 0
    while at + 4 <= len(data):
        header, = struct.unpack_from("<I", data, at)
        at += 4
        tag, level, size = header & 0x3FF, header >> 10 & 0x3FF, header >> 20
        if size == 0xFFF:
            if at + 4 > len(data):
                break
            size, = struct.unpack_from("<I", data, at)
            at += 4
        if at + size > len(data):
            raise ValueError("파일이 중간에서 끊겼습니다.")
        node = (tag, data[at:at + size], [])
        at += size
        del stack[level + 1:]
        stack[-1].append(node)
        stack.append(node[2])
    return root


def _text(payload: bytes) -> str:
    units = struct.unpack(f"<{len(payload) // 2}H", payload[:len(payload) // 2 * 2])
    out, at = [], 0
    while at < len(units):
        unit = units[at]
        if unit >= 32:
            start = at
            while at < len(units) and units[at] >= 32:
                at += 1
            out.append(struct.pack(f"<{at - start}H", *units[start:at]).decode("utf-16-le", "replace"))
            continue
        if unit == 9:
            out.append("\t")
        out.append(SHORT_CONTROLS.get(unit, ""))
        at += 1 if unit in (0, 13) or unit in SHORT_CONTROLS or unit > 23 else 8
    return "".join(out)


def _paragraphs(nodes: list, out: list[str], depth: int = 0) -> None:
    """문단을 나온 순서대로 모은다. 표와 글상자 속 문단은 그것이 놓인 문단 뒤에 온다."""
    if depth > MAX_DEPTH:
        raise ValueError("문서 구조가 너무 깊습니다.")
    for tag, _, children in nodes:
        if tag == PARA_HEADER:
            line = "".join(_text(payload) for kind, payload, _ in children if kind == PARA_TEXT)
            if line.strip():
                out.append(line.rstrip("\n"))
        _paragraphs(children, out, depth + 1)


def is_hwp(data: bytes) -> bool:
    """OLE 파일 가운데 한글 문서인지 본다(옛 엑셀·워드도 같은 머리글을 쓴다)."""
    try:
        ole = _Ole(data)
        header = ole.children(ole.items[0]).get("fileheader")
        return bool(header) and ole.read(header).startswith(HWP_SIGNATURE)
    except (ValueError, IndexError, struct.error):
        return False


def read_hwp(data: bytes) -> str:
    try:
        ole = _Ole(data)
        top = ole.children(ole.items[0])
        header = ole.read(top["fileheader"])
        flags, = struct.unpack_from("<I", header, 36)
        if flags & (PASSWORD | DISTRIBUTION):
            raise LockedError("암호가 걸렸거나 배포용으로 잠근 문서입니다.")
        sections = {int(re.sub(r"\D", "", name)): item for name, item in ole.children(top["bodytext"]).items()
                    if re.fullmatch(r"section\d+", name)}
        out: list[str] = []
        for _, item in sorted(sections.items()):
            raw = ole.read(item)
            _paragraphs(_tree(_inflate(raw) if flags & COMPRESSED else raw), out)
    except (KeyError, IndexError, struct.error) as error:
        raise ValueError("파일이 깨졌습니다.") from error
    return "\n".join(out)
