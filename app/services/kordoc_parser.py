"""Kordoc document parsing and JD section extraction.

Kordoc is a Node package, while the application is FastAPI/Python.  The small
JSON bridge keeps the two runtimes independent and lets the review API expose
the original block/page evidence before NCS lookup is started.
"""

from __future__ import annotations

import atexit
import base64
import csv
import hashlib
import hmac
import html
import json
import logging
import os
import queue
import re
import shutil
import subprocess
import threading
import time
import unicodedata
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from app.services.request_budget import clamp_timeout_to_request_budget


logger = logging.getLogger(__name__)


class KordocParseError(RuntimeError):
    """Raised when Kordoc cannot parse an uploaded document."""


class KordocStructureLimitError(KordocParseError):
    """Raised when document structure metadata exceeds safe expansion limits."""


_DETAIL_CANDIDATE_CELL_MAX_CHARS = 4_096
_DETAIL_COMPOSITE_MAX_SEGMENTS = 128
_DETAIL_CANDIDATE_MAX_COUNT = 256
_TEXT_LINE_BREAK_RE = re.compile(r"\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]")


class _LocalKordocUnavailable(KordocParseError):
    """Raised only when the local Node/Kordoc runtime cannot be started."""


_KORDOC_PARSER_VERSION = "4.24.1"
_KORDOC_BRIDGE_MAX_BYTES = 4 * 1024 * 1024
_KORDOC_BRIDGE_PATH = "/api/kordoc-parse"
_KORDOC_BRIDGE_ED25519_PUBLIC_KEY_RAW = (
    "VBlGEy_kzpdThiEEmtrGj7hU6bfUkNtw0SjIrXwK8vA"
)
_SAFE_PARSER_NAMES = {
    "kordoc",
    "plain_text",
    "pdf_text_fallback",
    "hwp_text_fallback",
    "hwpx_text_fallback",
    "mixed_document_parsers",
    "unknown",
}

_BULLET_CHARS = "•○●□■▪▫◦ㅇ"


_SECTION_ALIASES: dict[str, tuple[str, ...]] = {
    "duties": (
        "수행업무",
        "직무수행내용",
        "주요업무",
        "담당업무",
        "직무내용",
        "직무내용(세부업무)",
        "직무내용 세부업무",
        "수행내용",
        "담당직무",
        "기관주요업무",
    ),
    "qualifications": (
        "지원자격",
        "자격요건",
        "응시자격",
        "필수자격",
        "필요자격",
        "자격기준",
        "자격사항",
        "지원요건",
        "응시요건",
        "관련 자격",
        "관련자격",
    ),
    "preferences": (
        "우대사항",
        "우대조건",
        "가점사항",
        "우대요건",
    ),
    "knowledge": ("필요지식", "지식"),
    "skills": ("필요기술", "기술", "필요지식/기술", "필요지식 및 기술", "필요능력", "필요 역량"),
    "attitudes": ("직무수행태도", "수행태도", "태도"),
    "basic_competencies": ("직업기초능력", "기초능력"),
    "ability_units": (
        "요구능력단위",
        "주요능력단위",
        "능력단위",
        "능력단위명",
        "능력단위명칭",
    ),
    "ncs_detail": (
        "세분류",
        "세분류명",
        "NCS세분류",
        "NCS 세분류",
        "NCS세분류명",
        "NCS 세분류명",
        "직무 세분류",
        "세분류(직무)",
        "세분류(직무명)",
        "NCS분류체계 세분류",
        "NCS 분류체계 세분류",
        "세분류(특화분류)",
        "NCS 세분류(특화분류)",
        "소분류 세분류",
        "소분류 세분류(특화분류)",
    ),
}

_NOTICE_REVIEW_ALIASES: dict[str, tuple[str, ...]] = {
    "duty_text": (
        "담당업무",
        "수행업무",
        "직무수행내용",
        "직무내용",
        "주요업무",
        "채용분야 주요업무",
        "직무기술서",
    ),
    "evaluation_text": (
        "평가항목",
        "평가기준",
        "면접평가",
        "면접 평가",
        "면접전형",
        "면접심사",
        "심사기준",
        "전형방법",
        "직무능력",
        "직업기초능력",
    ),
    "qualification_text": (
        "지원자격",
        "응시자격",
        "자격요건",
        "필수자격",
        "지원요건",
    ),
    "preference_text": (
        "우대사항",
        "우대조건",
        "가점사항",
        "우대요건",
    ),
}

# These labels are safe enough to treat as transitions even when a PDF text
# layer glues the next table row directly onto the previous row's value.
_INLINE_SECTION_TRANSITION_ALIASES: dict[str, tuple[str, ...]] = {
    "knowledge": ("필요지식",),
    "skills": ("필요지식/기술", "필요지식 및 기술", "필요기술"),
    "attitudes": ("직무수행태도", "수행태도"),
    "qualifications": (
        "필요자격",
        "필수자격",
        "지원자격",
        "응시자격",
        "자격요건",
        "자격사항",
    ),
    "preferences": ("우대사항", "우대조건", "가점사항", "우대요건"),
    "basic_competencies": ("직업기초능력",),
}


# Characters ``_norm`` deletes: whitespace and separators, middle-dot
# variants, and every private-use code point (Unicode category ``Co``, which is
# exactly these three ranges).  Deleting the union in one pass yields the same
# text as deleting each set in turn.
_NORM_DROP_RE = re.compile(
    "[\\s:：·•\\-_/\\\\()\\[\\]{}ᆞ․‧∙⋅・ㆍ"
    "\ue000-\uf8ff\U000f0000-\U000ffffd\U00100000-\U0010fffd]+"
)


def _norm(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or ""))
    return _NORM_DROP_RE.sub("", text).lower()


_SECTION_ALIAS_KEYS = {
    section: frozenset(_norm(alias) for alias in aliases)
    for section, aliases in _SECTION_ALIASES.items()
}
_ABBREVIATED_DETAIL_LABEL_KEYS = frozenset({_norm("세"), _norm("세분")})


def _scope_label_key(value: Any) -> str:
    """Normalize a displayed detail label for exact scope association."""

    text = unicodedata.normalize("NFKC", str(value or "")).lower()
    text = re.sub(r"\(\s*이하\b[^)]*\)", "", text)
    return re.sub(r"[^0-9a-z가-힣]", "", text)


def _exact_detail_hint_matches(
    value: Any,
    detail_candidates: list[str],
) -> tuple[list[str], str]:
    """Match an explicit ability-unit detail hint without fuzzy inference.

    Some institutions qualify a current detail name in the source, for example
    ``사무행정(기록물)`` while the classification table declares
    ``사무행정``. Accept the base only when one trailing, non-nested
    parenthetical qualifier can be removed and the remaining label is an exact
    normalized member of this document's extracted detail set.
    """

    hint = unicodedata.normalize("NFKC", str(value or "")).strip()
    if not hint:
        return [], ""
    hint_key = _scope_label_key(hint)
    exact = [
        detail
        for detail in detail_candidates
        if hint_key and _scope_label_key(detail) == hint_key
    ]
    if exact:
        return exact, "embedded_exact_detail_hint"

    # This is an evidence alias, not a general parenthetical-stripping rule.
    # Current NCS contains canonical detail names with meaningful parentheses,
    # so broad suffix removal would silently corrupt valid classifications.
    qualified_aliases = {
        _scope_label_key("사무행정(기록물)"): _scope_label_key("사무행정"),
    }
    target_key = qualified_aliases.get(hint_key)
    if not target_key:
        return [], ""
    base_matches = [
        detail
        for detail in detail_candidates
        if _scope_label_key(detail) == target_key
    ]
    if len(base_matches) == 1:
        return base_matches, "embedded_exact_base_detail_hint"
    return [], ""


_CLEAN_TEXT_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
# "[붙임 1] 누리집 [주소](https://…)": the link starts at its own bracket.
_CLEAN_TEXT_LINK_RE = re.compile(r"\[((?:[^\[\]\n]|\[[^\[\]\n]*\])*)\]\([^)\n]*\)")
_CLEAN_TEXT_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
# "<보안 교육> 이수자" is text; only markup goes. Korean words without "=" are not a tag,
# unless the name is a real HTML element.
_CLEAN_TEXT_TAG_RE = re.compile(
    r"</?(?:a|b|i|u|s|p|br|hr|em|img|col|sub|sup|ins|del|div|pre|svg|code|span|font|mark|small|strong"
    r"|table|thead|tbody|tfoot|tr|t[dh]|colgroup|caption|ul|ol|li|dl|dt|dd|h[1-6]|html|head|body|title"
    r"|meta|link|style|script|noscript|iframe|frame|object|embed|form|input|button|select|textarea"
    r"|audio|video|source|base|math|template)\b[^<>]*>"
    r"|<(?!(?=[^<>=]*>)[^<>=]*[가-힣])[^<>]+>",
    re.IGNORECASE,
)
# A single "~" is how Korean documents write a range (3~5년), so only the paired
# strikethrough mark is markup.
_CLEAN_TEXT_EMPHASIS_RE = re.compile(r"[*_`]+|~{2,}")
# Kordoc 4.24 escapes literal Markdown characters ("3\~5년", "\* 해당자").
_CLEAN_TEXT_ESCAPE_RE = re.compile(r"\\([\\|~<>\[\]#$*_`])")
_CLEAN_TEXT_ESCAPED = {"~": "\x01", "<": "\x02", "*": "", "_": "", "`": ""}
_CLEAN_TEXT_SPACE_RE = re.compile(r"[ \t\r\f\v]+")
_CLEAN_TEXT_NEWLINES_RE = re.compile(r"\n{2,}")


def _clean_text(value: Any, *, normalize_nfkc: bool = True, preserve_blank_lines: bool = False) -> str:
    text = str(value or "")
    if normalize_nfkc:
        text = unicodedata.normalize("NFKC", text)
    text = _CLEAN_TEXT_IMAGE_RE.sub("", text)
    text = _CLEAN_TEXT_LINK_RE.sub(r"\1", text)
    escaped = "\\" in text
    if escaped:
        text = _CLEAN_TEXT_ESCAPE_RE.sub(
            lambda match: _CLEAN_TEXT_ESCAPED.get(match[1], match[1]), text
        )
    text = _CLEAN_TEXT_BR_RE.sub("\n", text)
    text = _CLEAN_TEXT_TAG_RE.sub(" ", text)
    text = _CLEAN_TEXT_EMPHASIS_RE.sub("", text)
    if escaped:
        text = text.replace("\x01", "~").replace("\x02", "<")
    text = _CLEAN_TEXT_SPACE_RE.sub(" ", text)
    if not preserve_blank_lines:
        text = _CLEAN_TEXT_NEWLINES_RE.sub("\n", text)
    text = text.strip(" |\t\r\n:：-•")
    return text.strip()


def _split_table_row(line: str, *, preserve_blank_lines: bool = False) -> list[str]:
    raw = line.strip()
    if not raw.startswith("|"):
        return []
    raw = raw.strip("|")
    return [
        _clean_text(part, normalize_nfkc=False, preserve_blank_lines=preserve_blank_lines)
        for part in raw.split("|")
    ]


def _is_separator_row(cells: list[str]) -> bool:
    return bool(cells) and all(not cell or re.fullmatch(r"[-: ]+", cell or "") for cell in cells)


# "1." and "가." number an item; "1.5배" and "2026. 12. 1." are values.
_ITEM_MARKER_RE = re.compile(
    r"^(?:[-*•○●□■\xa1]|(?!\d{1,3}\.\d{1,2}(?!\d)|\d{1,4}\s*\.\s*\d{1,2}\s*\.)\d+[.)]|[가-힣][.)])\s*"
)


def _split_items(text: str, *, normalize_nfkc: bool = True) -> list[str]:
    value = _clean_text(text, normalize_nfkc=normalize_nfkc)
    if not value:
        return []
    value = re.sub(r"<br\s*/?>", "\n", value, flags=re.IGNORECASE)
    parts = re.split(r"\n+|(?<=;)\s*|(?<=；)\s*|(?<=•)\s*", value)
    output: list[str] = []
    seen: set[str] = set()
    for part in parts:
        item = _ITEM_MARKER_RE.sub("", part.strip())
        if item and item not in seen:
            seen.add(item)
            output.append(item)
    return output


def _section_for_label(label: str) -> str | None:
    key = _norm(label)
    if not key:
        return None
    for section, alias_keys in _SECTION_ALIAS_KEYS.items():
        if key in alias_keys:
            return section
    if "세분류" in key and any(marker in key for marker in ("ncs", "특화분류", "소분류")):
        return "ncs_detail"
    return None


def _is_abbreviated_detail_label(value: Any) -> bool:
    """Recognize ``세`` only inside an already identified classification table.

    Some public-institution HWP tables abbreviate the four hierarchy rows to
    ``대/중/소/세``.  Treating ``세`` as a global alias would be unsafe because
    it is an ordinary Korean syllable, so callers must first establish the
    surrounding ``분류체계`` context.
    """

    return _norm(value) in _ABBREVIATED_DETAIL_LABEL_KEYS


def _section_prefix_for_text(value: str) -> tuple[str, str] | None:
    """Read a table label even when PDF flattening glues its value to it.

    Kordoc normally preserves table cells, but some HWP-to-PDF conversions
    return lines such as ``필요지식·전기도면...`` or
    ``직무수행태도안전관리...``.  Exact-label matching leaves every later
    line inside the previous section, so use only unambiguous section labels
    as line prefixes and preserve the attached value for human review.
    """

    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    if not text:
        return None
    ambiguous = {_norm("지식"), _norm("기술"), _norm("태도")}
    aliases = sorted(
        (
            (section, alias)
            for section, values in _SECTION_ALIASES.items()
            for alias in values
            if _norm(alias) not in ambiguous
        ),
        key=lambda item: len(_norm(item[1])),
        reverse=True,
    )
    for section, alias in aliases:
        # PDF text can insert spaces or line-break remnants between the label
        # characters.  At this point each input is already one logical line,
        # so optional whitespace is safe and keeps the remainder indexable.
        pattern = r"\s*".join(re.escape(char) for char in alias if not char.isspace())
        match = re.match(rf"^{pattern}\s*[:：\-]?\s*(.*)$", text, flags=re.DOTALL)
        if match:
            return section, match.group(1).strip()
    return None


def _split_inline_section_transitions(value: str) -> tuple[str, list[tuple[str, str]]] | None:
    """Split strong table labels that were concatenated onto one PDF line."""

    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    if not text:
        return None
    matches: list[tuple[int, int, str]] = []
    for section, aliases in _INLINE_SECTION_TRANSITION_ALIASES.items():
        for alias in aliases:
            pattern = r"\s*".join(re.escape(char) for char in alias if not char.isspace())
            for match in re.finditer(pattern, text):
                matches.append((match.start(), match.end(), section))
    if not matches:
        return None

    # Prefer the longest label at the same position (for example
    # ``필요지식/기술`` over its ``필요지식`` prefix) and drop overlaps.
    matches.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    selected: list[tuple[int, int, str]] = []
    for start, end, section in matches:
        if selected and start < selected[-1][1]:
            continue
        selected.append((start, end, section))

    prefix = text[: selected[0][0]].strip()
    segments: list[tuple[str, str]] = []
    for index, (_start, end, section) in enumerate(selected):
        next_start = selected[index + 1][0] if index + 1 < len(selected) else len(text)
        remainder = text[end:next_start]
        remainder = re.sub(r"^\s*[:：\-]?\s*", "", remainder).strip()
        segments.append((section, remainder))
    return prefix, segments


_DETAIL_NON_VALUE_LABELS = (
    "대분류",
    "중분류",
    "소분류",
    "세분류",
    "분류체계",
    "ncs분류체계",
    "직무정의",
    "직무 설명",
    "핵심책무",
    "주요사업",
    "기관주요사업",
    "기관주요업무",
    "공단 소개",
    "공단 주요 사업",
    "공단주요사업",
    "능력단위",
    "능력단위명",
    "능력단위명칭",
    "능력단위코드",
    "요구 능력 단위",
    "직무수행내용",
    "필요지식",
    "필요기술",
    "필요능력",
    "필요 역량",
    "직무수행태도",
    "관련자격",
    "요건",
    "교육요건",
    "NCS기반 채용전형 절차",
    "서류접수 → 면접시험",
    "공고문 참조",
    "제한없음",
    "의사소통능력",
    "수리능력",
    "문제해결능력",
    "자기개발능력",
    "자원관리능력",
    "대인관계능력",
    "정보능력",
    "기술능력",
    "조직이해능력",
    "직업윤리",
    "디지털능력",
    "자기관리능력",
    "해당사항 없음",
    "해당 없음",
    "없음",
    "미정",
)
_BASIC_COMPETENCY_LABELS = (
    "의사소통능력",
    "수리능력",
    "문제해결능력",
    "자기개발능력",
    "자원관리능력",
    "대인관계능력",
    "정보능력",
    "기술능력",
    "조직이해능력",
    "직업윤리",
    "디지털능력",
    "자기관리능력",
)


@lru_cache(maxsize=16)
def _normalized_literal_keys(labels: tuple[str, ...]) -> frozenset[str]:
    return frozenset(_norm(label) for label in labels)


_DETAIL_SENTENCE_FRAGMENT_RE = re.compile(
    r"^(?:의|로|으로|를|을|은|는|이|가|에|에서|에게|와|과|도|만|및)\s"
    r"|(?:니다|[가-힣][다함]\.)\s*$"
)


def _is_detail_sentence_fragment(value: str) -> bool:
    """Return whether one split candidate is prose rather than a detail label.

    A detail name is a noun label.  A split item that starts with a detached
    postposition or ends like a sentence is the rest of a sentence in which
    ``세분류`` was only a word, e.g. ``…(세분류)의 하위 요소를 참고하여
    제시하였습니다`` or ``NCS 미개발 직무(세분류)로 별도 분석을 통해 내용 도출``.
    Apply it to split items only: a whole cell may hold real details followed
    by a prose line.  Current official names are never fragments.
    """

    text = _clean_text(value)
    if not text or _norm(text) in _official_ncs_detail_name_keys():
        return False
    return bool(_DETAIL_SENTENCE_FRAGMENT_RE.search(text))


def _looks_like_detail_candidate(value: str) -> bool:
    text = _clean_text(value)
    if not text:
        return False
    if re.fullmatch(r"(?:p(?:age)?\.?|페이지)\s*\d+(?:\s*/\s*\d+)?", text, flags=re.IGNORECASE):
        return False
    # Broken PDF table cells sometimes expose only one side of a parenthesized
    # label (for example ``(글로벌경영사무`` / ``지원)``).  Such fragments are
    # never complete NCS detail names and must not be promoted independently.
    for opener, closer in (("(", ")"), ("[", "]")):
        if text.count(opener) != text.count(closer):
            return False
    key = _norm(text)
    # A wide classification table can place the adjacent code-column header
    # after the detail header in the same physical row. It is metadata, never
    # a source-stated NCS detail.
    if re.fullmatch(r"ncs(?:분류)?(?:코드|code)(?:8자리)?", key):
        return False
    if not key or key in _normalized_literal_keys(_DETAIL_NON_VALUE_LABELS):
        return False
    noise_fragments = {
        "개발전",
        "직무개요",
        "직무정의",
        "ncs세분류직무설명",
        "세부직무",
        "세부직무및직무수행내용",
        "직무수행내용",
        "ncs미개발",
    }
    if any(fragment in key for fragment in noise_fragments):
        return False
    if _is_ksa_column_heading(text) or key == "ncs참고":
        return False
    if re.search(r"(?:https?://|www\.)", text, flags=re.IGNORECASE):
        return False
    if sum(
        label_key in key
        for label_key in _normalized_literal_keys(_BASIC_COMPETENCY_LABELS)
    ) >= 2:
        return False
    if "미개발" in key:
        return False
    if _section_for_label(text) and _section_for_label(text) != "ncs_detail":
        return False
    compact = re.sub(r"\s+", "", text)
    if re.search(r"[○●□■※]", text):
        return False
    # Current official detail names are authoritative even when they are
    # longer than the generic prose heuristic or contain words such as "및".
    # This preserves labels like 지능형교통체계(ITS) 운영 및 유지관리.
    if key in _official_ncs_detail_name_keys():
        return True
    if len(compact) > 18 and any(marker in text for marker in ("업무", "부대업무", "잡역", " 및 ")):
        return False
    if len(text) > 40:
        return False
    return bool(re.search(r"[가-힣A-Za-z]", text))


def _is_non_ncs_table_label(value: str) -> bool:
    text = _clean_text(value)
    if not text:
        return False
    section = _section_for_label(text)
    if section and section != "ncs_detail":
        return True
    key = _norm(text)
    labels = {
        "주요사업",
        "기관주요사업",
        "기관 주요사업",
        "기관주요업무",
        "기관 주요업무",
        "주요업무",
        "담당업무",
        "직무내용",
        "직무 내용",
        "직무정의",
        "직무수행내용",
        "직무 수행내용",
        "세부업무",
        "능력단위",
        "능력단위명",
        "능력단위코드",
        "중점 수행분야",
        "중점수행분야",
        "필요지식",
        "필요기술",
        "직무수행태도",
        "관련자격",
        "근무예정부서",
        "채용분야",
        "공단 소개",
        "공단 주요 사업",
        "공단주요사업",
        "NCS기반 채용전형 절차",
        "전형방법",
        "요건",
        "교육요건",
        "핵심책무",
        "직무 설명",
    }
    return key in {_norm(label) for label in labels}


def _is_detail_value_stop_label(value: str) -> bool:
    """Return whether a flattened row has moved beyond the detail values."""

    key = _norm(value)
    labels = {
        "능력단위",
        "능력단위명",
        "능력단위명칭",
        "능력단위코드",
        "요구 능력 단위",
        "직무수행내용",
        "주요업무",
        "담당업무",
        "필요지식",
        "필요기술",
        "직무수행태도",
        "직업기초능력",
        "직업공통능력",
        "관련자격",
        "공단 소개",
        "공단 주요 사업",
        "공단주요사업",
        "NCS기반 채용전형 절차",
        "전형방법",
        "요건",
        "교육요건",
        "핵심책무",
        "직무 설명",
    }
    return bool(key and key in {_norm(label) for label in labels}) or _is_ksa_column_heading(value)


def _is_ksa_column_heading(value: Any) -> bool:
    key = _norm(_clean_text(value))
    return bool(re.fullmatch(r"(?:지식|기술|태도)명(?:(?:ncs)?참고)?", key))


def _row_declares_no_ncs_mapping(cells: list[str]) -> bool:
    key = _norm(" ".join(str(cell or "") for cell in cells))
    return bool(
        key
        and "ncs" in key
        and (
            "mapping가능한직무" in key
            or "매핑가능한직무" in key
            or "mapping" in key
            or "분류체계미개발" in key
            or "미개발분야" in key
        )
        and any(marker in key for marker in ("없어", "없음", "미개발", "별도분석"))
    )


def _row_contains_classification_marker(cells: list[str]) -> bool:
    return any(_norm(cell) in {_norm("분류체계"), _norm("NCS 분류체계")} for cell in cells)


def _is_blank_or_dash_cell(value: Any) -> bool:
    raw = unicodedata.normalize("NFKC", str(value or "")).strip()
    text = _clean_text(raw)
    if not text:
        return True
    return not bool(re.search(r"[가-힣A-Za-z0-9]", text))


def _detail_candidate_filter_reason(value: Any) -> str:
    text = _clean_text(value)
    if _is_blank_or_dash_cell(value):
        return "blank_or_dash_detail_cell"
    key = _norm(text)
    if key in {_norm(item) for item in ("해당사항 없음", "해당 없음", "없음", "미정")}:
        return "declared_no_mapping"
    if _row_declares_no_ncs_mapping([text]) or ("세분류" in key and "미개발" in key):
        return "declared_no_mapping"
    if "미개발" in key:
        return "undeveloped_ncs_value"
    if _section_for_label(text):
        return "classification_label_not_value"
    if len(text) > 40:
        return "value_too_long"
    if len(re.sub(r"\s+", "", text)) > 18 and any(marker in text for marker in ("업무", "부대업무", "잡역", " 및 ")):
        return "duty_text_not_detail"
    if re.search(r"[○●□■※]", text):
        return "bullet_or_note_text"
    return "filtered_candidate_not_detail_like"


def _row_has_ncs_classification_context(cells: list[str]) -> bool:
    key = _norm(" ".join(str(cell or "") for cell in cells))
    if not key:
        return False
    if "ncs" in key and any(marker in key for marker in ("분류체계", "대분류", "중분류", "소분류", "세분류")):
        return True
    return "분류체계" in key and any(marker in key for marker in ("대분류", "중분류", "소분류", "세분류"))


def _ncs_detail_absence_diagnostics(markdown: str) -> dict[str, Any]:
    text = _clean_text(markdown)
    key = _norm(text)
    states: list[str] = []
    evidence: list[str] = []
    filtered_reasons: list[str] = []
    base_reason = _ncs_detail_absence_reason(markdown)
    pipe_detail_index: int | None = None

    def add_state(value: str) -> None:
        if value and value not in states:
            states.append(value)

    def add_evidence(value: Any) -> None:
        snippet = re.sub(r"\s+", " ", _clean_text(value))[:160]
        if snippet and snippet not in evidence:
            evidence.append(snippet)

    def add_filtered_reason(reason: str) -> None:
        if reason and reason not in filtered_reasons:
            filtered_reasons.append(reason)

    def note_detail_value(value: Any, source: Any) -> None:
        reason = _detail_candidate_filter_reason(value)
        if reason == "declared_no_mapping":
            add_state("declared_no_mapping")
        elif reason == "blank_or_dash_detail_cell":
            add_state("blank_or_dash_detail_cell")
        elif not _looks_like_detail_candidate(str(value or "")):
            add_filtered_reason(reason)
            add_state(f"filtered_candidate_reason={reason}")
        add_evidence(source)

    if _row_declares_no_ncs_mapping([text]) or ("세분류" in key and "미개발" in key):
        add_state("declared_no_mapping")
        add_evidence(text)

    for raw_line in str(markdown or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        cells = _split_table_row(line)
        if cells:
            if _is_separator_row(cells):
                continue
            if _row_has_ncs_classification_context(cells):
                add_state("saw_ncs_table")
                add_evidence(line)
            if any(_section_for_label(cell) == "ncs_detail" for cell in cells):
                add_state("saw_detail_header")
            if _row_declares_no_ncs_mapping(cells):
                add_state("declared_no_mapping")
                add_evidence(line)
                continue
            label_index = next((i for i, cell in enumerate(cells) if _section_for_label(cell) == "ncs_detail"), -1)
            if label_index >= 0:
                add_state("saw_detail_header")
                pipe_detail_index = label_index
                value_cells = cells[label_index + 1 :]
                if value_cells:
                    for value in value_cells:
                        note_detail_value(value, line)
                else:
                    add_evidence(line)
                continue
            if pipe_detail_index is not None and not any(_section_for_label(cell) for cell in cells):
                value = cells[pipe_detail_index] if pipe_detail_index < len(cells) else cells[-1]
                note_detail_value(value, line)
                continue
        match = re.search(
            r"(?:NCS\s*)?세분류(?:명|\(\s*직무(?:명)?\s*\))?\s*[:：]\s*(.*)$",
            line,
            flags=re.IGNORECASE,
        )
        if match:
            add_state("saw_detail_header")
            value = match.group(1)
            note_detail_value(value, line)

    for raw_table in re.findall(r"<table[^>]*>(.*?)</table>", str(markdown or ""), flags=re.IGNORECASE | re.DOTALL):
        header_sections: dict[int, str] = {}
        classification_context = False
        for raw_row in re.findall(r"<tr[^>]*>(.*?)</tr>", raw_table, flags=re.IGNORECASE | re.DOTALL):
            cells = [
                _clean_text(html.unescape(re.sub(r"<[^>]+>", " ", cell)))
                for cell in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", raw_row, flags=re.IGNORECASE | re.DOTALL)
            ]
            if not any(cells):
                continue
            row_text = " ".join(cells)
            classification_context = classification_context or _row_contains_classification_marker(cells)
            if _row_has_ncs_classification_context(cells):
                add_state("saw_ncs_table")
                add_evidence(row_text)
            if any(_section_for_label(cell) == "ncs_detail" for cell in cells):
                add_state("saw_detail_header")
            if _row_declares_no_ncs_mapping(cells):
                add_state("declared_no_mapping")
                add_evidence(row_text)
                continue
            row_sections: dict[int, str] = {}
            for idx, cell in enumerate(cells):
                section = _section_for_label(cell)
                if not section:
                    continue
                target_idx = idx
                cell_key = _norm(cell)
                if section == "ncs_detail" and "소분류" in cell_key and "세분류" in cell_key:
                    target_idx = idx + 1
                row_sections[target_idx] = section
            if row_sections:
                header_sections = row_sections
            label_index = next((i for i, cell in enumerate(cells) if _section_for_label(cell) == "ncs_detail"), -1)
            if label_index < 0 and classification_context:
                label_index = next((i for i, cell in enumerate(cells) if _is_abbreviated_detail_label(cell)), -1)
            if label_index >= 0:
                add_state("saw_detail_header")
                value_cells = cells[label_index + 1 :]
                if value_cells:
                    for value in value_cells:
                        note_detail_value(value, row_text)
                else:
                    add_evidence(row_text)
                continue
            detail_value_indexes = [idx for idx, section in header_sections.items() if section == "ncs_detail"]
            if detail_value_indexes and not any(_section_for_label(cell) for cell in cells):
                add_state("saw_detail_header")
                max_header_idx = max(header_sections) if header_sections else -1
                shift = max(0, max_header_idx - (len(cells) - 1))
                for idx in detail_value_indexes:
                    cell_idx = idx - shift if idx >= len(cells) else idx
                    value = cells[cell_idx] if 0 <= cell_idx < len(cells) else ""
                    note_detail_value(value, row_text)

    if base_reason == "multi_role_healthcare_document_without_explicit_ncs_detail":
        matched_healthcare_markers = [
            marker
            for marker in (
                "간호직",
                "의료기술직",
                "약무직",
                "업무협력직",
                "임상교수",
                "임상병리",
                "영상의학",
                "의료사회복지",
                "의무기록",
            )
            if _norm(marker) and _norm(marker) in key
        ]
        if matched_healthcare_markers:
            add_state("multi_role_healthcare_markers_without_ncs_detail")
            add_state(f"healthcare_marker_count={len(matched_healthcare_markers)}")
            add_evidence("healthcare markers: " + ", ".join(matched_healthcare_markers[:8]))
            add_evidence(text)

    if base_reason == "recruitment_notice_not_job_description":
        add_state("recruitment_notice_markers_without_job_description")
        add_evidence(text)
    elif base_reason and not states:
        if base_reason == "translation_role_without_explicit_ncs_detail":
            add_state("translation_role_markers_without_ncs_detail")
        elif base_reason == "multi_role_healthcare_document_without_explicit_ncs_detail":
            add_state("multi_role_healthcare_markers_without_ncs_detail")
        elif base_reason == "job_document_without_explicit_ncs_detail":
            add_state("job_document_markers_without_ncs_classification")
        else:
            add_state(base_reason)
        add_evidence(text)

    if "declared_no_mapping" in states:
        reason = "no_ncs_mapping_declared"
    elif base_reason == "recruitment_notice_not_job_description":
        reason = base_reason
    elif "blank_or_dash_detail_cell" in states:
        reason = "ncs_detail_cell_blank_or_dash"
    elif filtered_reasons:
        reason = "ncs_detail_candidate_filtered"
    elif "saw_ncs_table" in states and "saw_detail_header" in states:
        reason = "ncs_detail_header_without_candidate"
    elif "saw_ncs_table" in states:
        reason = "ncs_table_without_detail_header"
    else:
        reason = base_reason

    return {
        "reason": reason,
        "state": "; ".join(states),
        "evidence": " | ".join(evidence)[:500],
        "filtered_candidate_reason": "; ".join(filtered_reasons),
        "saw_ncs_table": "saw_ncs_table" in states,
        "saw_detail_header": "saw_detail_header" in states,
        "blank_or_dash_detail_cell": "blank_or_dash_detail_cell" in states,
        "declared_no_mapping": "declared_no_mapping" in states,
    }


def _is_full_ncs_code(value: Any) -> bool:
    """Return whether *value* is only a complete NCS classification code.

    Public-institution job descriptions use several equivalent renderings,
    including ``01010101``, ``01-01-01-01`` and ``(01010101)``.  A two-digit
    table ordinal such as ``01.`` is intentionally not a full code.
    """

    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    text = re.sub(r"^NCS\s*", "", text, flags=re.IGNORECASE).strip()
    if not text or not re.fullmatch(r"[\d\s()[\]{}.,/_:\-]+", text):
        return False
    digit_count = len(re.sub(r"\D", "", text))
    return 6 <= digit_count <= 10


_OFFICIAL_NCS_SCLASS_CODES: frozenset[str] | None = None
_OFFICIAL_NCS_SCLASS_HIERARCHY_KEYS: frozenset[tuple[str, str, str]] | None = None
_OFFICIAL_NCS_CLASSIFICATION_NAME_KEYS: frozenset[str] | None = None
_OFFICIAL_NCS_DETAIL_NAME_KEYS: frozenset[str] | None = None
_OFFICIAL_NCS_UNIT_NAME_KEYS: frozenset[str] | None = None
_OFFICIAL_NCS_UNIT_NAME_KEYS: frozenset[str] | None = None


def _official_ncs_sclass_codes() -> frozenset[str]:
    """Load the bundled six-digit NCS codes used to disambiguate joined text.

    A separator-free value such as ``010101프로젝트관리`` is otherwise
    indistinguishable from an ordinary digit-leading name.  Only a prefix
    whose first six digits exist in the official catalog is safe to remove.
    """

    global _OFFICIAL_NCS_SCLASS_CODES
    if _OFFICIAL_NCS_SCLASS_CODES is not None:
        return _OFFICIAL_NCS_SCLASS_CODES

    csv_path = Path(__file__).resolve().parents[2] / "ncs_sclass_codes_with_code_no.csv"
    codes: set[str] = set()
    try:
        with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                code = str(row.get("NCS_CODE_NO") or "").strip()
                if re.fullmatch(r"\d{6}", code):
                    codes.add(code)
    except (OSError, UnicodeError, csv.Error):
        # Fail closed for the ambiguous no-separator case. Separated code
        # prefixes continue to use the syntax-only behavior below.
        codes.clear()
    _OFFICIAL_NCS_SCLASS_CODES = frozenset(codes)
    return _OFFICIAL_NCS_SCLASS_CODES


def _official_ncs_sclass_hierarchy_keys() -> frozenset[tuple[str, str, str]]:
    """Load normalized 대/중/소분류 triples for exact hierarchy validation."""

    global _OFFICIAL_NCS_SCLASS_HIERARCHY_KEYS
    if _OFFICIAL_NCS_SCLASS_HIERARCHY_KEYS is not None:
        return _OFFICIAL_NCS_SCLASS_HIERARCHY_KEYS
    csv_path = Path(__file__).resolve().parents[2] / "ncs_sclass_codes_with_code_no.csv"
    keys: set[tuple[str, str, str]] = set()
    try:
        with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                hierarchy = (
                    _norm(row.get("NCS_LCLAS_CDNM")),
                    _norm(row.get("NCS_MCLAS_CDNM")),
                    _norm(row.get("NCS_SCLAS_CDNM")),
                )
                if all(hierarchy):
                    keys.add(hierarchy)
    except (OSError, UnicodeError, csv.Error):
        keys.clear()
    _OFFICIAL_NCS_SCLASS_HIERARCHY_KEYS = frozenset(keys)
    return _OFFICIAL_NCS_SCLASS_HIERARCHY_KEYS


def _official_ncs_classification_name_keys() -> frozenset[str]:
    """Load normalized 대분류, 중분류, and 소분류 names.

    These labels are not 세분류. A middle dot inside ``총무·인사`` or
    ``세탁·수선`` must not be treated as a list of child detail names.
    """

    global _OFFICIAL_NCS_CLASSIFICATION_NAME_KEYS
    if _OFFICIAL_NCS_CLASSIFICATION_NAME_KEYS is not None:
        return _OFFICIAL_NCS_CLASSIFICATION_NAME_KEYS
    csv_path = Path(__file__).resolve().parents[2] / "ncs_sclass_codes_with_code_no.csv"
    keys: set[str] = set()
    try:
        with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
            for row in csv.DictReader(handle):
                for field in ("NCS_LCLAS_CDNM", "NCS_MCLAS_CDNM", "NCS_SCLAS_CDNM"):
                    key = _norm(row.get(field))
                    if key:
                        keys.add(key)
    except (OSError, UnicodeError, csv.Error):
        keys.clear()
    _OFFICIAL_NCS_CLASSIFICATION_NAME_KEYS = frozenset(keys)
    return _OFFICIAL_NCS_CLASSIFICATION_NAME_KEYS


def _official_ncs_detail_name_keys() -> frozenset[str]:
    """Load normalized current detail names for fail-closed cell splitting."""

    global _OFFICIAL_NCS_DETAIL_NAME_KEYS
    if _OFFICIAL_NCS_DETAIL_NAME_KEYS is not None:
        return _OFFICIAL_NCS_DETAIL_NAME_KEYS
    catalog_path = Path(__file__).resolve().parents[1] / "data" / "ncs_detail_catalog.json"
    keys: set[str] = set()
    try:
        payload = json.loads(catalog_path.read_text(encoding="utf-8"))
        for row in payload.get("details") or []:
            if not isinstance(row, dict):
                continue
            if str(row.get("usage_yn") or "").strip().upper() != "Y":
                continue
            key = _norm(row.get("name"))
            if key:
                keys.add(key)
    except (OSError, UnicodeError, json.JSONDecodeError, AttributeError):
        keys.clear()
    _OFFICIAL_NCS_DETAIL_NAME_KEYS = frozenset(keys)
    return _OFFICIAL_NCS_DETAIL_NAME_KEYS


def _official_ncs_unit_name_keys() -> frozenset[str]:
    """Load normalized current unit names for conservative cell splitting."""

    global _OFFICIAL_NCS_UNIT_NAME_KEYS
    if _OFFICIAL_NCS_UNIT_NAME_KEYS is not None:
        return _OFFICIAL_NCS_UNIT_NAME_KEYS
    catalog_path = Path(__file__).resolve().parents[1] / "data" / "ncs_unit_catalog.json"
    keys: set[str] = set()
    try:
        payload = json.loads(catalog_path.read_text(encoding="utf-8"))
        for row in payload.get("units") or []:
            if not isinstance(row, dict):
                continue
            key = _norm(row.get("name"))
            if key:
                keys.add(key)
    except (OSError, UnicodeError, json.JSONDecodeError, AttributeError):
        keys.clear()
    _OFFICIAL_NCS_UNIT_NAME_KEYS = frozenset(keys)
    return _OFFICIAL_NCS_UNIT_NAME_KEYS


def _legacy_official_ncs_unit_name_keys() -> frozenset[str]:
    global _OFFICIAL_NCS_UNIT_NAME_KEYS
    if _OFFICIAL_NCS_UNIT_NAME_KEYS is not None:
        return _OFFICIAL_NCS_UNIT_NAME_KEYS
    catalog_path = Path(__file__).resolve().parents[1] / "data" / "ncs_unit_catalog.json"
    try:
        payload = json.loads(catalog_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        _OFFICIAL_NCS_UNIT_NAME_KEYS = frozenset()
        return _OFFICIAL_NCS_UNIT_NAME_KEYS
    rows = payload.get("units") if isinstance(payload, dict) else []
    keys = {
        _norm(str(row.get("name") or ""))
        for row in rows
        if isinstance(row, dict) and _norm(str(row.get("name") or ""))
    }
    _OFFICIAL_NCS_UNIT_NAME_KEYS = frozenset(keys)
    return _OFFICIAL_NCS_UNIT_NAME_KEYS


def _is_official_joined_ncs_code(value: Any) -> bool:
    if not _is_full_ncs_code(value):
        return False
    normalized = unicodedata.normalize("NFKC", str(value or "")).strip()
    normalized = re.sub(r"^NCS\s*", "", normalized, flags=re.IGNORECASE).strip()
    digits = re.sub(r"\D", "", normalized)
    if len(digits) not in {6, 8, 10}:
        return False
    # Whitespace is safe inside a joined code only for the canonical
    # two-digit grouping (``01 01 01직무명``). This prevents the leading
    # digit of a real label such as ``3D프린터개발`` from being swallowed after
    # an already separated ``010101 `` prefix.
    if re.search(r"\s", normalized):
        groups = re.findall(r"\d+", normalized)
        if len(groups) < 2 or any(len(group) != 2 for group in groups):
            return False
    return digits[:6] in _official_ncs_sclass_codes()


def _leading_official_sclass_boundary(value: str) -> int | None:
    """Locate the end of a leading official six-digit base code."""

    text = str(value or "")
    digit_count = 0
    for index, char in enumerate(text):
        if char.isdecimal():
            digit_count += 1
        if digit_count != 6:
            continue
        prefix = text[: index + 1]
        if _is_official_joined_ncs_code(prefix):
            return index + 1
        return None
    return None


def _strip_full_ncs_code_prefix(value: str) -> str:
    """Remove a leading full NCS code without consuming the detail name."""

    # Preserve the name exactly (for example the official ``CO₂`` spelling).
    # ``_is_full_ncs_code`` applies NFKC only to the code fragment it checks.
    text = str(value or "").strip()
    if not text:
        return ""

    boundaries: list[tuple[int, int]] = [
        (match.start(), match.end())
        for match in re.finditer(r"\s+|[.．:：/,_\-]+", text)
    ]
    # Kordoc occasionally drops the space after a parenthesized code.
    boundaries.extend(
        (match.start(), match.start())
        for match in re.finditer(r"(?<=[)\]}）］】])(?=[A-Za-z가-힣])", text)
    )
    # Some PDF/HWP parsers concatenate a bare code and its label without any
    # separator.  This split is ambiguous, so accept it only when the leading
    # six-digit classification exists in the bundled official NCS catalog.
    joined_boundaries = {
        match.start()
        for match in re.finditer(r"(?<=\d)(?=[A-Za-z가-힣])", text)
    }
    base_boundary = _leading_official_sclass_boundary(text)
    if base_boundary is not None and re.search(
        r"[A-Za-z가-힣]", text[base_boundary:]
    ):
        joined_boundaries.add(base_boundary)
    boundaries.extend((position, position) for position in joined_boundaries)

    matches: list[tuple[int, int, str]] = []
    for start, end in boundaries:
        prefix = text[:start].strip()
        remainder = text[end:].strip()
        if not remainder or not re.search(r"[A-Za-z가-힣]", remainder):
            continue
        if _is_full_ncs_code(prefix) and (
            start not in joined_boundaries or _is_official_joined_ncs_code(prefix)
        ):
            digit_count = len(re.sub(r"\D", "", prefix))
            matches.append((digit_count, end, remainder))
    if not matches:
        return text
    # Prefer the longest valid code.  This keeps ``010101-01 직무명`` from
    # stopping after the first six digits and leaving ``01 직무명`` behind.
    matches.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return matches[0][2]


def _clean_detail_candidate_text(value: str) -> str:
    # Preserve official surface spelling such as ``CO₂``. Code recognition
    # normalizes only the candidate prefix in ``_is_full_ncs_code``.
    text = _clean_text(value, normalize_nfkc=False)
    text = re.sub(r"\s+", " ", text)
    if _is_full_ncs_code(text):
        return ""
    without_code = _strip_full_ncs_code_prefix(text)
    if without_code != text:
        text = without_code
    else:
        text = re.sub(r"^\d{1,2}(?:\s*[,，.．)）：:\-－]\s*|\s+)", "", text)
    if _is_full_ncs_code(text):
        return ""
    # A number at the end belongs to the next PDF table cell when Kordoc has
    # flattened adjacent numbered cells into one string (``총무 01.``).
    text = re.sub(r"\s+\d{1,2}\s*[.]\s*$", "", text)
    text = re.sub(r"\s*[\(（\[]\s*특화\s*분류\s*[\)）\]]\s*", "", text)
    text = re.sub(
        r"\s*[\(（\[]\s*\*?\s*NCS\s*미개발\s*분야\s*[\)）\]]\s*$",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"^[,;/|]+", "", text)
    text = re.sub(r"[,;/|:：\\\-]+$", "", text)
    # Institutions commonly suffix a terminal official detail with ``등`` to
    # indicate a non-exhaustive list. Remove it only when the remaining text
    # is an exact current official detail, preserving arbitrary source labels.
    without_etc = re.sub(r"\s+등\s*$", "", text).strip()
    if without_etc != text and _norm(without_etc) in _official_ncs_detail_name_keys():
        text = without_etc
    # A rowspan/colspan conversion can append the next bullet list to the
    # terminal detail cell. Preserve only an official detail prefix before
    # that list; never promote the neighbouring duties as detail candidates.
    bullet_match = re.search(r"\s*[ㅇᄋ○◦]\s*", text)
    if bullet_match:
        prefix = text[: bullet_match.start()].strip(" ,;/|:：\\-")
        if _norm(prefix) in _official_ncs_detail_name_keys():
            text = prefix
    return _clean_text(text, normalize_nfkc=False)


def _legacy_strip_trailing_parenthetical_qualifier(value: Any) -> str:
    text = str(value or "").strip()
    if not text.endswith(")"):
        return text
    depth = 0
    for index in range(len(text) - 1, -1, -1):
        char = text[index]
        if char == ")":
            depth += 1
        elif char == "(":
            depth -= 1
            if depth == 0:
                prefix = text[:index].rstrip()
                return prefix or text
    return text


def _legacy_exact_detail_scope_matches(
    value: Any,
    detail_pool: list[Any],
) -> tuple[list[str], str]:
    direct_key = _scope_label_key(value)
    direct_matches = [
        str(detail or "").strip()
        for detail in detail_pool
        if direct_key and _scope_label_key(detail) == direct_key
    ]
    if direct_matches:
        return direct_matches, "embedded_exact_detail_hint"
    base_value = _legacy_strip_trailing_parenthetical_qualifier(value)
    base_key = _scope_label_key(base_value)
    base_matches = [
        str(detail or "").strip()
        for detail in detail_pool
        if base_key and _scope_label_key(detail) == base_key
    ]
    if base_matches and base_key != direct_key:
        return base_matches, "embedded_exact_base_detail_hint"
    return [], ""


def _split_top_level_commas(text: str) -> list[str]:
    parts: list[str] = []
    start = 0
    depth = 0
    for index, char in enumerate(text):
        if char in "([{":
            depth += 1
        elif char in ")]}" and depth:
            depth -= 1
        elif char == "," and depth == 0:
            parts.append(text[start:index].strip(" ,;"))
            start = index + 1
    parts.append(text[start:].strip(" ,;"))
    return [part for part in parts if part]


def _legacy_split_numbered_item_by_safe_commas(
    text: str,
    *,
    ordinal: str,
) -> list[dict[str, str]]:
    parts = _split_top_level_commas(text)
    if len(parts) <= 1:
        return [{"text": text, "ordinal": ordinal}]
    if len(parts) > 4 or any(len(part) > 120 for part in parts):
        return [{"text": text, "ordinal": ordinal}]
    official_keys = _official_ncs_unit_name_keys()
    first_is_exact = _norm(parts[0]) in official_keys
    all_exact = all(_norm(part) in official_keys for part in parts)
    qualified_tail = all("(" in part and ")" in part for part in parts[1:])
    if not all_exact and not (first_is_exact and qualified_tail):
        return [{"text": text, "ordinal": ordinal}]
    return [{"text": part, "ordinal": ordinal} for part in parts]


def _mask_parenthetical_groups(text: str) -> tuple[str, dict[str, str]]:
    groups: dict[str, str] = {}

    def replace(match: re.Match[str]) -> str:
        token = f"\ufff0{len(groups)}\ufff0"
        groups[token] = match.group(0)
        return token

    masked = re.sub(r"\([^()]*\)|（[^（）]*）", replace, text)
    return masked, groups


def _restore_parenthetical_groups(text: str, groups: dict[str, str]) -> str:
    restored = text
    for token, value in groups.items():
        restored = restored.replace(token, value)
    return restored


def _official_dot_spans(text: str, detail_keys: frozenset[str]) -> list[str]:
    """Merge the longest official detail spans across middle dots."""

    masked, groups = _mask_parenthetical_groups(text)
    unified = re.sub(r"[‧･ㆍ•∙⋅・]", "·", masked)
    if "·" not in unified:
        restored = _restore_parenthetical_groups(unified, groups).strip()
        return [restored] if restored else []
    raw_parts = [part.strip() for part in unified.split("·") if part.strip()]
    if len(raw_parts) < 2:
        restored = _restore_parenthetical_groups(unified, groups).strip()
        return [restored] if restored else []

    merged: list[str] = []
    index = 0
    while index < len(raw_parts):
        matched_end = 0
        for end in range(len(raw_parts), index, -1):
            candidate = _restore_parenthetical_groups(
                "·".join(raw_parts[index:end]),
                groups,
            ).strip()
            if candidate and _norm(candidate) in detail_keys:
                matched_end = end
                break
        if matched_end <= index:
            merged.append(
                _restore_parenthetical_groups(raw_parts[index], groups).strip()
            )
            index += 1
            continue
        merged.append(
            _restore_parenthetical_groups(
                "·".join(raw_parts[index:matched_end]),
                groups,
            ).strip()
        )
        index = matched_end
    return [part for part in merged if part]


def split_joined_official_detail_labels(value: str) -> list[str]:
    """Split a detail cell only when every piece is a current 세분류.

    Job descriptions join official detail names with a middle dot or ``및``.
    The same punctuation is also part of official names and of 대·중·소분류
    labels, so a split is accepted only when the whole label is not itself a
    current detail or classification name and every resulting span is a
    current detail. Anything else stays intact for human review.
    """

    text = str(value or "").strip()
    if not text or not re.search(r"[·‧･ㆍ•∙⋅・]|및", text):
        return [text] if text else []
    detail_keys = _official_ncs_detail_name_keys()
    if not detail_keys or len(text) > 80:
        return [text]
    if _norm(text) in detail_keys or _norm(text) in _official_ncs_classification_name_keys():
        return [text]

    def accepted(parts: list[str]) -> bool:
        cleaned = [part.strip() for part in parts if part and part.strip()]
        return (
            2 <= len(cleaned) <= 6
            and all(len(part) <= 40 for part in cleaned)
            and all(_norm(part) in detail_keys for part in cleaned)
        )

    and_parts = [part.strip() for part in re.split(r"\s*및\s*", text) if part.strip()]
    if len(and_parts) > 1:
        resolved: list[str] = []
        and_parts_are_official = True
        for part in and_parts:
            spans = _official_dot_spans(part, detail_keys)
            if not spans or not all(_norm(span) in detail_keys for span in spans):
                and_parts_are_official = False
                break
            resolved.extend(spans)
        if and_parts_are_official and accepted(resolved):
            return resolved

    spans = _official_dot_spans(text, detail_keys)
    if accepted(spans):
        return spans
    completed = _complete_shared_detail_suffix(spans, detail_keys)
    if accepted(completed):
        return completed
    if len(and_parts) > 1:
        flattened: list[str] = []
        for part in and_parts:
            dotted = _official_dot_spans(part, detail_keys)
            flattened.extend(dotted or [part])
        completed_and = _complete_shared_detail_suffix(flattened, detail_keys)
        if accepted(completed_and):
            return completed_and
    return [text]


_SHARED_DETAIL_SUFFIXES = ("조리",)


def _complete_shared_detail_suffix(
    parts: list[str],
    detail_keys: frozenset[str],
) -> list[str]:
    """Restore a suffix shared by a written list, such as ``한식·양식조리``.

    The completion is returned only when every resulting name is a current
    official detail. A partial or invented suffix never becomes a candidate.
    """

    if len(parts) < 2:
        return []
    last = parts[-1].strip()
    suffix = next(
        (
            item
            for item in _SHARED_DETAIL_SUFFIXES
            if last.endswith(item) and last != item
        ),
        "",
    )
    if not suffix:
        return []
    completed: list[str] = []
    for part in parts:
        piece = part.strip()
        if not piece or piece == suffix:
            continue
        completed.append(piece if piece.endswith(suffix) else f"{piece}{suffix}")
    if not completed or any(_norm(part) not in detail_keys for part in completed):
        return []
    return completed


def unwrap_detail_line_breaks(value: str) -> str:
    """Join a visual line wrap only when that raises official detail coverage.

    ``시각\\n디자인`` is one current detail, and ``일식·\\n복어조리`` is two.
    ``회계·감사\\n세무`` is already two complete details, so the line break stays.
    """

    text = str(value or "")
    if "\n" not in text:
        return text
    collapsed = re.sub(r"\s*\n\s*", "", text)
    if collapsed == text:
        return text
    original_score = _official_detail_piece_count(text)
    collapsed_score = _official_detail_piece_count(collapsed)
    if collapsed_score > original_score:
        return collapsed
    return text


def _official_detail_piece_count(value: str) -> int:
    keys = _official_ncs_detail_name_keys()
    if not keys:
        return 0
    count = 0
    for coarse in re.split(r"[\n,，、;/|]+", str(value or "")):
        part = coarse.strip()
        if not part:
            continue
        spans = split_joined_official_detail_labels(part)
        pieces = spans if len(spans) > 1 else [part]
        count += sum(1 for piece in pieces if _norm(piece) in keys)
    return count


def _expand_composite_detail_candidate(value: str) -> list[str]:
    text = _clean_detail_candidate_text(value)
    if not text:
        return []
    if len(text) > _DETAIL_CANDIDATE_CELL_MAX_CHARS:
        raise KordocStructureLimitError(
            "NCS detail candidate cell exceeds the safe limit"
        )

    # A slash normally separates multiple detail labels, but it is also part
    # of official NCS names such as ``QM/QC관리``.  Keep acronym-to-acronym
    # slashes intact so an official label is not degraded into two false
    # candidates (``QM`` and ``QC관리``).
    protected_slash = "\ufff0"
    split_text = re.sub(r"(?<=[A-Za-z])/(?=[A-Za-z])", protected_slash, text)
    separated = [
        cleaned
        for part in re.split(r"\s*(?:[,，、;/|¡]+)\s*", split_text)
        if (cleaned := _clean_detail_candidate_text(part.replace(protected_slash, "/")))
    ]
    if len(separated) > _DETAIL_COMPOSITE_MAX_SEGMENTS:
        raise KordocStructureLimitError(
            "NCS detail candidate group exceeds the safe limit"
        )
    if len(separated) > 1 and all(_looks_like_detail_candidate(part) for part in separated):
        return separated

    numbered = [
        cleaned
        for part in re.split(r"\s+(?=\d{1,2}\s*[,.)：:\-])", text)
        if (cleaned := _clean_detail_candidate_text(part))
    ]
    if len(numbered) > _DETAIL_COMPOSITE_MAX_SEGMENTS:
        raise KordocStructureLimitError(
            "NCS detail candidate group exceeds the safe limit"
        )
    if len(numbered) > 1 and all(_looks_like_detail_candidate(part) for part in numbered):
        return numbered

    # A shared suffix (``한식·양식·조리``) expands to the official names
    # themselves. Try it before the joined-label split, which matches on
    # normalized keys and would keep the source spelling ``양식·조리``.
    unified = re.sub(r"[‧･ㆍ•∙⋅・]", "·", text)
    parts = [_clean_detail_candidate_text(part) for part in unified.split("·")]
    parts = [part for part in parts if part]
    if len(parts) >= 2:
        detail_keys = _official_ncs_detail_name_keys()
        for suffix in _SHARED_DETAIL_SUFFIXES:
            if not any(part.endswith(suffix) or part == suffix for part in parts):
                continue
            expanded: list[str] = []
            for part in parts:
                if part == suffix:
                    continue
                expanded.append(part if part.endswith(suffix) else f"{part}{suffix}")
            if (
                expanded
                and detail_keys
                and all(_norm(part) in detail_keys for part in expanded)
            ):
                return expanded

    joined = split_joined_official_detail_labels(text)
    if len(joined) > 1:
        return joined
    return [text]


def _official_numbered_detail_cell_segments(value: Any) -> list[str]:
    """Split a long numbered detail cell only when every segment is official.

    This recovers physical cells containing several current detail labels while
    rejecting malformed tables whose ``세분류`` column actually contains
    capability-unit names.
    """

    segments = _expand_composite_detail_candidate(str(value or ""))
    official_keys = _official_ncs_detail_name_keys()
    if len(segments) < 2 or not official_keys:
        return []
    if not all(_norm(segment) in official_keys for segment in segments):
        return []
    return segments


_HTML_TABLE_MAX_SPAN = 256
_HTML_TABLE_MAX_COLUMNS = 256
_HTML_TABLE_MAX_LOGICAL_CELLS = 10_000
_HTML_TABLE_MAX_TABLES = 128
_MARKDOWN_TABLE_MAX_LOGICAL_CELLS = 2_048
_DOCUMENT_MAX_TEXT_LINES = 5_000
_DOCUMENT_MAX_MARKDOWN_CHARS = 1_000_000


def _validate_markdown_table_document_budget(markdown: str) -> None:
    text = str(markdown or "")
    if len(text) > _DOCUMENT_MAX_MARKDOWN_CHARS:
        raise KordocStructureLimitError(
            "document Markdown size exceeds the safe limit"
        )
    for line_break_count, _match in enumerate(
        _TEXT_LINE_BREAK_RE.finditer(text),
        start=1,
    ):
        if line_break_count >= _DOCUMENT_MAX_TEXT_LINES:
            raise KordocStructureLimitError(
                "document line count exceeds the safe limit"
            )
    logical_cell_count = 0
    table_count = 0
    current_rows = 0

    def flush() -> None:
        nonlocal current_rows, table_count
        if current_rows >= 2:
            table_count += 1
            if table_count > _HTML_TABLE_MAX_TABLES:
                raise KordocStructureLimitError(
                    "Markdown table count exceeds the safe limit"
                )
        current_rows = 0

    for raw_line in text.splitlines():
        cells = _split_table_row(raw_line.strip())
        if not cells:
            flush()
            continue
        if _is_separator_row(cells):
            continue
        if len(cells) > _HTML_TABLE_MAX_COLUMNS:
            raise KordocStructureLimitError(
                "Markdown table width exceeds the safe limit"
            )
        logical_cell_count += len(cells)
        if logical_cell_count > _MARKDOWN_TABLE_MAX_LOGICAL_CELLS:
            raise KordocStructureLimitError(
                "Markdown table size exceeds the safe limit"
            )
        current_rows += 1
    flush()


def _bounded_html_cell_span(attrs: str, attribute: str) -> int:
    match = re.search(
        rf"\b{re.escape(attribute)}\s*=\s*[\"']?(\d+)",
        attrs,
        flags=re.IGNORECASE,
    )
    if not match:
        return 1
    digits = match.group(1)
    if len(digits) > 4:
        raise KordocStructureLimitError("HTML table span exceeds the safe limit")
    value = max(1, int(digits))
    if value > _HTML_TABLE_MAX_SPAN:
        raise KordocStructureLimitError("HTML table span exceeds the safe limit")
    return value


def _validate_html_grid_width(column: int, colspan: int) -> None:
    if column + colspan > _HTML_TABLE_MAX_COLUMNS:
        raise KordocStructureLimitError("HTML table width exceeds the safe limit")


def _html_table_grid(raw_table: str) -> list[tuple[list[str], set[int]]]:
    """Expand simple Kordoc HTML tables into logical column coordinates.

    Kordoc preserves ``rowspan`` and ``colspan`` in its markdown HTML.  A
    regex that only reads visible cells shifts the NCS detail column whenever
    parent hierarchy cells span rows or columns, which can promote a
    ``소분류`` value to a false ``세분류`` candidate.  This small grid builder
    retains those coordinates without introducing a full HTML dependency.
    """

    rows: list[tuple[list[str], set[int]]] = []
    carry: dict[int, tuple[str, int]] = {}
    logical_cell_count = 0
    for raw_row_match in re.finditer(
        r"<tr[^>]*>(.*?)</tr>",
        raw_table,
        flags=re.IGNORECASE | re.DOTALL,
    ):
        raw_row = raw_row_match.group(1)
        logical: dict[int, str] = {column: value for column, (value, _remaining) in carry.items()}
        fresh_columns: set[int] = set()
        next_carry: dict[int, tuple[str, int]] = {
            column: (value, remaining - 1)
            for column, (value, remaining) in carry.items()
            if remaining > 1
        }
        column = 0
        raw_cells = re.finditer(
            r"<t[dh](?P<attrs>[^>]*)>(?P<body>.*?)</t[dh]>",
            raw_row,
            flags=re.IGNORECASE | re.DOTALL,
        )
        for raw_cell_match in raw_cells:
            attrs = raw_cell_match.group("attrs")
            body = raw_cell_match.group("body")
            while column in logical:
                column += 1
            # "&lt;확인서&gt;" is text; unescaped as is, it would be dropped as a tag.
            text = _clean_text(
                html.unescape(re.sub(r"<[^>]+>", " ", body).replace("&lt;", "\\<")),
                normalize_nfkc=False,
            )
            colspan = _bounded_html_cell_span(attrs, "colspan")
            rowspan = _bounded_html_cell_span(attrs, "rowspan")
            _validate_html_grid_width(column, colspan)
            for offset in range(colspan):
                target = column + offset
                logical[target] = text
                if offset == 0:
                    fresh_columns.add(target)
                if rowspan > 1:
                    next_carry[target] = (text, rowspan - 1)
            column += colspan
        carry = next_carry
        if not logical:
            continue
        width = max(logical) + 1
        logical_cell_count += width
        if logical_cell_count > _HTML_TABLE_MAX_LOGICAL_CELLS:
            raise KordocStructureLimitError("HTML table size exceeds the safe limit")
        rows.append(([logical.get(index, "") for index in range(width)], fresh_columns))
    return rows


def _validate_html_table_document_budget(markdown: str) -> None:
    table_count = 0
    logical_cell_count = 0
    for table_match in re.finditer(
        r"<table[^>]*>(.*?)</table>",
        str(markdown or ""),
        flags=re.IGNORECASE | re.DOTALL,
    ):
        table_count += 1
        if table_count > _HTML_TABLE_MAX_TABLES:
            raise KordocStructureLimitError("HTML table count exceeds the safe limit")
        for row, _fresh_columns in _html_table_grid(table_match.group(1)):
            logical_cell_count += len(row)
            if logical_cell_count > _HTML_TABLE_MAX_LOGICAL_CELLS:
                raise KordocStructureLimitError("HTML document table size exceeds the safe limit")


def _html_table_position_grid(raw_table: str) -> list[list[dict[str, Any]]]:
    """Return a rowspan/colspan-expanded HTML grid with source coordinates.

    ``_html_table_grid`` intentionally exposes only text because it predates
    the review UI's evidence contract.  Training and audit exports also need
    to know exactly which physical cell supplied a value.  Each logical slot
    therefore retains both its expanded coordinate and the origin cell that
    owns it.  A carried/colspan slot never pretends to be a second source.
    """

    rows: list[list[dict[str, Any]]] = []
    carry: dict[int, tuple[dict[str, Any], int]] = {}
    logical_cell_count = 0
    for row_index, raw_row_match in enumerate(
        re.finditer(r"<tr[^>]*>(.*?)</tr>", raw_table, flags=re.IGNORECASE | re.DOTALL)
    ):
        raw_row = raw_row_match.group(1)
        logical: dict[int, dict[str, Any]] = {}
        next_carry: dict[int, tuple[dict[str, Any], int]] = {}
        for column, (origin, remaining) in carry.items():
            logical[column] = {
                **origin,
                "row": row_index,
                "column": column,
                "carried": True,
            }
            if remaining > 1:
                next_carry[column] = (origin, remaining - 1)

        column = 0
        raw_cells = re.finditer(
            r"<t[dh](?P<attrs>[^>]*)>(?P<body>.*?)</t[dh]>",
            raw_row,
            flags=re.IGNORECASE | re.DOTALL,
        )
        for source_column, raw_cell_match in enumerate(raw_cells):
            attrs = raw_cell_match.group("attrs")
            body = raw_cell_match.group("body")
            while column in logical:
                column += 1
            text = _clean_text(
                html.unescape(re.sub(r"<[^>]+>", " ", body)),
                normalize_nfkc=False,
            )
            colspan = _bounded_html_cell_span(attrs, "colspan")
            rowspan = _bounded_html_cell_span(attrs, "rowspan")
            _validate_html_grid_width(column, colspan)
            origin = {
                "text": text,
                # Preserve paragraph boundaries before stripping HTML tags,
                # while keeping the established handling of a single <br>.
                "ability_text": "\n\n".join(
                    _clean_text(
                        html.unescape(re.sub(r"<[^>]+>", " ", paragraph)),
                        normalize_nfkc=False,
                        preserve_blank_lines=True,
                    )
                    for paragraph in re.split(
                        r"(?:<br\s*/?>|\r?\n)[ \t]*(?:<br\s*/?>|\r?\n)",
                        body,
                        flags=re.IGNORECASE,
                    )
                ),
                "origin_row": row_index,
                "origin_column": column,
                "source_column": source_column,
                "row_span": rowspan,
                "column_span": colspan,
            }
            for offset in range(colspan):
                target = column + offset
                logical[target] = {
                    **origin,
                    "row": row_index,
                    "column": target,
                    "carried": offset > 0,
                }
                if rowspan > 1:
                    next_carry[target] = (origin, rowspan - 1)
            column += colspan
        carry = next_carry
        if logical:
            width = max(logical) + 1
            logical_cell_count += width
            if logical_cell_count > _HTML_TABLE_MAX_LOGICAL_CELLS:
                raise KordocStructureLimitError("HTML table size exceeds the safe limit")
            rows.append(
                [
                    logical.get(
                        index,
                        {
                            "text": "",
                            "row": row_index,
                            "column": index,
                            "origin_row": row_index,
                            "origin_column": index,
                            "source_column": index,
                            "row_span": 1,
                            "column_span": 1,
                            "carried": False,
                        },
                    )
                    for index in range(width)
                ]
            )
    return rows


def _markdown_table_position_grids(markdown: str) -> list[list[list[dict[str, Any]]]]:
    """Return simple pipe tables with physical row/column coordinates."""

    tables: list[list[list[dict[str, Any]]]] = []
    current_rows: list[list[str]] = []
    current_ability_rows: list[list[str]] = []
    logical_cell_count = 0

    def flush() -> None:
        nonlocal current_rows, current_ability_rows
        if len(current_rows) >= 2:
            if len(tables) >= _HTML_TABLE_MAX_TABLES:
                raise KordocStructureLimitError(
                    "Markdown table count exceeds the safe limit"
                )
            tables.append(
                [
                    [
                        {
                            "text": value,
                            "ability_text": current_ability_rows[row_index][column],
                            "row": row_index,
                            "column": column,
                            "origin_row": row_index,
                            "origin_column": column,
                            "source_column": column,
                            "row_span": 1,
                            "column_span": 1,
                            "carried": False,
                        }
                        for column, value in enumerate(values)
                    ]
                    for row_index, values in enumerate(current_rows)
                ]
            )
        current_rows = []
        current_ability_rows = []

    for raw_line in str(markdown or "").splitlines():
        cells = _split_table_row(raw_line.strip())
        if not cells:
            flush()
            continue
        if _is_separator_row(cells):
            continue
        if len(cells) > _HTML_TABLE_MAX_COLUMNS:
            raise KordocStructureLimitError(
                "Markdown table width exceeds the safe limit"
            )
        logical_cell_count += len(cells)
        if logical_cell_count > _MARKDOWN_TABLE_MAX_LOGICAL_CELLS:
            raise KordocStructureLimitError(
                "Markdown table size exceeds the safe limit"
            )
        current_rows.append(cells)
        current_ability_rows.append(_split_table_row(raw_line.strip(), preserve_blank_lines=True))
    flush()
    return tables


def _has_any_norm(text: str, terms: tuple[str, ...]) -> bool:
    key = _norm(text)
    return any(_norm(term) in key for term in terms)


def _extract_contextual_ncs_detail_candidates(markdown: str) -> list[str]:
    text = _clean_text(markdown)
    if not text:
        return []

    candidates: list[str] = []
    # Some HWP-to-PDF conversions omit the first-page NCS classification table
    # but retain the institution-specific duty, KSA, and qualification rows.
    # This combination is deliberately narrow: it recovers four review
    # candidates only when the electrical-maintenance, legal-safety, and fire
    # facility evidence all survive together.
    aks_electric_facility_signature = (
        _has_any_norm(text, ("전기기기유지보수",))
        and _has_any_norm(text, ("수변전설비", "수전설비"))
        and _has_any_norm(text, ("전기안전관리자의 직무", "전기안전관리 법령"))
        and _has_any_norm(text, ("소방안전관리",))
        and _has_any_norm(text, ("소화활동설비", "피난설비", "소방시설 점검"))
    )
    if aks_electric_facility_signature:
        candidates.extend(
            [
                "전기기기유지보수",
                "전기설비운영",
                "전기안전관리",
                "소방안전관리",
            ]
        )

    if _has_any_norm(text, ("하수도 시설운영", "하수처리", "물재생센터")) and _has_any_norm(
        text,
        ("채수", "수질검사", "수질실험실", "수질분석", "시설운영"),
    ):
        candidates.append("하수처리시설운영관리")

    if _has_any_norm(text, ("한전KPS 영흥사업처", "영흥사업처")) and _has_any_norm(
        text,
        ("영흥 5호기", "계획예방정비공사"),
    ) and _has_any_norm(
        text,
        ("전기설비 정비", "발전설비"),
    ):
        candidates.append("화력발전설비운영")
    if _has_any_norm(text, ("노후상수관망정비사업소", "노후상수도 정비사업")) and _has_any_norm(
        text,
        ("누수탐사", "상수도 정비", "상수관망"),
    ) and _has_any_norm(
        text,
        ("공사감독", "안전관리", "사업관리"),
    ):
        candidates.append("상수관로시설운영관리")

    if _has_any_norm(text, ("의료보조(보건관리)", "의료보조 보건관리")) and _has_any_norm(
        text,
        ("보건교육", "보건교육 요구도", "교육훈련"),
    ) and _has_any_norm(
        text,
        ("보건관리계획수립평가", "사업장 건강증진", "산업안전보건법", "작업환경측정", "근골격계 질환예방관리"),
    ):
        candidates.extend(["보건교육", "산업보건관리"])

    return candidates


def _ncs_detail_absence_reason(markdown: str) -> str:
    text = _clean_text(markdown)
    key = _norm(text)
    if _row_declares_no_ncs_mapping([text]):
        return "no_ncs_mapping_declared"
    if "세분류" in key and "미개발" in key:
        return "no_ncs_mapping_declared"
    if _has_any_norm(key, ("통번역", "통·번역", "통역", "번역")):
        return "translation_role_without_explicit_ncs_detail"
    if _has_any_norm(key, ("공개채용공고", "채용공고문")) and _has_any_norm(
        key,
        ("입사지원서", "응시원서", "전형절차", "접수기간"),
    ):
        return "recruitment_notice_not_job_description"
    healthcare_role_markers = (
        "간호직",
        "의료기술직",
        "약무직",
        "업무협력직",
        "임상교수",
        "임상병리",
        "영상의학",
        "의료사회복지",
        "의무기록",
    )
    if _has_any_norm(key, ("병원", "의료기관")) and sum(_norm(marker) in key for marker in healthcare_role_markers) >= 3:
        return "multi_role_healthcare_document_without_explicit_ncs_detail"
    has_job_document_markers = _has_any_norm(
        key,
        (
            "직무소개서",
            "직무기술서",
            "직무설명자료",
            "직무수행내용",
            "업무내용",
            "직무요건",
            "필요지식",
            "필요기술",
        ),
    )
    # 기관 자체 업무 목록을 ``능력단위``라고 부르는 문서도 있다. 그 단어
    # 하나만으로는 공식 4단계 NCS 분류나 세분류가 제시된 것으로 보지 않는다.
    # A generic ``분류체계`` column and a footer URL such as www.ncs.go.kr do
    # not assert an NCS four-level classification.
    has_ncs_classification_markers = "세분류" in key or any(
        marker in key
        for marker in ("ncs분류체계", "ncs기반채용직무", "ncs기반직무")
    )
    if has_job_document_markers and not has_ncs_classification_markers:
        return "job_document_without_explicit_ncs_detail"
    return ""


def _block_text(block: Any) -> str:
    if isinstance(block, str):
        return block
    if not isinstance(block, dict):
        return ""
    values: list[str] = []
    for key in ("text", "content", "value", "markdown"):
        value = block.get(key)
        if isinstance(value, str):
            values.append(value)
    for key in ("cells", "rows", "children", "blocks"):
        value = block.get(key)
        if isinstance(value, list):
            values.extend(_block_text(item) for item in value)
    return " ".join(value for value in values if value)


def _evidence(text: str, block: dict[str, Any] | None = None, line: int = 0) -> dict[str, Any]:
    block = block or {}
    page = block.get("pageNumber", block.get("page", 0))
    try:
        page = int(page or 0)
    except (TypeError, ValueError):
        page = 0
    result: dict[str, Any] = {"text": text, "page": page, "source": "kordoc"}
    if block.get("bbox") is not None:
        result["bbox"] = block.get("bbox")
    if line:
        result["line"] = line
    return result


_JOB_FIELD_LABELS = (
    "채용분야",
    "모집분야",
    "직무분야",
    "채용직무",
    "모집직무",
    "지원분야",
)


def _positive_cell_span(cell: Any, *names: str) -> int:
    if not isinstance(cell, dict):
        return 1
    for name in names:
        value = cell.get(name)
        try:
            parsed = int(value)
        except (TypeError, ValueError):
            continue
        if parsed > 0:
            return min(parsed, 100)
    return 1


def _block_table_rows(block: dict[str, Any]) -> list[Any]:
    table = block.get("table") if isinstance(block.get("table"), dict) else block
    rows = table.get("rows")
    if isinstance(rows, list):
        return rows
    cells = table.get("cells")
    if isinstance(cells, list) and (not cells or isinstance(cells[0], (list, tuple))):
        return cells
    return []


def _table_block_box(block: dict[str, Any]) -> tuple[float, float, float, float] | None:
    box = block.get("bbox")
    if not isinstance(box, dict):
        return None
    try:
        values = tuple(float(box[key]) for key in ("x", "y", "width", "height"))
    except (KeyError, TypeError, ValueError):
        return None
    if not all(float("-inf") < value < float("inf") for value in values):
        return None
    return values if values[2] > 0 and values[3] > 0 else None


def _recover_detached_table_detail_records(parsed: dict[str, Any]) -> list[dict[str, Any]]:
    """Reconnect a PDF hierarchy header only with complete spatial evidence.

    PDF table detection may leave the header as several paragraph blocks. The
    source's x order and full-width cells identify the column; catalog names
    are deliberately not used to guess either the column or its values.
    """
    paragraphs = [
        block for block in parsed.get("blocks") or []
        if isinstance(block, dict) and block.get("type") == "paragraph"
        and _table_block_box(block) is not None
    ]
    records: list[dict[str, Any]] = []
    for table_index, block in enumerate(_iter_kordoc_table_blocks(parsed)):
        box = _table_block_box(block)
        rows = _block_table_rows(block)
        table = block.get("table") if isinstance(block.get("table"), dict) else block
        width = table.get("cols")
        if not box or not isinstance(width, int) or not 4 <= width <= 8:
            continue
        # A padded native row supplies actual column positions even when the
        # first/last columns contain rowspan placeholders.
        if not rows or any(not isinstance(row, list) or len(row) != width for row in rows):
            continue
        if any(_positive_cell_span(cell, "colSpan", "colspan") != 1 for row in rows for cell in row):
            continue
        page = block.get("pageNumber", block.get("page", 0))
        if not isinstance(page, int) or page <= 0:
            continue
        x, y, w, h = box
        nearby = []
        for paragraph in paragraphs:
            if paragraph.get("pageNumber", paragraph.get("page", 0)) != page:
                continue
            px, py, pw, _ph = _table_block_box(paragraph)
            if x <= px and px + pw <= x + w + 2 and 0 <= py - (y + h) <= 20:
                nearby.append(paragraph)
        detail_headers = [p for p in nearby if _norm(p.get("text")) == "세분류"]
        if len(detail_headers) == 1:
            header = detail_headers[0]
            header_y = _table_block_box(header)[1]
            aligned = sorted(
                (p for p in nearby if abs(_table_block_box(p)[1] - header_y) <= 2),
                key=lambda p: _table_block_box(p)[0],
            )
            labels = [part.strip() for p in aligned for part in str(p.get("text") or "").split("\t")]
        else:
            detached = _detached_hierarchy_header_table(parsed, block)
            if detached is None:
                continue
            labels, header = detached
        keys = [_norm(label) for label in labels]
        if len(labels) != width or keys.count("세분류") != 1:
            continue
        hierarchy = [re.sub(r"\(.*\)$", "", label).strip() for label in labels]
        if [label for label in hierarchy if label in {"대분류", "중분류", "소분류", "세분류"}] != [
            "대분류", "중분류", "소분류", "세분류",
        ]:
            continue
        column = keys.index("세분류")
        ncs_until = 0
        for row_index, row in enumerate(rows):
            marker = next((cell for cell in row if _norm(_block_text(cell)) == "ncs기준"), None)
            if marker is not None:
                ncs_until = row_index + _positive_cell_span(marker, "rowSpan", "rowspan")
            if row_index >= ncs_until:
                continue
            raw_value = _clean_text(_block_text(row[column]), normalize_nfkc=False)
            if _row_declares_no_ncs_mapping([raw_value]):
                continue
            for value in _expand_composite_detail_candidate(raw_value):
                if not _looks_like_detail_candidate(value):
                    continue
                records.append({
                    "section": "ncs_detail", "text": value, "raw_cell_text": raw_value,
                    "source": "kordoc_detached_table_header", "page": page,
                    "table_index": table_index, "layout": "detached_column_header_value",
                    "label": "세분류", "label_bbox": header["bbox"], "table_bbox": block["bbox"],
                    "value_cell": {"row": row_index, "column": column, "row_span": 1, "column_span": 1},
                })
    return records


def _detached_hierarchy_header_table(
    parsed: dict[str, Any], block: dict[str, Any],
) -> tuple[list[str], dict[str, Any]] | None:
    """Match a complete header row in the immediately adjoining PDF table."""
    box = _table_block_box(block)
    if not box:
        return None
    x, y, w, h = box
    page = block.get("pageNumber", block.get("page", 0))
    pattern = r"구분|대분류|중분류|소분류(?:\([^)]*\))?|세분류|직무정의"
    matches = []
    for header in _iter_kordoc_table_blocks(parsed):
        header_box = _table_block_box(header)
        if not header_box or header.get("pageNumber", header.get("page", 0)) != page:
            continue
        hx, hy, hw, _hh = header_box
        if abs(hx - x) > 3 or abs(hx + hw - x - w) > 3 or not 0 <= hy - y - h <= 20:
            continue
        rows = _block_table_rows(header)
        if not rows or not isinstance(rows[-1], list):
            continue
        text = " ".join(_clean_text(_block_text(cell)) for cell in rows[-1]).strip()
        if re.sub(pattern, "", text).strip():
            continue
        labels = re.findall(pattern, text)
        if labels:
            matches.append((labels, header))
    return matches[0] if len(matches) == 1 else None


def _has_detached_training_header(parsed: dict[str, Any], block: dict[str, Any]) -> bool:
    """Recognize a nearby training header over isolated code/name table rows."""
    box = _table_block_box(block)
    rows = _block_table_rows(block)
    if not box or not rows:
        return False
    # No prose or other kind of table can acquire training context this way.
    if any(
        not isinstance(row, list) or len(row) != 2
        or not re.fullmatch(r"\d{10}(?:_\d{2}v\d+)?", _block_text(row[0]).strip())
        for row in rows
    ):
        return False
    x, y, w, h = box
    page = block.get("pageNumber", block.get("page", 0))
    if not isinstance(page, int) or page <= 0:
        return False
    for header in parsed.get("blocks") or []:
        if not isinstance(header, dict) or header.get("type") != "paragraph":
            continue
        if _norm(header.get("text")) not in {"필요교육", "직무교육과정"}:
            continue
        header_box = _table_block_box(header)
        if not header_box or header.get("pageNumber", header.get("page", 0)) != page:
            continue
        hx, hy, hw, _hh = header_box
        if x <= hx and hx + hw <= x + w and 0 <= hy - (y + h) <= 40:
            return True
    return False


def _reconcile_ksa_detail_columns(
    parsed: dict[str, Any], markdown: str, candidates: list[str],
) -> list[str]:
    """Suppress split KSA-column fragments corroborated by another declaration.

    Adjacent cells may be fragments of one vertically wrapped detail name.
    Rejoining is allowed only when a different source declaration supplies the
    complete spelling. An independently declared fragment remains a candidate.
    """
    blocks = _iter_kordoc_table_blocks(parsed)
    if not re.search(r"(?:지식|기술|태도)\s*명", markdown) and not any(
        _is_ksa_column_heading(_block_text(cell))
        for block in blocks for row in _block_table_rows(block)
        for cell in (row if isinstance(row, list) else row.get("cells", []) if isinstance(row, dict) else [])
    ):
        return candidates
    grids = [_block_table_position_grid(block) for block in blocks]
    grids.extend(
        _html_table_position_grid(table)
        for table in re.findall(r"<table[^>]*>(.*?)</table>", markdown, re.I | re.S)
    )
    grids.extend(_markdown_table_position_grids(markdown))
    sequences: list[list[str]] = []
    independent: set[str] = set()
    for grid in grids:
        for row in grid:
            origins = _origin_cells(row)
            is_ksa = any(_is_ksa_column_heading(cell.get("text")) for cell in origins)
            for label in origins:
                if _section_for_label(str(label.get("text") or "")) != "ncs_detail":
                    continue
                values, layout = _table_value_cells_for_label(grid, label, section="ncs_detail")
                texts = [str(cell.get("text") or "").strip() for cell in values]
                if is_ksa and layout == "column_header_value":
                    sequences.append(texts)
                elif not is_ksa:
                    independent.update(
                        _norm(value) for text in texts for value in _expand_composite_detail_candidate(text)
                        if _looks_like_detail_candidate(value)
                    )
    if not sequences:
        return candidates
    for line in markdown.splitlines():
        value = _inline_ncs_detail_value(line)
        if value:
            independent.update(_norm(part) for part in _expand_composite_detail_candidate(value))
    fragments: set[str] = set()
    additions: list[str] = []
    for texts in sequences:
        index = 0
        while index < len(texts):
            if index + 1 < len(texts) and _norm(texts[index] + texts[index + 1]) in independent:
                fragments.update({_norm(texts[index]), _norm(texts[index + 1])} - independent)
                index += 2
            else:
                additions.extend(_expand_composite_detail_candidate(texts[index]))
                index += 1
    return _dedup_detail_candidates([
        value for value in [*candidates, *additions] if _norm(value) not in fragments
    ])


def _block_table_position_grid(block: dict[str, Any]) -> list[list[dict[str, Any]]]:
    """Expand one Kordoc table block while retaining physical cell origins."""

    rows: list[list[dict[str, Any]]] = []
    carry: dict[int, tuple[dict[str, Any], int]] = {}
    for row_index, raw_row in enumerate(_block_table_rows(block)):
        row_cells = (
            raw_row
            if isinstance(raw_row, (list, tuple))
            else raw_row.get("cells", [])
            if isinstance(raw_row, dict)
            else []
        )
        logical: dict[int, dict[str, Any]] = {}
        next_carry: dict[int, tuple[dict[str, Any], int]] = {}
        for column, (origin, remaining) in carry.items():
            logical[column] = {
                **origin,
                "row": row_index,
                "column": column,
                "carried": True,
            }
            if remaining > 1:
                next_carry[column] = (origin, remaining - 1)

        # Kordoc sometimes emits empty placeholder cells for columns already
        # occupied by a rowspan. Consuming those placeholders again shifts all
        # real values to the right (including NCS hierarchy values). Skip only
        # the exact leading run covered by contiguous carried columns; genuine
        # blank cells elsewhere keep their physical position.
        carried_prefix = 0
        while carried_prefix in logical:
            carried_prefix += 1
        placeholder_count = 0
        for raw_cell in row_cells[:carried_prefix]:
            if (
                _clean_text(_block_text(raw_cell), normalize_nfkc=False)
                or _positive_cell_span(
                    raw_cell,
                    "colSpan",
                    "colspan",
                    "columnSpan",
                    "column_span",
                )
                != 1
                or _positive_cell_span(
                    raw_cell,
                    "rowSpan",
                    "rowspan",
                    "row_span",
                )
                != 1
            ):
                break
            placeholder_count += 1
        previous_width = len(rows[-1]) if rows else 0
        remaining_width = sum(
            _positive_cell_span(
                raw_cell,
                "colSpan",
                "colspan",
                "columnSpan",
                "column_span",
            )
            for raw_cell in row_cells[placeholder_count:]
        )
        if (
            placeholder_count != carried_prefix
            or not previous_width
            or len(logical) + remaining_width != previous_width
        ):
            placeholder_count = 0

        column = 0
        for source_column, raw_cell in enumerate(
            row_cells[placeholder_count:], start=placeholder_count
        ):
            while column in logical:
                column += 1
            text = _clean_text(_block_text(raw_cell), normalize_nfkc=False)
            colspan = _positive_cell_span(
                raw_cell,
                "colSpan",
                "colspan",
                "columnSpan",
                "column_span",
            )
            rowspan = _positive_cell_span(
                raw_cell,
                "rowSpan",
                "rowspan",
                "row_span",
            )
            origin = {
                "text": text,
                "ability_text": _clean_text(
                    _block_text(raw_cell), normalize_nfkc=False, preserve_blank_lines=True,
                ),
                "origin_row": row_index,
                "origin_column": column,
                "source_column": source_column,
                "row_span": rowspan,
                "column_span": colspan,
            }
            if isinstance(raw_cell, dict) and raw_cell.get("bbox") is not None:
                origin["bbox"] = raw_cell.get("bbox")
            for offset in range(colspan):
                target = column + offset
                logical[target] = {
                    **origin,
                    "row": row_index,
                    "column": target,
                    "carried": offset > 0,
                }
                if rowspan > 1:
                    next_carry[target] = (origin, rowspan - 1)
            column += colspan
        carry = next_carry
        if logical:
            width = max(logical) + 1
            rows.append(
                [
                    logical.get(
                        index,
                        {
                            "text": "",
                            "row": row_index,
                            "column": index,
                            "origin_row": row_index,
                            "origin_column": index,
                            "source_column": index,
                            "row_span": 1,
                            "column_span": 1,
                            "carried": False,
                        },
                    )
                    for index in range(width)
                ]
            )
    return rows


def _origin_cells(row: list[dict[str, Any]]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    seen: set[tuple[int, int]] = set()
    for cell in row:
        key = (int(cell.get("origin_row") or 0), int(cell.get("origin_column") or 0))
        if key in seen or not str(cell.get("text") or "").strip():
            continue
        seen.add(key)
        output.append(cell)
    return sorted(output, key=lambda item: int(item.get("origin_column") or 0))


def _table_value_cells_for_label(
    grid: list[list[dict[str, Any]]],
    label: dict[str, Any],
    *,
    section: str,
) -> tuple[list[dict[str, Any]], str]:
    """Resolve value cells for a row label or a column header.

    Same-row cells take precedence.  If the row contains only field headers,
    the first data row below the label's logical column is used.  This keeps
    extraction deterministic and prevents a column header from swallowing all
    later roles in a long table.
    """

    row_index = int(label.get("origin_row") or 0)
    start = int(label.get("origin_column") or 0)
    span = max(1, int(label.get("column_span") or 1))
    label_key = _norm(str(label.get("text") or ""))
    if section == "ncs_detail" and "소분류" in label_key and "세분류" in label_key:
        # A combined hierarchy header spans 대/중/소/세분류.  Only its final
        # logical column is the 세분류 coordinate.
        start = start + span - 1
        span = 1
    end = start + span

    same_row: list[dict[str, Any]] = []
    if 0 <= row_index < len(grid):
        origins = _origin_cells(grid[row_index])
        next_label_column = min(
            (
                int(cell.get("origin_column") or 0)
                for cell in origins
                if int(cell.get("origin_column") or 0) >= end
                and _section_for_label(str(cell.get("text") or ""))
            ),
            default=10_000,
        )
        for cell in origins:
            column = int(cell.get("origin_column") or 0)
            text = str(cell.get("text") or "").strip()
            if column < end or column >= next_label_column or not text:
                continue
            if _section_for_label(text):
                continue
            if section == "ncs_detail" and (
                _is_ksa_column_heading(text) or _norm(text) == "ncs참고"
            ):
                continue
            same_row.append(cell)
    if same_row:
        if section == "job_fields":
            return same_row[:1], "row_label_value"
        return same_row, "row_label_value"

    downward: list[dict[str, Any]] = []
    downward_seen: set[tuple[int, int]] = set()
    for target_row in range(row_index + 1, len(grid)):
        row = grid[target_row]
        overlapping: dict[tuple[int, int], dict[str, Any]] = {}
        saw_new_label = False
        for logical_column in range(start, end):
            if logical_column >= len(row):
                continue
            cell = row[logical_column]
            text = str(cell.get("text") or "").strip()
            if not text:
                continue
            origin_column = int(cell.get("origin_column") or 0)
            if origin_column < start or origin_column >= end:
                # A wide value belonging to an earlier row label can overlap a
                # later column header after colspan expansion.  Physical
                # overlap alone is not evidence that the value belongs to the
                # later header; only values whose origin starts inside the
                # header's logical span are safe to bind automatically.
                continue
            cell_section = _section_for_label(text)
            if cell_section:
                saw_new_label = True
                continue
            key = (int(cell.get("origin_row") or 0), int(cell.get("origin_column") or 0))
            overlapping[key] = cell
        if saw_new_label:
            break
        for key, cell in overlapping.items():
            if key in downward_seen:
                continue
            downward_seen.add(key)
            downward.append(cell)
    if downward:
        return downward, "column_header_value"
    return [], "unresolved"


def _table_label_records(
    grid: list[list[dict[str, Any]]],
    *,
    table_index: int,
    page: int,
    source: str,
    bbox: Any = None,
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    declared_details: list[str] = []
    declared_detail_keys: set[str] = set()
    for candidate_row in grid:
        for candidate_label in _origin_cells(candidate_row):
            candidate_label_text = str(candidate_label.get("text") or "").strip()
            if _section_for_label(candidate_label_text) != "ncs_detail":
                continue
            candidate_cells, _ = _table_value_cells_for_label(
                grid,
                candidate_label,
                section="ncs_detail",
            )
            for candidate_cell in candidate_cells:
                for candidate in _expand_composite_detail_candidate(
                    str(candidate_cell.get("text") or "").strip()
                ):
                    candidate_key = _scope_label_key(candidate)
                    if (
                        candidate_key
                        and _looks_like_detail_candidate(candidate)
                        and candidate_key not in declared_detail_keys
                    ):
                        declared_detail_keys.add(candidate_key)
                        declared_details.append(candidate)
    for row in grid:
        for label in _origin_cells(row):
            label_text = str(label.get("text") or "").strip()
            section = _section_for_label(label_text)
            job_field_label = _norm(label_text) in {_norm(alias) for alias in _JOB_FIELD_LABELS}
            if not section and not job_field_label:
                continue
            values, layout = _table_value_cells_for_label(
                grid,
                label,
                section=section or "job_fields",
            )
            for value_cell in values:
                # Only ability lists need the uncollapsed paragraph boundaries.
                # Other sections retain their established text and evidence.
                value_key = "ability_text" if section == "ability_units" else "text"
                raw_value = str(value_cell.get(value_key, value_cell.get("text")) or "").strip()
                if not raw_value:
                    continue
                if section == "ncs_detail":
                    values_to_add = [
                        expanded
                        for expanded in _expand_composite_detail_candidate(raw_value)
                        if _looks_like_detail_candidate(expanded)
                    ]
                elif section == "ability_units":
                    ability_entries = _split_ability_unit_entries(
                        raw_value,
                        declared_details=declared_details,
                    )
                    values_to_add = [entry["text"] for entry in ability_entries]
                elif job_field_label:
                    values_to_add = [raw_value]
                else:
                    values_to_add = _split_items(raw_value, normalize_nfkc=section != "ncs_detail")
                for value_index, value in enumerate(values_to_add):
                    value_row = int(value_cell.get("origin_row") or 0)
                    row_context_cells = []
                    if 0 <= value_row < len(grid):
                        row_context_cells = [
                            {
                                "text": str(cell.get("text") or "").strip(),
                                "column": int(cell.get("origin_column") or 0),
                                "row_span": max(1, int(cell.get("row_span") or 1)),
                                "column_span": max(1, int(cell.get("column_span") or 1)),
                            }
                            for cell in _origin_cells(grid[value_row])
                            if str(cell.get("text") or "").strip()
                        ]
                    record = {
                        "section": section or "job_fields",
                        "text": value,
                        "raw_cell_text": raw_value,
                        "source": source,
                        "page": page,
                        "table_index": table_index,
                        "layout": layout,
                        "label": label_text,
                        "label_cell": {
                            "row": int(label.get("origin_row") or 0),
                            "column": int(label.get("origin_column") or 0),
                            "row_span": max(1, int(label.get("row_span") or 1)),
                            "column_span": max(1, int(label.get("column_span") or 1)),
                        },
                        "value_cell": {
                            "row": int(value_cell.get("origin_row") or 0),
                            "column": int(value_cell.get("origin_column") or 0),
                            "row_span": max(1, int(value_cell.get("row_span") or 1)),
                            "column_span": max(1, int(value_cell.get("column_span") or 1)),
                        },
                        "row_context_cells": row_context_cells,
                    }
                    if section == "ability_units" and value_index < len(ability_entries):
                        detail_hint = str(ability_entries[value_index].get("detail_hint") or "").strip()
                        if detail_hint:
                            record["embedded_ncs_detail"] = detail_hint
                        ordinal = str(ability_entries[value_index].get("ordinal") or "").strip()
                        if ordinal:
                            record["ability_unit_ordinal"] = ordinal
                    value_bbox = value_cell.get("bbox")
                    if value_bbox is not None:
                        record["bbox"] = value_bbox
                    elif bbox is not None:
                        record["table_bbox"] = bbox
                    records.append(record)
    return records


def _table_has_ncs_hierarchy_context(grid: list[list[dict[str, Any]]]) -> bool:
    """Return whether a table explicitly declares an NCS hierarchy."""

    # Do not treat a standalone ``NCS 세분류명`` column as a hierarchy table.
    # The source must explicitly mark the table as a classification system.
    marker_keys = {"분류체계", "ncs분류체계"}
    for row in grid:
        for cell in _origin_cells(row):
            text = unicodedata.normalize("NFKC", str(cell.get("text") or ""))
            key = re.sub(r"\s+", "", text).casefold()
            if key in marker_keys:
                return True
    return False


def _promote_explicit_positioned_detail_candidates(
    grid: list[list[dict[str, Any]]],
    records: list[dict[str, Any]],
    valid_detail_candidates: list[str] | None,
) -> None:
    """Promote only exact official values bound to an explicit detail header.

    Positional table extraction is intentionally not a general NCS-detail
    detector.  This narrow exception covers a lossless table grid whose
    explicit ``세분류``/``NCS 세분류`` header points at a current official
    detail value and whose table also declares an NCS hierarchy.
    """

    if valid_detail_candidates is None or not _table_has_ncs_hierarchy_context(grid):
        return
    official_keys = _official_ncs_detail_name_keys()
    known_keys = {_norm(value) for value in valid_detail_candidates if _norm(value)}
    blocked_reasons = {
        "blank_or_dash_detail_cell",
        "declared_no_mapping",
        "undeveloped_ncs_value",
        "classification_label_not_value",
        "value_too_long",
        "duty_text_not_detail",
        "bullet_or_note_text",
    }
    for record in records:
        if record.get("section") != "ncs_detail":
            continue
        label_cell = record.get("label_cell") if isinstance(record.get("label_cell"), dict) else {}
        value_cell = record.get("value_cell") if isinstance(record.get("value_cell"), dict) else {}
        label_row = int(label_cell.get("row") or 0)
        value_row = int(value_cell.get("row") or 0)
        if (
            record.get("layout") == "row_label_value" and value_row != label_row
        ) or (
            record.get("layout") == "column_header_value" and value_row <= label_row
        ):
            # A rowspan/colspan value carried into a label row is not a fresh
            # same-row value, nor is it a fresh detail cell below a column
            # header.
            continue
        row_values = [
            str(cell.get("text") or "").strip()
            for cell in record.get("row_context_cells") or []
            if isinstance(cell, dict)
        ]
        if _row_declares_no_ncs_mapping(row_values) or any(
            _is_detail_value_stop_label(value)
            or (
                _section_for_label(value) is not None
                and _section_for_label(value) != "ncs_detail"
            )
            for value in row_values
        ):
            continue
        candidate = _clean_detail_candidate_text(str(record.get("text") or ""))
        key = _norm(candidate)
        if (
            not key
            or key in known_keys
            or _is_detail_value_stop_label(candidate)
            or _detail_candidate_filter_reason(candidate) in blocked_reasons
            or key not in official_keys
        ):
            continue
        valid_detail_candidates.append(candidate)
        known_keys.add(key)


def _scope_positioned_records(records: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    job_fields = [record for record in records if record.get("section") == "job_fields"]
    details = [record for record in records if record.get("section") == "ncs_detail"]
    ability_units = [record for record in records if record.get("section") == "ability_units"]
    job_fields.sort(key=lambda item: int((item.get("value_cell") or {}).get("row") or 0))
    details.sort(key=lambda item: int((item.get("value_cell") or {}).get("row") or 0))

    def columns_overlap(left: dict[str, Any], right: dict[str, Any]) -> bool:
        left_cell = left.get("value_cell") if isinstance(left.get("value_cell"), dict) else {}
        right_cell = right.get("value_cell") if isinstance(right.get("value_cell"), dict) else {}
        left_start = int(left_cell.get("column") or 0)
        right_start = int(right_cell.get("column") or 0)
        left_end = left_start + max(1, int(left_cell.get("column_span") or 1))
        right_end = right_start + max(1, int(right_cell.get("column_span") or 1))
        return left_start < right_end and right_start < left_end

    for record in records:
        if record.get("section") in {"job_fields", "ncs_detail"}:
            continue
        value_row = int((record.get("value_cell") or {}).get("row") or 0)
        prior_roles = [
            item
            for item in job_fields
            if int((item.get("value_cell") or {}).get("row") or 0) <= value_row
        ]
        active_role = prior_roles[-1] if prior_roles else None
        if active_role:
            role_start = int((active_role.get("value_cell") or {}).get("row") or 0)
            later_role_rows = [
                int((item.get("value_cell") or {}).get("row") or 0)
                for item in job_fields
                if int((item.get("value_cell") or {}).get("row") or 0) > role_start
            ]
            role_end = min(later_role_rows) if later_role_rows else 10_000
            scoped_details = [
                item
                for item in details
                if role_start
                <= int((item.get("value_cell") or {}).get("row") or 0)
                < role_end
            ]
            scoped_roles = [str(active_role.get("text") or "").strip()]
        else:
            scoped_details = details
            scoped_roles = []
        # Horizontal matrices bind cells by their physical row, while the
        # common vertical NCS template binds each value column to the detail
        # heading above it. Prefer the same row when available, then narrow by
        # overlapping logical columns. A spanning cell that overlaps several
        # detail columns deliberately remains multi-detail/review-required.
        same_row_details = [
            item
            for item in scoped_details
            if int((item.get("value_cell") or {}).get("row") or 0) == value_row
        ]
        coordinate_candidates = same_row_details or scoped_details
        column_details = [
            item for item in coordinate_candidates if columns_overlap(record, item)
        ]
        if column_details:
            scoped_details = column_details
        elif same_row_details:
            scoped_details = same_row_details
        embedded_detail = str(record.get("embedded_ncs_detail") or "").strip()
        if embedded_detail:
            matched_names, match_source = _exact_detail_hint_matches(
                embedded_detail,
                [str(item.get("text") or "").strip() for item in details],
            )
            matched_keys = {_scope_label_key(name) for name in matched_names}
            embedded_matches = [
                item
                for item in details
                if _scope_label_key(item.get("text")) in matched_keys
            ]
            if embedded_matches:
                scoped_details = embedded_matches
                record["embedded_scope_source"] = match_source
        detail_names: list[str] = []
        for item in scoped_details:
            value = str(item.get("text") or "").strip()
            if value and _norm(value) not in {_norm(existing) for existing in detail_names}:
                detail_names.append(value)
        status = "single_detail" if len(detail_names) == 1 else "multi_detail" if detail_names else "unscoped"
        record["scope"] = {
            "job_fields": scoped_roles,
            "ncs_details": detail_names,
            "status": status,
            "review_required": status != "single_detail",
        }
        record["header_path"] = [
            *scoped_roles,
            *detail_names,
            str(record.get("label") or "").strip(),
        ]

    def unique_text(items: list[dict[str, Any]]) -> list[str]:
        output: list[str] = []
        seen: set[str] = set()
        for item in items:
            value = str(item.get("text") or "").strip()
            key = _norm(value)
            if value and key and key not in seen:
                seen.add(key)
                output.append(value)
        return output

    detail_names = unique_text(details)
    table_scope = {
        "job_fields": unique_text(job_fields),
        "ncs_details": detail_names,
        "ability_units": unique_text(ability_units),
        "status": "single_detail" if len(detail_names) == 1 else "multi_detail" if detail_names else "unscoped",
        "review_required": len(detail_names) != 1,
    }
    return records, table_scope


def _iter_kordoc_table_blocks(parsed: dict[str, Any]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []

    def visit(value: Any) -> None:
        if isinstance(value, list):
            for item in value:
                visit(item)
            return
        if not isinstance(value, dict):
            return
        if str(value.get("type") or "").casefold() == "table":
            output.append(value)
            return
        for key in ("children", "blocks"):
            visit(value.get(key))

    visit(parsed.get("blocks") or [])
    return output


def _exact_detail_from_job_unit_hierarchy(value: Any) -> str:
    """Return the literal leaf from an explicit four-level 직무단위 path."""

    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    text = re.sub(r"^[\s\-*•○●□■▪▫◦ㅇ\uf000-\uf8ff]+", "", text)
    parts = [
        part.strip()
        for part in re.split(r"\s+(?:[-–—>＞])\s+", text)
        if part.strip()
    ]
    if len(parts) != 4 or any(len(part) > 50 for part in parts):
        return ""
    hierarchy_key = tuple(_norm(part) for part in parts[:3])
    if hierarchy_key not in _official_ncs_sclass_hierarchy_keys():
        return ""
    leaf = _clean_detail_candidate_text(parts[-1])
    return leaf if _looks_like_detail_candidate(leaf) else ""


def _leading_parenthetical(value: str) -> tuple[str, str]:
    """Return a balanced leading ``(detail)`` label and the remaining text."""

    text = re.sub(r"^(?:[-*•○●□■▪▫◦ㅇ¡]+\s*)+", "", str(value or "")).strip()
    if not text.startswith("("):
        return "", text
    depth = 0
    for index, char in enumerate(text):
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return text[1:index].strip(), text[index + 1 :].strip()
    return "", text


def _legacy_split_numbered_ability_units_initial(
    value: str,
) -> list[dict[str, str]]:
    text = str(value or "").strip(" ,;；")
    if not text:
        return []
    marker = re.compile(
        r"(?<!\d)(?P<number>\d{1,2})\s*(?:[.)．:]\s*|\s+(?=[A-Za-z가-힣]))"
    )
    matches = list(marker.finditer(text))
    if not matches:
        # A short, unnumbered ability-unit cell commonly uses commas as cell
        # separators. Do not split long prose because clinical/institutional
        # descriptions also contain commas but are not official unit names.
        # Commas inside a balanced parenthetical example list are content, not
        # unit boundaries (for example ``사무용 프로그램(엑셀, 한글,
        # 파워포인트 등) 활용``).
        comma_parts: list[str] = []
        start = 0
        depth = 0
        for index, char in enumerate(text):
            if char in "([{（［｛":
                depth += 1
            elif char in ")]}）］｝" and depth:
                depth -= 1
            elif char == "," and depth == 0:
                comma_parts.append(text[start:index].strip(" ,;；"))
                start = index + 1
        comma_parts.append(text[start:].strip(" ,;；"))
        if (
            len(comma_parts) > 1
            and len(text) <= 240
            and all(part and len(part) <= 80 for part in comma_parts)
        ):
            return [{"text": part, "ordinal": ""} for part in comma_parts]
        return [{"text": text, "ordinal": ""}]

    output: list[dict[str, str]] = []
    prefix = text[: matches[0].start()].strip(" ,;；")
    if prefix and len(prefix) <= 80:
        output.append({"text": prefix, "ordinal": ""})
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        item = text[match.end() : end].strip(" ,;；")
        if item:
            ordinal = str(match.group("number") or "").zfill(2)
            # A source occasionally appends an institution-specific unit after
            # an official numbered unit in the same cell. Split this only when
            # the full string is not official, the first top-level comma part
            # is normalized-exact official, and the second part has an explicit
            # parenthetical definition. This preserves legitimate comma-bearing
            # unit names such as ``채혈,접수 업무``.
            comma_parts: list[str] = []
            start = 0
            depth = 0
            for char_index, char in enumerate(item):
                if char in "([{（［｛":
                    depth += 1
                elif char in ")]}）］｝" and depth:
                    depth -= 1
                elif char == "," and depth == 0:
                    comma_parts.append(item[start:char_index].strip(" ,;；"))
                    start = char_index + 1
            comma_parts.append(item[start:].strip(" ,;；"))
            official_unit_keys = _official_ncs_unit_name_keys()
            split_custom_pair = (
                len(comma_parts) == 2
                and _norm(item) not in official_unit_keys
                and _norm(comma_parts[0]) in official_unit_keys
                and len(comma_parts[1]) <= 100
                and re.fullmatch(r".+?\([^()]+\)", comma_parts[1]) is not None
            )
            if split_custom_pair:
                output.append({"text": comma_parts[0], "ordinal": ordinal})
                output.append({"text": comma_parts[1], "ordinal": ""})
            else:
                output.append({"text": item, "ordinal": ordinal})
    return output


def _legacy_split_ability_unit_entries_initial(value: str) -> list[dict[str, str]]:
    """Split grouped real-world ``요구능력단위`` cells with detail scope."""

    text = _clean_text(value, normalize_nfkc=False)
    if not text:
        return []
    # Kordoc preserves a visual line break between a ten-digit unit code and
    # its name in many HWP tables. Join only that syntax-proven pair before
    # newline chunking so the code is stripped together with its label instead
    # of becoming a spurious standalone ability item.
    text = re.sub(
        r"(?<!\d)(\d{10}(?:_[0-9A-Za-z]+)?\s*[.．:：]?)\s*\n+\s*(?=[A-Za-z가-힣])",
        r"\1 ",
        text,
    )
    numbered_markers = re.findall(
        r"(?<!\d)\d{1,2}\s*(?:[.)：:．]\s*|\s+(?=[A-Za-z가-힣]))",
        text,
    )
    if len(numbered_markers) >= 2:
        # PDF/HWP layout wraps can split a single official unit in the middle
        # of a word (``음청\n류 조리``). Numbered cells already have reliable
        # item boundaries, so preserve the newline as whitespace and let the
        # ordinal splitter decide. Parenthetical detail switches and bullet
        # markers remain explicit split points below.
        text = re.sub(r"\s*\n+\s*", " ", text)
    chunks = re.split(
        r"\n+|[;；]+|(?=\s*[•○●□■▪▫◦ㅇ¡]\s*(?:\(|\d{1,2}\s*[.)．:]))|(?=\s+\([^\n]{1,80}\)\s*\d{1,2}(?:[.)．:]|\s))",
        text,
    )
    output: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    active_detail = ""
    for chunk in chunks:
        chunk = re.sub(r"^(?:[-*•○●□■▪▫◦ㅇ¡]+\s*)+", "", chunk).strip()
        if not chunk:
            continue
        detail_hint, body = _leading_parenthetical(chunk)
        if detail_hint:
            active_detail = detail_hint
            chunk = body
        for numbered_item in _split_numbered_ability_units(chunk):
            raw_item = str(numbered_item.get("text") or "")
            item = re.sub(r"^(?:[-*•○●□■▪▫◦ㅇ¡]+\s*)+", "", raw_item).strip(" ,;；")
            item = re.sub(r"(?:\s*[-*•○●□■▪▫◦¡])+\s*$", "", item).strip()
            item = _strip_full_ncs_code_prefix(item)
            if not item or item in {"-", "해당없음", "없음", "미개발"}:
                continue
            key = (_norm(active_detail), _norm(item))
            if key in seen:
                continue
            seen.add(key)
            output.append(
                {
                    "text": item,
                    "detail_hint": active_detail,
                    "ordinal": str(numbered_item.get("ordinal") or ""),
                }
            )
    return output


def _deferred_table_grid_signature(grid: list[list[dict[str, Any]]]) -> str:
    return _table_grid_signature(grid)


# Legacy runtime overrides retained temporarily for source-history review. The
# production path uses the canonical helpers defined above.
def _legacy_table_value_cells_for_label(
    grid: list[list[dict[str, Any]]],
    label: dict[str, Any],
    *,
    section: str,
) -> tuple[list[dict[str, Any]], str]:
    row_index = int(label.get("origin_row") or 0)
    start = int(label.get("origin_column") or 0)
    span = max(1, int(label.get("column_span") or 1))
    label_key = _norm(str(label.get("text") or ""))
    if (
        section == "ncs_detail"
        and span > 1
        and "?뚮텇瑜?" in label_key
        and "?몃텇瑜?" in label_key
    ):
        start = start + span - 1
        span = 1
    end = start + span

    same_row: list[dict[str, Any]] = []
    if 0 <= row_index < len(grid):
        origins = _origin_cells(grid[row_index])
        next_label_column = min(
            (
                int(cell.get("origin_column") or 0)
                for cell in origins
                if int(cell.get("origin_column") or 0) >= end
                and _section_for_label(str(cell.get("text") or ""))
            ),
            default=10_000,
        )
        for cell in origins:
            column = int(cell.get("origin_column") or 0)
            text = str(cell.get("text") or "").strip()
            if column < end or column >= next_label_column or not text:
                continue
            if _section_for_label(text):
                continue
            same_row.append(cell)
    if same_row:
        return same_row, "row_label_value"

    downward: list[dict[str, Any]] = []
    downward_seen: set[tuple[int, int]] = set()
    for target_row in range(row_index + 1, len(grid)):
        row = grid[target_row]
        overlapping: dict[tuple[int, int], dict[str, Any]] = {}
        saw_new_label = False
        for logical_column in range(start, end):
            if logical_column >= len(row):
                continue
            cell = row[logical_column]
            text = str(cell.get("text") or "").strip()
            if not text:
                continue
            origin_column = int(cell.get("origin_column") or 0)
            if origin_column < start or origin_column >= end:
                continue
            cell_section = _section_for_label(text)
            if cell_section:
                saw_new_label = True
                continue
            key = (
                int(cell.get("origin_row") or 0),
                int(cell.get("origin_column") or 0),
            )
            overlapping[key] = cell
        if saw_new_label:
            break
        for key, cell in overlapping.items():
            if key in downward_seen:
                continue
            downward_seen.add(key)
            downward.append(cell)
    if downward:
        return downward, "column_header_value"
    return [], "unresolved"


def _legacy_split_numbered_item_by_safe_commas_override(
    text: str,
    *,
    ordinal: str,
) -> list[dict[str, str]]:
    parts = _split_top_level_commas(text)
    if len(parts) <= 1:
        return [{"text": text, "ordinal": ordinal}]
    if len(parts) > 4 or any(len(part) > 120 for part in parts):
        return [{"text": text, "ordinal": ordinal}]
    official_keys = _official_ncs_unit_name_keys()
    first_is_exact = _norm(parts[0]) in official_keys
    all_exact = all(_norm(part) in official_keys for part in parts)
    qualified_tail = all("(" in part and ")" in part for part in parts[1:])
    if all_exact:
        return [{"text": part, "ordinal": ordinal} for part in parts]
    if first_is_exact and qualified_tail:
        return [{"text": parts[0], "ordinal": ordinal}] + [
            {"text": part, "ordinal": ""} for part in parts[1:]
        ]
    return [{"text": text, "ordinal": ordinal}]


def _legacy_split_numbered_ability_units_override(
    value: str,
) -> list[dict[str, str]]:
    text = str(value or "").strip(" ,;")
    if not text:
        return []
    marker = re.compile(
        r"(?<!\d)(?P<number>\d{1,2})\s*(?:[.)]\s*|\s+(?=[A-Za-z가-힣]))"
    )
    matches = list(marker.finditer(text))
    if not matches:
        comma_parts = _split_top_level_commas(text)
        if (
            len(comma_parts) > 1
            and len(text) <= 240
            and all(part and len(part) <= 80 for part in comma_parts)
        ):
            return [{"text": part, "ordinal": ""} for part in comma_parts]
        return [{"text": text, "ordinal": ""}]

    output: list[dict[str, str]] = []
    prefix = text[: matches[0].start()].strip(" ,;")
    if prefix and len(prefix) <= 80:
        output.append({"text": prefix, "ordinal": ""})
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        item = text[match.end() : end].strip(" ,;")
        if not item:
            continue
        ordinal = str(match.group("number") or "").zfill(2)
        output.extend(_split_numbered_item_by_safe_commas(item, ordinal=ordinal))
    return output


def _legacy_split_ability_unit_entries(value: str) -> list[dict[str, str]]:
    text = _clean_text(value, normalize_nfkc=False)
    if not text:
        return []
    text = re.sub(
        r"(?<!\d)(\d{10}(?:_[0-9A-Za-z]+)?\s*[.)])\s*\n+\s*(?=[A-Za-z가-힣])",
        r"\1 ",
        text,
    )
    numbered_markers = re.findall(
        r"(?<!\d)\d{1,2}\s*(?:[.)]\s*|\s+(?=[A-Za-z가-힣]))",
        text,
    )
    if len(numbered_markers) >= 2:
        text = re.sub(r"\s*\n+\s*", " ", text)
    bullet_class = re.escape(_BULLET_CHARS)
    generic_bullet_split = len(re.findall(rf"[{bullet_class}]", text)) >= 2
    bullet_pattern = (
        rf"(?=\s*[{bullet_class}]\s*(?:\(|\d{{1,2}}\s*[.)]|[A-Za-z가-힣]))"
        if generic_bullet_split
        else rf"(?=\s*[{bullet_class}]\s*(?:\(|\d{{1,2}}\s*[.)]))"
    )
    chunks = re.split(
        rf"\n+|[;；]+|{bullet_pattern}|(?=\s+\([^\n]{{1,80}}\)\s*\d{{1,2}}(?:[.)]|\s))",
        text,
    )
    output: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    active_detail = ""
    for chunk in chunks:
        chunk = re.sub(
            rf"^(?:[-*{re.escape(_BULLET_CHARS)}]+\s*)+",
            "",
            chunk,
        ).strip()
        if not chunk:
            continue
        detail_hint, body = _leading_parenthetical(chunk)
        if detail_hint:
            active_detail = detail_hint
            chunk = body
        for numbered_item in _split_numbered_ability_units(chunk):
            raw_item = str(numbered_item.get("text") or "")
            item = re.sub(
                rf"^(?:[-*{re.escape(_BULLET_CHARS)}]+\s*)+",
                "",
                raw_item,
            ).strip(" ,;")
            item = re.sub(
                rf"(?:\s*[-*{re.escape(_BULLET_CHARS)}])+\s*$",
                "",
                item,
            ).strip()
            item = _strip_full_ncs_code_prefix(item)
            if not item or item in {"-", "?대떦?놁쓬", "?놁쓬", "誘멸컻諛?"}:
                continue
            ordinal = str(numbered_item.get("ordinal") or "").strip()
            key = (_norm(active_detail), _norm(item))
            if key in seen:
                continue
            seen.add(key)
            output.append(
                {
                    "text": item,
                    "detail_hint": active_detail,
                    "ordinal": ordinal,
                }
            )
    return output


def _legacy_scope_positioned_records(
    records: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    job_fields = [record for record in records if record.get("section") == "job_fields"]
    details = [record for record in records if record.get("section") == "ncs_detail"]
    ability_units = [record for record in records if record.get("section") == "ability_units"]
    job_fields.sort(key=lambda item: int((item.get("value_cell") or {}).get("row") or 0))
    details.sort(key=lambda item: int((item.get("value_cell") or {}).get("row") or 0))

    def columns_overlap(left: dict[str, Any], right: dict[str, Any]) -> bool:
        left_cell = left.get("value_cell") if isinstance(left.get("value_cell"), dict) else {}
        right_cell = right.get("value_cell") if isinstance(right.get("value_cell"), dict) else {}
        left_start = int(left_cell.get("column") or 0)
        right_start = int(right_cell.get("column") or 0)
        left_end = left_start + max(1, int(left_cell.get("column_span") or 1))
        right_end = right_start + max(1, int(right_cell.get("column_span") or 1))
        return left_start < right_end and right_start < left_end

    for record in records:
        if record.get("section") in {"job_fields", "ncs_detail"}:
            continue
        value_row = int((record.get("value_cell") or {}).get("row") or 0)
        prior_roles = [
            item
            for item in job_fields
            if int((item.get("value_cell") or {}).get("row") or 0) <= value_row
        ]
        active_role = prior_roles[-1] if prior_roles else None
        if active_role:
            role_start = int((active_role.get("value_cell") or {}).get("row") or 0)
            later_role_rows = [
                int((item.get("value_cell") or {}).get("row") or 0)
                for item in job_fields
                if int((item.get("value_cell") or {}).get("row") or 0) > role_start
            ]
            role_end = min(later_role_rows) if later_role_rows else 10_000
            scoped_details = [
                item
                for item in details
                if role_start
                <= int((item.get("value_cell") or {}).get("row") or 0)
                < role_end
            ]
            scoped_roles = [str(active_role.get("text") or "").strip()]
        else:
            scoped_details = details
            scoped_roles = []
        same_row_details = [
            item
            for item in scoped_details
            if int((item.get("value_cell") or {}).get("row") or 0) == value_row
        ]
        coordinate_candidates = same_row_details or scoped_details
        column_details = [
            item for item in coordinate_candidates if columns_overlap(record, item)
        ]
        if column_details:
            scoped_details = column_details
        elif same_row_details:
            scoped_details = same_row_details
        embedded_matches, embedded_source = _legacy_exact_detail_scope_matches(
            record.get("embedded_ncs_detail"),
            [item.get("text") for item in details],
        )
        if embedded_matches:
            scoped_details = [
                item
                for item in details
                if _scope_label_key(item.get("text"))
                in {_scope_label_key(detail) for detail in embedded_matches}
            ]
        detail_names: list[str] = []
        seen_detail_keys: set[str] = set()
        for item in scoped_details:
            value = str(item.get("text") or "").strip()
            key = _scope_label_key(value)
            if value and key and key not in seen_detail_keys:
                seen_detail_keys.add(key)
                detail_names.append(value)
        status = (
            "single_detail"
            if len(detail_names) == 1
            else "multi_detail"
            if detail_names
            else "unscoped"
        )
        record_scope = {
            "job_fields": scoped_roles,
            "ncs_details": detail_names,
            "status": status,
            "review_required": status != "single_detail",
        }
        if embedded_matches:
            record_scope["source"] = embedded_source
        record["scope"] = record_scope
        record["header_path"] = [
            *scoped_roles,
            *detail_names,
            str(record.get("label") or "").strip(),
        ]

    def unique_text(items: list[dict[str, Any]]) -> list[str]:
        output: list[str] = []
        seen: set[str] = set()
        for item in items:
            value = str(item.get("text") or "").strip()
            key = _scope_label_key(value)
            if value and key and key not in seen:
                seen.add(key)
                output.append(value)
        return output

    detail_names = unique_text(details)
    table_scope = {
        "job_fields": unique_text(job_fields),
        "ncs_details": detail_names,
        "ability_units": unique_text(ability_units),
        "status": "single_detail" if len(detail_names) == 1 else "multi_detail" if detail_names else "unscoped",
        "review_required": len(detail_names) != 1,
    }
    return records, table_scope


def _table_grid_signature(grid: list[list[dict[str, Any]]]) -> str:
    values: list[str] = []
    seen: set[tuple[int, int]] = set()
    for row in grid:
        for cell in _origin_cells(row):
            key = (int(cell.get("origin_row") or 0), int(cell.get("origin_column") or 0))
            if key in seen:
                continue
            seen.add(key)
            text = str(cell.get("text") or "").strip()
            if text:
                values.append(_norm(text))
    return "|".join(values)


def _base_extract_positioned_table_evidence(
    parsed: dict[str, Any],
    markdown: str,
    *,
    valid_detail_candidates: list[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Extract section values with auditable table coordinates and scopes."""

    positioned: list[dict[str, Any]] = []
    table_scopes: list[dict[str, Any]] = []
    seen_signatures: set[str] = set()
    table_index = 0

    def keep_valid_details(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if valid_detail_candidates is None:
            return records
        valid_by_key = {_norm(value): value for value in valid_detail_candidates if _norm(value)}
        output: list[dict[str, Any]] = []
        for record in records:
            if record.get("section") != "ncs_detail":
                output.append(record)
                continue
            matched = valid_by_key.get(_norm(record.get("text")))
            if not matched:
                continue
            output.append({**record, "text": matched})
        return output

    for block in _iter_kordoc_table_blocks(parsed):
        grid = _block_table_position_grid(block)
        if not grid:
            continue
        signature = _table_grid_signature(grid)
        if signature:
            seen_signatures.add(signature)
        try:
            page = int(block.get("pageNumber", block.get("page", 0)) or 0)
        except (TypeError, ValueError):
            page = 0
        records = _table_label_records(
            grid,
            table_index=table_index,
            page=page,
            source="kordoc_table",
            bbox=block.get("bbox"),
        )
        _promote_explicit_positioned_detail_candidates(
            grid,
            records,
            valid_detail_candidates,
        )
        records = keep_valid_details(records)
        records, scope = _scope_positioned_records(records)
        if records:
            positioned.extend(records)
            table_scopes.append(
                {
                    "table_index": table_index,
                    "source": "kordoc_table",
                    "page": page,
                    **scope,
                }
            )
        table_index += 1

    native_ability_keys = {
        _norm(record.get("text"))
        for record in positioned
        if record.get("section") == "ability_units"
        and record.get("source") == "kordoc_table"
        and _norm(record.get("text"))
    }

    def redundant_joined_html_ability(record: dict[str, Any]) -> bool:
        """Drop only an HTML fallback that exactly rejoins native unit rows."""

        if record.get("section") != "ability_units" or not native_ability_keys:
            return False
        value = str(record.get("text") or "").strip()
        bullet_class = re.escape(_BULLET_CHARS)
        parts = [
            re.sub(rf"^(?:[-*{bullet_class}]+\s*)+", "", part).strip()
            for part in re.split(rf"\s+[{bullet_class}]\s+", value)
        ]
        parts = [part for part in parts if part]
        return len(parts) >= 2 and all(_norm(part) in native_ability_keys for part in parts)

    for raw_table in re.findall(r"<table[^>]*>(.*?)</table>", markdown, flags=re.IGNORECASE | re.DOTALL):
        grid = _html_table_position_grid(raw_table)
        if not grid:
            continue
        signature = _table_grid_signature(grid)
        if signature and signature in seen_signatures:
            continue
        records = _table_label_records(
            grid,
            table_index=table_index,
            page=0,
            source="kordoc_html_table",
        )
        _promote_explicit_positioned_detail_candidates(
            grid,
            records,
            valid_detail_candidates,
        )
        records = keep_valid_details(records)
        records, scope = _scope_positioned_records(records)
        records = [record for record in records if not redundant_joined_html_ability(record)]
        if records:
            positioned.extend(records)
            table_scopes.append(
                {
                    "table_index": table_index,
                    "source": "kordoc_html_table",
                    "page": 0,
                    **scope,
                }
            )
        table_index += 1

    for grid in _markdown_table_position_grids(markdown):
        signature = _table_grid_signature(grid)
        if signature and signature in seen_signatures:
            continue
        records = _table_label_records(
            grid,
            table_index=table_index,
            page=0,
            source="kordoc_markdown_table",
        )
        _promote_explicit_positioned_detail_candidates(
            grid,
            records,
            valid_detail_candidates,
        )
        records = keep_valid_details(records)
        records, scope = _scope_positioned_records(records)
        if records:
            positioned.extend(records)
            table_scopes.append(
                {
                    "table_index": table_index,
                    "source": "kordoc_markdown_table",
                    "page": 0,
                    **scope,
                }
            )
        table_index += 1

    return positioned, table_scopes


def _inline_ncs_detail_value(value: Any) -> str | None:
    """Extract a value from an explicit plain-text NCS detail label.

    Table extraction already recognizes every ``ncs_detail`` alias, while the
    plain-text fallback historically recognized only ``세분류:``.  Keep this
    path exact and colon-delimited so prose containing the word ``세분류`` is
    never promoted as a candidate.
    """

    text = str(value or "").strip()
    text = re.sub(r"^#{1,6}\s*", "", text)
    text = re.sub(r"^(?:[-*•·‧○◦▪□■]\s*)+", "", text)
    text = re.sub(r"^(?:\d{1,2}[.)]\s*)", "", text)
    match = re.match(r"^(.*?)\s*[:：]\s*(.*)$", text, flags=re.DOTALL)
    if match and _section_for_label(match.group(1)) == "ncs_detail":
        # Match the label through normalized keys, but return the original
        # value surface so compatibility characters in an official name are
        # not rewritten (for example ``CO₂`` -> ``CO2``).
        return match.group(2).strip()
    return None


def _merged_numbered_detail_row_candidates(
    cells: list[str], fresh_columns: set[int]
) -> list[str]:
    """Read an explicit detail label merged with numbered official values.

    The caller must establish classification context first. Only fresh
    physical cells count: a carried rowspan or a repeated colspan slot is
    not another source value. Every recovered label must be an exact current
    detail name, including values in the adjacent cells of the same row.
    """

    fresh_cells = [
        cells[index]
        for index in sorted(fresh_columns)
        if index < len(cells) and cells[index]
    ]
    if not fresh_cells:
        return []
    match = re.fullmatch(
        r"세\s*분류\s*[:：]?\s*(\d{1,2}\s*[.．]\s*.+)",
        fresh_cells[0],
    )
    if not match:
        return []
    official_keys = _official_ncs_detail_name_keys()
    candidates: list[str] = []
    for value in [match.group(1), *fresh_cells[1:]]:
        if _is_detail_value_stop_label(value):
            break
        if not re.match(r"^\d{1,2}\s*[.．]\s*", value):
            return []
        if len(value) > _DETAIL_CANDIDATE_CELL_MAX_CHARS:
            raise KordocStructureLimitError(
                "NCS detail candidate cell exceeds the safe limit"
            )
        # Strip numbering and list delimiters only. The ordinary detail
        # cleaner also expands abbreviations and trims explanatory suffixes;
        # those transformations cannot establish this recovery's exact scope.
        segments = [
            part.strip(" \t\r\n,，;；")
            for part in re.split(r"(?:^|(?<=[\s,，;；]))\d{1,2}\s*[.．]\s*", value)[1:]
        ]
        if len(segments) > _DETAIL_COMPOSITE_MAX_SEGMENTS:
            raise KordocStructureLimitError(
                "NCS detail candidate group exceeds the safe limit"
            )
        if not segments or not all(_norm(item) in official_keys for item in segments):
            return []
        candidates.extend(segments)
    return candidates


def _extract_ncs_detail_candidates(markdown: str) -> list[str]:
    candidates: list[str] = []

    def ensure_candidate_budget() -> None:
        if len(candidates) > _DETAIL_CANDIDATE_MAX_COUNT:
            raise KordocStructureLimitError(
                "NCS detail candidate count exceeds the safe limit"
            )

    pipe_detail_index: int | None = None
    for line in markdown.splitlines():
        ensure_candidate_budget()
        cells = _split_table_row(line)
        if cells:
            if _is_separator_row(cells):
                continue
            label_index = next((i for i, cell in enumerate(cells) if _section_for_label(cell) == "ncs_detail"), -1)
            if label_index >= 0:
                pipe_detail_index = label_index
                value_cells = cells[label_index + 1 :]
                if len(value_cells) > 1:
                    for value in value_cells:
                        if _is_detail_value_stop_label(value):
                            break
                        candidates.extend(_split_items(value, normalize_nfkc=False))
                else:
                    value = " ".join(value_cells)
                    value = re.sub(r"(?<!^)\s+(?=\d+\s*\.\s*)", "\n", value)
                    candidates.extend(_split_items(value, normalize_nfkc=False))
                continue
            if pipe_detail_index is not None and not any(_section_for_label(cell) for cell in cells):
                value = cells[pipe_detail_index] if pipe_detail_index < len(cells) else cells[-1]
                official_segments = _official_numbered_detail_cell_segments(value)
                if official_segments:
                    candidates.extend(official_segments)
                elif _looks_like_detail_candidate(value):
                    candidates.extend(_split_items(value, normalize_nfkc=False))
                continue
        inline_value = _inline_ncs_detail_value(line)
        if inline_value is not None:
            candidates.extend(_split_items(inline_value, normalize_nfkc=False))
    # Kordoc may retain an HTML table in markdown when colspan/rowspan is
    # meaningful. Parse the label/value rows as a second, lossless path.
    for raw_table in re.findall(r"<table[^>]*>(.*?)</table>", markdown, flags=re.IGNORECASE | re.DOTALL):
        detail_index: int | None = None
        header_sections: dict[int, str] = {}
        classification_context = False
        for cells, fresh_columns in _html_table_grid(raw_table):
            ensure_candidate_budget()
            if not any(cells):
                continue
            # Some institution templates put a non-NCS "general job
            # information" hierarchy immediately before the real NCS
            # hierarchy in the same table. Its terminal column is also named
            # 세분류, but it must not be mixed into the NCS declaration.
            if any(
                _norm(cell) in {_norm("일반직무정보"), _norm("일반 직무 정보")}
                for cell in cells
            ):
                continue
            # Other templates flatten all four hierarchy levels into one
            # source cell: ``(대분류)... - ... - (세분류)01.환경미화``.
            # Require explicit NCS context in the same physical row. A nearby
            # general-job hierarchy can use the same parenthesized labels but
            # is not an NCS declaration. Stop before the next structure label
            # or slash so ability units and notes cannot become detail names.
            embedded_details: list[str] = []
            if (
                _row_has_ncs_classification_context(cells)
                and not _row_declares_no_ncs_mapping(cells)
            ):
                for cell in cells:
                    match = re.search(
                        r"[\(（]\s*세분류\s*[\)）]\s*(.+?)"
                        r"(?=\s*(?:[/|]|[\(（]\s*(?:능력단위|비고|대분류|중분류|소분류|세분류)\s*[\)）]|$))",
                        str(cell or ""),
                        flags=re.IGNORECASE,
                    )
                    if not match:
                        continue
                    embedded_details.extend(
                        _split_items(match.group(1), normalize_nfkc=False)
                    )
            if embedded_details:
                candidates.extend(embedded_details)
                classification_context = True
                continue
            classification_context = classification_context or _row_contains_classification_marker(cells)
            # A value such as ``정책연구 (*NCS 미개발 분야)`` is both an
            # explicit source-declared terminal label and a no-current-mapping
            # declaration. Keep the label as review evidence; catalog
            # classification will still leave it uncoded. Generic no-mapping
            # prose is rejected later by the detail-candidate filters.
            if _row_declares_no_ncs_mapping(cells):
                known_detail_indexes = [
                    index
                    for index, section in header_sections.items()
                    if section == "ncs_detail"
                ]
                preserves_explicit_custom_label = any(
                    index < len(cells)
                    and "미개발" in _norm(cells[index])
                    and bool(
                        _clean_detail_candidate_text(cells[index])
                    )
                    for index in known_detail_indexes
                )
                if not preserves_explicit_custom_label:
                    continue
            if classification_context:
                merged_details = _merged_numbered_detail_row_candidates(
                    cells, fresh_columns
                )
                if merged_details:
                    candidates.extend(merged_details)
                    # This is a complete label/value row, not a column header
                    # whose coordinates should leak into later ability rows.
                    detail_index = None
                    header_sections = {}
                    continue
            row_sections: dict[int, str] = {}
            combined_hierarchy_indexes: list[int] = []
            for idx, cell in enumerate(cells):
                section = _section_for_label(cell)
                if not section:
                    continue
                target_idx = idx
                key = _norm(cell)
                if section == "ncs_detail" and "소분류" in key and "세분류" in key:
                    # A combined hierarchy header is often one colspan cell
                    # containing ``대분류 중분류 소분류 세분류``.  The detail
                    # coordinate is the final logical column of that span.
                    combined_hierarchy_indexes.append(idx)
                    continue
                row_sections[target_idx] = section
            if combined_hierarchy_indexes:
                row_sections[max(combined_hierarchy_indexes)] = "ncs_detail"
            if row_sections:
                header_sections = row_sections
            label_index = next((i for i, cell in enumerate(cells) if _section_for_label(cell) == "ncs_detail"), -1)
            if label_index < 0 and classification_context:
                label_index = next((i for i, cell in enumerate(cells) if _is_abbreviated_detail_label(cell)), -1)
                if label_index >= 0:
                    row_sections[label_index] = "ncs_detail"
                    header_sections = row_sections
            if label_index >= 0:
                detail_index = next((idx for idx, section in row_sections.items() if section == "ncs_detail"), label_index)
                label_key = _norm(cells[label_index])
                is_hierarchy_header = "소분류" in label_key and "세분류" in label_key
                if not is_hierarchy_header:
                    # Only a physically new cell can be the value for a fresh
                    # ``세분류`` label.  Some PDF converters collapse all four
                    # hierarchy levels into one value cell with ``rowspan=4``.
                    # On the final label row that carried cell is not a real
                    # detail value; accepting it promotes 대/중/소분류 text and
                    # layout fragments as false details.
                    value_cells = [
                        cells[index]
                        for index in sorted(fresh_columns)
                        if index > label_index
                        and index < len(cells)
                        and cells[index]
                        and _norm(cells[index]) != _norm(cells[label_index])
                    ]
                    if len(value_cells) > 1:
                        for value in value_cells:
                            if _is_detail_value_stop_label(value):
                                break
                            candidates.extend(_split_items(value, normalize_nfkc=False))
                    else:
                        value = " ".join(value_cells)
                        value = re.sub(r"(?<!^)\s+(?=\d+\s*\.\s*)", "\n", value)
                        candidates.extend(_split_items(value, normalize_nfkc=False))
                continue
            if detail_index is None:
                continue
            if any(_section_for_label(cell) for cell in cells):
                break
            fresh_cells = [cells[index] for index in sorted(fresh_columns) if index < len(cells)]
            if any(_is_non_ncs_table_label(cell) for cell in fresh_cells) and not _row_contains_classification_marker(
                fresh_cells
            ):
                break
            detail_value_indexes = [idx for idx, section in header_sections.items() if section == "ncs_detail"]
            if detail_value_indexes:
                max_header_idx = max(header_sections) if header_sections else -1
                shift = max(0, max_header_idx - (len(cells) - 1))
                for idx in detail_value_indexes:
                    cell_idx = idx - shift if idx >= len(cells) else idx
                    if cell_idx not in fresh_columns:
                        # Some institutions intentionally merge only the
                        # adjacent 소분류/세분류 value columns. Accept that
                        # two-column terminal cell, but reject a whole-row
                        # colspan whose origin is several hierarchy columns
                        # earlier (the common OCR false-positive shape).
                        if not (
                            cell_idx > 0
                            and cell_idx - 1 in fresh_columns
                            and cells[cell_idx - 1] == cells[cell_idx]
                        ):
                            continue
                    value = cells[cell_idx] if 0 <= cell_idx < len(cells) else ""
                    official_segments = _official_numbered_detail_cell_segments(value)
                    if official_segments:
                        candidates.extend(official_segments)
                    else:
                        cleaned_value = _clean_detail_candidate_text(value)
                        if _looks_like_detail_candidate(cleaned_value):
                            candidates.extend(
                                _split_items(cleaned_value, normalize_nfkc=False)
                            )
                continue
            value = cells[detail_index] if detail_index < len(cells) else cells[-1]
            official_segments = _official_numbered_detail_cell_segments(value)
            if official_segments:
                candidates.extend(official_segments)
            elif _looks_like_detail_candidate(value):
                candidates.extend(_split_items(value, normalize_nfkc=False))
    ensure_candidate_budget()
    seen: set[str] = set()
    clean_candidates = []
    for item in candidates:
        for text in _expand_composite_detail_candidate(item):
            if not _looks_like_detail_candidate(text) or _is_detail_sentence_fragment(text):
                continue
            key = _norm(text)
            if key in seen:
                continue
            seen.add(key)
            clean_candidates.append(text)
    return clean_candidates


def _plain_classification_detail_candidates(markdown: str) -> list[str]:
    """Read numbered official details from a plain-text NCS hierarchy block."""

    output: list[str] = []
    seen: set[str] = set()
    active = False
    inside_html_table = False
    html_detail_table = False
    official_keys = _official_ncs_detail_name_keys()
    for raw_line in str(markdown or "").splitlines():
        line = raw_line.strip()
        lowered = line.lower()
        if lowered.startswith("<table"):
            inside_html_table = True
            html_detail_table = False
        if inside_html_table:
            visible = _clean_text(html.unescape(re.sub(r"<[^>]+>", " ", line)))
            if "세분류" in _norm(visible):
                html_detail_table = True
            if "</table" in lowered:
                inside_html_table = False
                active = html_detail_table
            continue
        heading = re.sub(r"^#{1,6}\s*", "", line)
        heading = re.sub(r"^(?:[-*•·‧○◦▪□■]\s*)+", "", heading)
        heading_key = _norm(heading)
        if heading_key in {_norm("NCS 분류체계"), _norm("분류체계") }:
            active = True
            continue
        if not active:
            continue
        if line.startswith("#"):
            active = False
            continue
        matches = list(re.finditer(r"(?<!\d)\d{1,2}\s*[.．]\s*", line))
        for index, match in enumerate(matches):
            end = matches[index + 1].start() if index + 1 < len(matches) else len(line)
            value = _clean_detail_candidate_text(line[match.end() : end])
            key = _norm(value)
            if key and key in official_keys and key not in seen:
                seen.add(key)
                output.append(value)
    return output


def _flattened_plain_classification_detail_candidates(markdown: str) -> list[str]:
    """Recover official details from a one-line fallback NCS hierarchy.

    Local HWP/PDF fallback parsers can flatten a four-column hierarchy into a
    single long line.  The ordinary plain-text reader intentionally relies on
    line boundaries, so it cannot see those cells.  This recovery path is
    deliberately narrow: it ignores HTML tables, requires an ordered
    대/중/소/세분류 header in explicit NCS/classification context, stops before
    the first non-classification section, and only accepts exact names from
    the shipped current official detail catalog.
    """

    raw = str(markdown or "")
    if not raw or re.search(r"<table\b", raw, flags=re.IGNORECASE):
        return []

    text = _clean_text(raw, normalize_nfkc=False)
    header_pattern = re.compile(
        r"대\s*분류\s*중\s*분류\s*소\s*분류\s*세\s*분류"
        r"(?:\s*[\(（][^)）]{0,40}[\)）])?",
        flags=re.IGNORECASE,
    )
    stop_pattern = re.compile(
        r"(?:기관|공단|연구원|공사)?\s*주요\s*(?:사업|업무)|"
        r"(?:기관|공단|연구원|공사)\s*소개|"
        r"능력\s*단위|직무\s*수행|전형\s*방법|자격\s*요건|"
        r"자체\s*개발|[○◦□■]",
        flags=re.IGNORECASE,
    )
    official_keys = _official_ncs_detail_name_keys()
    if not official_keys:
        return []

    output: list[str] = []
    seen: set[str] = set()
    for header in header_pattern.finditer(text):
        context_key = _norm(text[max(0, header.start() - 240) : header.start()])
        if "ncs" not in context_key and _norm("분류체계") not in context_key:
            continue
        fragment = text[header.end() : header.end() + 1_600]
        stop = stop_pattern.search(fragment)
        if stop:
            fragment = fragment[: stop.start()]
        if _row_declares_no_ncs_mapping([fragment]):
            continue
        numbered = list(
            re.finditer(r"(?<!\d)\d{1,2}\s*(?:[.．]\s*)?", fragment)
        )
        # Four hierarchy columns are the minimum evidence that this is a
        # flattened classification row rather than numbered prose.
        if len(numbered) < 4:
            continue
        for index, match in enumerate(numbered):
            end = numbered[index + 1].start() if index + 1 < len(numbered) else len(fragment)
            raw_candidate = fragment[match.end() : end]
            candidate = _clean_detail_candidate_text(raw_candidate)
            first_line = next(
                (
                    _clean_detail_candidate_text(line)
                    for line in raw_candidate.splitlines()
                    if line.strip()
                ),
                "",
            )
            variants = (
                candidate,
                _legacy_strip_trailing_parenthetical_qualifier(candidate),
                first_line,
                _legacy_strip_trailing_parenthetical_qualifier(first_line),
            )
            selected = next(
                (
                    value
                    for value in variants
                    if value and _norm(value) in official_keys
                ),
                "",
            )
            key = _norm(selected)
            if not key or key in seen:
                continue
            seen.add(key)
            output.append(selected)
    return output


def _flattened_numbered_ability_records(
    markdown: str,
    detail_candidates: list[str],
) -> list[dict[str, Any]]:
    """Recover a single-cell OCR row that still has explicit unit evidence."""

    details_by_key = {
        _scope_label_key(detail): detail
        for detail in detail_candidates
        if _scope_label_key(detail)
    }
    output: list[dict[str, Any]] = []
    for table_index, raw_table in enumerate(
        re.findall(r"<table[^>]*>(.*?)</table>", markdown, flags=re.IGNORECASE | re.DOTALL)
    ):
        for row_index, (cells, fresh_columns) in enumerate(_html_table_grid(raw_table)):
            for column in sorted(fresh_columns):
                if column >= len(cells):
                    continue
                raw_text = str(cells[column] or "").strip()
                key = _norm(raw_text)
                numbered = list(
                    re.finditer(r"(?<!\d)\d{1,2}\s*[.．]\s*", raw_text)
                )
                if not ("능력" in key and "단위" in key and len(numbered) >= 3):
                    continue
                hint_matches: list[str] = []
                for hint in re.findall(r"[\(（]([^)）]{1,80})[)）]", raw_text):
                    matched = details_by_key.get(_scope_label_key(hint))
                    if matched and matched not in hint_matches:
                        hint_matches.append(matched)
                if len(hint_matches) != 1:
                    continue
                body = raw_text[numbered[0].start() :]
                body = re.sub(r"\b(?:능력|단위)\b", " ", body)
                entries = _split_ability_unit_entries(
                    f"({hint_matches[0]}) {body}"
                )
                for entry in entries:
                    text = str(entry.get("text") or "").strip()
                    if not text:
                        continue
                    output.append(
                        {
                            "section": "ability_units",
                            "text": text,
                            "raw_cell_text": raw_text,
                            "source": "kordoc_html_flattened_cell",
                            "page": 0,
                            "table_index": table_index,
                            "layout": "flattened_cell_embedded_exact_detail",
                            "label": "능력 단위",
                            "label_cell": {
                                "row": row_index,
                                "column": column,
                                "row_span": 1,
                                "column_span": 1,
                            },
                            "value_cell": {
                                "row": row_index,
                                "column": column,
                                "row_span": 1,
                                "column_span": 1,
                            },
                            "row_context_cells": [
                                {
                                    "text": raw_text,
                                    "column": column,
                                    "row_span": 1,
                                    "column_span": 1,
                                }
                            ],
                            "embedded_ncs_detail": hint_matches[0],
                            "ability_unit_ordinal": str(entry.get("ordinal") or ""),
                            "scope": {
                                "job_fields": [],
                                "ncs_details": [hint_matches[0]],
                                "status": "single_detail",
                                "review_required": False,
                                "source": "embedded_exact_detail_hint",
                            },
                            "header_path": [hint_matches[0], "능력 단위"],
                        }
                    )
    return output


def _dedup_detail_candidates(values: list[str]) -> list[str]:
    seen: set[str] = set()
    output: list[str] = []
    for item in values:
        for text in _expand_composite_detail_candidate(item):
            if not _looks_like_detail_candidate(text) or _is_detail_sentence_fragment(text):
                continue
            key = _norm(text)
            if key in seen:
                continue
            seen.add(key)
            output.append(text)
            if len(output) > _DETAIL_CANDIDATE_MAX_COUNT:
                raise KordocStructureLimitError(
                    "NCS detail candidate count exceeds the safe limit"
                )
    return output


def _row_has_detail_evidence_context(line: str) -> bool:
    cells = _split_table_row(line)
    if cells:
        if _row_has_ncs_classification_context(cells):
            return True
        if any(_section_for_label(cell) == "ncs_detail" for cell in cells):
            return True
    key = _norm(line)
    return bool(key and "ncs" in key and "?몃텇瑜?" in key)


def _line_expands_to_detail(line: str, detail: str) -> bool:
    detail_key = _norm(detail)
    if not detail_key:
        return False
    cells = _split_table_row(line) or [_clean_text(line)]
    for cell in cells:
        expanded = _expand_composite_detail_candidate(cell)
        if any(_norm(item) == detail_key for item in expanded):
            return True
    return False


def _detail_search_surface(value: str) -> tuple[str, frozenset[str]]:
    normalized = _norm(value)
    expanded_keys: set[str] = set()
    for cell in (_split_table_row(value) or [_clean_text(value)]):
        try:
            expanded = _expand_composite_detail_candidate(cell)
        except KordocStructureLimitError:
            # This path indexes every evidence line, including long duty prose.
            # Candidate limits are enforced at extraction/dedup boundaries;
            # oversized non-candidate evidence keeps normalized substring search.
            expanded = []
        for item in expanded:
            key = _norm(item)
            if key:
                expanded_keys.add(key)
    return normalized, frozenset(expanded_keys)


def _contextual_evidence_snippet(markdown: str) -> str:
    scored: list[tuple[int, int, str]] = []
    fallback: list[tuple[int, str]] = []
    for line_no, raw_line in enumerate(str(markdown or "").splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue
        cells = _split_table_row(line)
        if cells and _is_separator_row(cells):
            continue
        snippet = _clean_text(line)
        if not snippet:
            continue
        fallback.append((line_no, snippet))
        score = 0
        if cells and _row_has_ncs_classification_context(cells):
            score += 4
        if cells:
            sections = {_section_for_label(cell) for cell in cells}
            if sections.intersection({"duties", "knowledge", "skills", "attitudes"}):
                score += 3
            if sections.intersection({"ncs_detail"}):
                score += 2
        if any(marker in _norm(snippet) for marker in ("吏곷Т", "?낅Т", "?섑뻾", "?꾩슂", "洹쇰Т")):
            score += 1
        if score:
            scored.append((score, line_no, snippet))
    if scored:
        scored.sort(key=lambda item: (-item[0], item[1]))
        return " | ".join(snippet for _score, _line_no, snippet in scored[:3])[:240]
    return " | ".join(snippet for _line_no, snippet in fallback[:3])[:240]


_NCS_HIERARCHY_LEVEL_KEYS = frozenset(
    _norm(level) for level in ("대분류", "중분류", "소분류", "세분류")
)
_NCS_UNDEVELOPED_DECLARATION = re.compile(r"NCS\s*미개발", re.IGNORECASE)
_NUMBERED_NCS_LABEL = re.compile(r"^\s*\d{1,2}\s*[.．]")


def _ncs_undeveloped_detail_span_labels(markdown: str) -> set[str]:
    """Return normalized 세분류 cells that sit under ``NCS 미개발`` columns.

    Kordoc 4.24.1 keeps a hierarchy such as ``(현재 NCS 미개발 분야)`` as a
    cell spanning the columns whose 세분류 cells hold the institution's own
    job names (``(약제 관리)``). The declaration covers exactly those columns,
    so the names are source-declared non-NCS labels. Only cells inside the
    same hierarchy block, in a 세분류 row below the declaration and fully
    inside its columns count; numbered labels (``01. 의료기기관리``) keep
    their official-candidate state.
    """

    labels: set[str] = set()
    if "미개발" not in markdown:
        return labels
    for raw_table in re.findall(
        r"<table[^>]*>.*?</table>", markdown, flags=re.IGNORECASE | re.DOTALL
    ):
        if "미개발" not in raw_table:
            continue
        try:
            grid = _html_table_position_grid(raw_table)
        except (KordocStructureLimitError, ValueError):
            continue
        row_levels = [
            next(
                (
                    _norm(slot.get("text"))
                    for slot in row
                    if _norm(slot.get("text")) in _NCS_HIERARCHY_LEVEL_KEYS
                ),
                "",
            )
            for row in grid
        ]
        detail_level = _norm("세분류")
        for row_index, row in enumerate(grid):
            if not row_levels[row_index]:
                continue
            for slot in row:
                if slot.get("carried") or not _NCS_UNDEVELOPED_DECLARATION.search(
                    str(slot.get("text") or "")
                ):
                    continue
                start = int(slot.get("origin_column") or 0)
                end = start + max(1, int(slot.get("column_span") or 1))
                for below_index in range(row_index + 1, len(grid)):
                    if not row_levels[below_index]:
                        break
                    if row_levels[below_index] != detail_level:
                        continue
                    for cell in grid[below_index]:
                        if cell.get("carried"):
                            continue
                        column = int(cell.get("origin_column") or 0)
                        span = max(1, int(cell.get("column_span") or 1))
                        text = str(cell.get("text") or "").strip()
                        if (
                            start <= column
                            and column + span <= end
                            and text
                            and not _NUMBERED_NCS_LABEL.match(text)
                            and not _NCS_UNDEVELOPED_DECLARATION.search(text)
                        ):
                            labels.add(_norm(text))
    labels.discard("")
    return labels


def _mark_ncs_undeveloped_span_details(
    evidence_rows: list[dict[str, Any]],
    markdown: str,
) -> None:
    labels = _ncs_undeveloped_detail_span_labels(markdown)
    if not labels:
        return
    for row in evidence_rows:
        if _norm(row.get("detail")) in labels:
            row["mapping_state"] = "source_declared_self_developed"


def _detail_candidate_evidence(
    detail_candidates: list[str],
    sections: dict[str, list[dict[str, Any]]],
    markdown: str,
    detail_source: str,
) -> list[dict[str, Any]]:
    if not detail_candidates:
        return []
    evidence_rows: list[dict[str, Any]] = []
    line_records = [
        (line_no, line, *_detail_search_surface(line))
        for line_no, line in enumerate(str(markdown or "").splitlines(), start=1)
    ]
    section_records = [
        (item, item_text, *_detail_search_surface(item_text))
        for item in sections.get("ncs_detail", [])
        if (item_text := str(item.get("text") or "").strip())
    ]
    line_exact_index: dict[str, list[tuple[int, str, bool]]] = defaultdict(list)
    for line_no, line, line_key, expanded_keys in line_records:
        preferred = _row_has_detail_evidence_context(line)
        for indexed_key in {line_key, *expanded_keys}:
            if indexed_key:
                line_exact_index[indexed_key].append((line_no, line, preferred))
    section_exact_index: dict[str, list[tuple[dict[str, Any], str]]] = defaultdict(list)
    for item, item_text, item_key, expanded_keys in section_records:
        for indexed_key in {item_key, *expanded_keys}:
            if indexed_key:
                section_exact_index[indexed_key].append((item, item_text))
    for detail in detail_candidates:
        text = str(detail or "").strip()
        key = _norm(text)
        if not text or not key:
            continue
        evidence: dict[str, Any] = {
            "detail": text,
            "source": detail_source or "unknown",
            "mapping_state": (
                "source_declared_self_developed"
                if any(
                    _norm(marker) in key
                    for marker in ("자체개발", "기관자체개발", "NCS 미개발")
                )
                else "requires_official_validation"
            ),
            "snippet": "",
            "page": 0,
            "line": 0,
        }
        exact_section_matches = section_exact_index.get(key, [])
        section_search_records = (
            [(item, item_text, key, frozenset({key})) for item, item_text in exact_section_matches]
            if exact_section_matches
            else section_records
        )
        for item, item_text, item_key, expanded_keys in section_search_records:
            if key in item_key or key in expanded_keys:
                evidence.update(
                    {
                        "source": str(item.get("source") or "kordoc"),
                        "snippet": item_text[:240],
                        "page": int(item.get("page") or 0),
                        "line": int(item.get("line") or 0),
                    }
                )
                for coordinate_key in (
                    "table_index",
                    "layout",
                    "label_cell",
                    "value_cell",
                    "header_path",
                    "scope",
                    "bbox",
                    "table_bbox",
                ):
                    if item.get(coordinate_key) is not None:
                        evidence[coordinate_key] = item.get(coordinate_key)
                break
        if not evidence["snippet"]:
            matching_lines = list(line_exact_index.get(key, []))
            if not matching_lines:
                for line_no, line, line_key, expanded_keys in line_records:
                    if key in line_key or key in expanded_keys:
                        matching_lines.append(
                            (line_no, line, _row_has_detail_evidence_context(line))
                        )
            for line_no, line, _preferred in sorted(matching_lines, key=lambda item: (not item[2], item[0])):
                evidence.update(
                    {
                        "source": "markdown",
                        "snippet": _clean_text(line)[:240],
                        "line": line_no,
                    }
                )
                break
        if not evidence["snippet"] and detail_source == "contextual":
            snippet = _contextual_evidence_snippet(markdown)
            if snippet:
                evidence.update(
                    {
                        "source": "contextual",
                        "snippet": snippet,
                    }
                )
            else:
                evidence["source"] = "contextual"
                evidence["snippet"] = text
        if any(
            _norm(marker) in _norm(evidence.get("snippet"))
            for marker in ("자체개발", "기관자체개발", "NCS 미개발")
        ):
            evidence["mapping_state"] = "source_declared_self_developed"
        evidence_rows.append(evidence)
    return evidence_rows


def _loads_kordoc_json(raw: str) -> dict[str, Any]:
    text = str(raw or "").strip()
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else {"value": parsed}
    except json.JSONDecodeError:
        pass

    start = text.find("{")
    if start < 0:
        raise json.JSONDecodeError("no JSON object found", text, 0)
    decoder = json.JSONDecoder()
    parsed, _ = decoder.raw_decode(text[start:])
    return parsed if isinstance(parsed, dict) else {"value": parsed}


def _kordoc_timeout_seconds() -> int:
    timeout_raw = os.getenv("KORDOC_TIMEOUT_SEC", "120")
    try:
        return max(10, min(240, int(timeout_raw)))
    except ValueError:
        return 120


def _stamp_kordoc_result(
    result: dict[str, Any],
    *,
    expected_mode: str,
    expected_deployment_url: str = "",
) -> dict[str, Any]:
    """Validate and retain the actual Node execution identity."""

    parser = str(result.get("parser") or "").strip()
    parser_version = str(result.get("parser_version") or "").strip()
    execution = result.get("parser_execution")
    if (
        parser != "kordoc"
        or parser_version != _KORDOC_PARSER_VERSION
        or not isinstance(execution, dict)
        or execution.get("schema_version") != "ncscope_parser_execution_v1"
        or execution.get("role") != "selected"
        or execution.get("parser") != "kordoc"
        or execution.get("mode") != expected_mode
        or execution.get("parser_version") != parser_version
    ):
        raise KordocParseError("Kordoc runtime returned invalid execution provenance")
    node_version = str(execution.get("node_version") or "").strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+", node_version):
        raise KordocParseError("Kordoc runtime returned invalid execution provenance")
    build_identity = execution.get("build_identity")
    expected_kind = (
        "local_source_bundle"
        if expected_mode == "local_node_subprocess"
        else "vercel_deployment"
    )
    if (
        not isinstance(build_identity, dict)
        or build_identity.get("kind") != expected_kind
    ):
        raise KordocParseError("Kordoc runtime returned invalid execution provenance")
    sanitized_build_identity = {"kind": expected_kind}
    deployment_url = str(build_identity.get("deployment_url") or "").strip().lower()
    if expected_mode == "authenticated_serverless_bridge":
        if (
            not expected_deployment_url
            or deployment_url != expected_deployment_url.strip().lower()
            or not re.fullmatch(r"[a-z0-9.-]+\.vercel\.app", deployment_url)
        ):
            raise KordocParseError(
                "Kordoc runtime returned invalid execution provenance"
            )
        sanitized_build_identity["deployment_url"] = deployment_url
    deployment_id = str(build_identity.get("deployment_id") or "").strip()
    git_commit_sha = str(build_identity.get("git_commit_sha") or "").strip().lower()
    if deployment_id:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", deployment_id):
            raise KordocParseError(
                "Kordoc runtime returned invalid execution provenance"
            )
        sanitized_build_identity["deployment_id"] = deployment_id
    if git_commit_sha:
        if not re.fullmatch(r"[a-f0-9]{40}", git_commit_sha):
            raise KordocParseError(
                "Kordoc runtime returned invalid execution provenance"
            )
        sanitized_build_identity["git_commit_sha"] = git_commit_sha
    sanitized_execution = {
        "schema_version": "ncscope_parser_execution_v1",
        "role": "selected",
        "parser": "kordoc",
        "mode": expected_mode,
        "parser_version": parser_version,
        "node_version": node_version,
        "build_identity": sanitized_build_identity,
    }
    stamped = dict(result)
    if isinstance(stamped.get("markdown"), str):
        # The text also goes into prompts and previews as is.
        stamped["markdown"] = stamped["markdown"].replace("\\~", "~")
    stamped["parser"] = parser
    stamped["parser_version"] = parser_version
    stamped["parser_execution"] = sanitized_execution
    return stamped


def _safe_bridge_url() -> str:
    """Build the private bridge URL only from trusted deployment settings."""

    vercel_host = os.getenv("VERCEL_URL", "").strip()
    explicit = os.getenv("KORDOC_BRIDGE_URL", "").strip()
    try:
        config_attestation = json.loads(
            (
                Path(__file__).resolve().parents[1]
                / "data"
                / "vercel_config_attestation.json"
            ).read_text(encoding="utf-8")
        )
    except (OSError, UnicodeError, json.JSONDecodeError):
        return ""
    if not isinstance(config_attestation, dict):
        return ""
    attested_bridge_url = str(
        config_attestation.get("kordoc_bridge_url") or ""
    ).strip()
    if explicit and explicit != attested_bridge_url:
        return ""
    # Production deployment URLs can be protected by Vercel before the Node
    # function sees our application signature. Use the attested production
    # alias as transport when configured, then independently require the Node
    # result to identify the current VERCEL_URL deployment.
    candidate = (attested_bridge_url if explicit else "") or (
        f"https://{vercel_host.rstrip('/')}{_KORDOC_BRIDGE_PATH}"
        if vercel_host
        else ""
    )
    if not candidate:
        return ""

    try:
        parts = urlsplit(candidate)
    except ValueError:
        return ""
    hostname = str(parts.hostname or "").strip().casefold()
    local_host = hostname in {"127.0.0.1", "localhost", "::1"}
    if parts.scheme not in ({"http", "https"} if local_host else {"https"}):
        return ""
    if not hostname or parts.username or parts.password or parts.query or parts.fragment:
        return ""
    if parts.path.rstrip("/") != _KORDOC_BRIDGE_PATH:
        return ""
    if not local_host and not re.fullmatch(r"[a-z0-9.-]+\.vercel\.app", hostname):
        return ""
    return urlunsplit((parts.scheme, parts.netloc, _KORDOC_BRIDGE_PATH, "", ""))


def _normalized_bridge_secret() -> str:
    """Return a strong ASCII-only shared secret safe for an HTTP header."""

    value = os.getenv("KORDOC_BRIDGE_SECRET", "").strip().lstrip("\ufeff").strip()
    return value if re.fullmatch(r"[\x20-\x7e]{32,}", value) else ""


def _bridge_signature_headers(
    data: bytes,
    *,
    encoded_filename: str,
    ocr: bool,
) -> dict[str, str]:
    """Sign one bridge request without sharing the private key with Node."""

    encoded_private_key = (
        os.getenv("KORDOC_BRIDGE_ED25519_PRIVATE_KEY", "").strip().lstrip("\ufeff").strip()
    )
    if not encoded_private_key or not encoded_private_key.isascii():
        return {}
    try:
        padding = "=" * (-len(encoded_private_key) % 4)
        private_key_bytes = base64.urlsafe_b64decode(encoded_private_key + padding)
        if len(private_key_bytes) != 32:
            raise ValueError("invalid Ed25519 private key length")
        private_key = Ed25519PrivateKey.from_private_bytes(private_key_bytes)
        expected_public_key = base64.urlsafe_b64decode(
            _KORDOC_BRIDGE_ED25519_PUBLIC_KEY_RAW
            + "=" * (-len(_KORDOC_BRIDGE_ED25519_PUBLIC_KEY_RAW) % 4)
        )
        derived_public_key = private_key.public_key().public_bytes(
            Encoding.Raw,
            PublicFormat.Raw,
        )
        if len(expected_public_key) != 32 or not hmac.compare_digest(
            derived_public_key,
            expected_public_key,
        ):
            raise ValueError("Ed25519 private key does not match bridge public key")
    except (TypeError, ValueError) as exc:
        raise KordocParseError("Kordoc runtime is unavailable") from exc

    timestamp = str(int(time.time()))
    body_sha256 = hashlib.sha256(data).hexdigest()
    ocr_flag = "1" if ocr else "0"
    message = "\n".join((timestamp, body_sha256, encoded_filename, ocr_flag)).encode("ascii")
    signature = base64.urlsafe_b64encode(private_key.sign(message)).decode("ascii").rstrip("=")
    return {
        "x-ncscope-kordoc-timestamp": timestamp,
        "x-ncscope-kordoc-body-sha256": body_sha256,
        "x-ncscope-kordoc-signature": signature,
    }


def kordoc_bridge_configuration_status() -> dict[str, bool]:
    """Validate serverless bridge URL/auth without exposing secret material."""

    bridge_configured = bool(_safe_bridge_url())
    encoded_private_key = (
        os.getenv("KORDOC_BRIDGE_ED25519_PRIVATE_KEY", "")
        .strip()
        .lstrip("\ufeff")
        .strip()
    )
    bridge_auth_configured = False
    if encoded_private_key:
        try:
            # Reuse the request signer so readiness and the real bridge call
            # enforce exactly the same Ed25519 decoding/key-length contract.
            bridge_auth_configured = bool(
                _bridge_signature_headers(
                    b"",
                    encoded_filename="",
                    ocr=False,
                )
            )
        except KordocParseError:
            bridge_auth_configured = False
    else:
        bridge_secret = _normalized_bridge_secret()
        bridge_auth_configured = bool(bridge_secret)
    return {
        "bridge_configured": bridge_configured,
        "bridge_auth_configured": bridge_auth_configured,
    }


def _parse_with_remote_kordoc(
    data: bytes,
    *,
    filename: str,
    ocr: bool,
    timeout: int,
) -> dict[str, Any]:
    """Call the authenticated Kordoc function in this Vercel deployment."""

    if len(data) > _KORDOC_BRIDGE_MAX_BYTES:
        raise KordocParseError("document exceeds the Kordoc bridge upload limit")
    bridge_url = _safe_bridge_url()
    if not bridge_url:
        raise KordocParseError("Kordoc runtime is unavailable")

    safe_filename = str(filename or "").replace("\r", " ").replace("\n", " ")[:240]
    encoded_filename = base64.urlsafe_b64encode(safe_filename.encode("utf-8")).decode("ascii").rstrip("=")
    signature_headers = _bridge_signature_headers(
        data,
        encoded_filename=encoded_filename,
        ocr=ocr,
    )
    bridge_secret = _normalized_bridge_secret()
    if not signature_headers and not bridge_secret:
        raise KordocParseError("Kordoc runtime is unavailable")
    headers = {
        "content-type": "application/octet-stream",
        "accept": "application/json",
        "x-ncscope-filename-b64": encoded_filename,
        "x-ncscope-ocr": "1" if ocr else "0",
    }
    if signature_headers:
        headers.update(signature_headers)
    elif bridge_secret:
        headers["x-ncscope-kordoc-secret"] = bridge_secret
    try:
        with httpx.Client(
            timeout=httpx.Timeout(timeout, connect=min(10.0, float(timeout))),
            follow_redirects=False,
            trust_env=False,
        ) as client:
            response = client.post(bridge_url, content=data, headers=headers)
    except httpx.TimeoutException as exc:
        raise KordocParseError("Kordoc bridge timed out") from exc
    except (httpx.HTTPError, UnicodeError) as exc:
        raise KordocParseError("Kordoc bridge is unavailable") from exc

    if response.status_code != 200:
        rejection = str(response.headers.get("x-ncscope-bridge-rejection") or "")
        if not rejection:
            try:
                rejection_payload = response.json()
            except (TypeError, ValueError):
                rejection_payload = {}
            if isinstance(rejection_payload, dict):
                rejection = str(rejection_payload.get("reason_code") or "")
        safe_rejection = rejection if re.fullmatch(r"[a-z_]{1,40}", rejection) else "unspecified"
        logger.warning(
            "kordoc_bridge_rejected status=%s auth_mode=%s reason=%s",
            response.status_code,
            "ed25519" if signature_headers else "shared_secret",
            safe_rejection,
        )
        # Do not copy a serverless exception body into the Python response.
        raise KordocParseError("Kordoc bridge rejected the document")
    if len(response.content) > 4 * 1024 * 1024:
        raise KordocParseError("Kordoc bridge response exceeded the safe limit")
    try:
        result = response.json()
    except (TypeError, ValueError) as exc:
        raise KordocParseError("Kordoc bridge returned invalid JSON") from exc
    if not isinstance(result, dict) or result.get("success") is not True:
        raise KordocParseError("Kordoc bridge could not parse the document")
    if str(result.get("parser") or "") != "kordoc":
        raise KordocParseError("Kordoc bridge returned invalid provenance")
    return _stamp_kordoc_result(
        result,
        expected_mode="authenticated_serverless_bridge",
        expected_deployment_url=(
            os.getenv("VERCEL_URL", "").strip()
            or str(urlsplit(bridge_url).hostname or "")
        ),
    )


_KORDOC_WORKER_MARKER = b"\x1eNCSCOPE_KORDOC_WORKER "
_KORDOC_WORKER_MAX_REQUESTS = 100
_KORDOC_WORKER_IDLE_SEC = 540.0
_KORDOC_WORKER_START_TIMEOUT_SEC = 30.0
_KORDOC_WORKER_RETRY_AFTER_SEC = 300.0


class _KordocWorkerFailure(RuntimeError):
    """The persistent worker could not answer; the one-shot process is used."""


class _KordocWorkerTimeout(RuntimeError):
    """The persistent worker did not answer within the parse timeout."""


class _KordocWorker:
    """One long-lived ``kordoc_parse.mjs --serve`` process.

    Spawning Node and importing Kordoc costs about 250-400 ms per document on
    Windows, more than parsing a typical HWP file.  The worker runs the same
    ``parseRequest`` code as the one-shot runner and returns the same JSON
    text, so only the process start-up is shared between documents.
    """

    def __init__(self, node: str, script: Path, *, start_timeout: float) -> None:
        self.node = node
        self.script = script
        self.requests = 0
        self.last_used = time.monotonic()
        self._next_id = 0
        self._lines: queue.Queue[bytes | None] = queue.Queue()
        self._process = subprocess.Popen(
            [node, str(script), "--serve"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=str(script.parents[1]),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        threading.Thread(
            target=self._read_stdout,
            name="kordoc-worker-stdout",
            daemon=True,
        ).start()
        try:
            status, _payload = self._read_response(0, start_timeout)
        except (_KordocWorkerFailure, _KordocWorkerTimeout) as exc:
            self.close()
            raise _KordocWorkerFailure("Kordoc worker did not start") from exc
        if status != b"ready":
            self.close()
            raise _KordocWorkerFailure("Kordoc worker did not start")

    def _read_stdout(self) -> None:
        stream = self._process.stdout
        try:
            if stream is not None:
                for line in iter(stream.readline, b""):
                    if line.startswith(_KORDOC_WORKER_MARKER):
                        self._lines.put(
                            line[len(_KORDOC_WORKER_MARKER) :].rstrip(b"\r\n")
                        )
        except (OSError, ValueError):
            pass
        finally:
            self._lines.put(None)

    def _read_response(self, request_id: int, timeout: float) -> tuple[bytes, bytes]:
        deadline = time.monotonic() + max(0.0, float(timeout))
        expected_id = str(request_id).encode("ascii")
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise _KordocWorkerTimeout("Kordoc worker timed out")
            try:
                line = self._lines.get(timeout=remaining)
            except queue.Empty:
                raise _KordocWorkerTimeout("Kordoc worker timed out") from None
            if line is None:
                raise _KordocWorkerFailure("Kordoc worker exited")
            header_id, _sep, rest = line.partition(b" ")
            status, _sep, payload = rest.partition(b" ")
            if header_id == expected_id:
                return status, payload

    def usable(self, node: str, script: Path) -> bool:
        return (
            self._process.poll() is None
            and self.node == node
            and self.script == script
            and self.requests < _KORDOC_WORKER_MAX_REQUESTS
            and time.monotonic() - self.last_used < _KORDOC_WORKER_IDLE_SEC
        )

    def _write_request(self, line: bytes, deadline: float) -> None:
        """Send one request line, giving up at ``deadline``.

        A pipe write blocks once the worker stops reading.  The write runs on
        a helper thread so the caller can time out; the caller then kills the
        worker, which ends the blocked write with a broken-pipe error.
        """

        stdin = self._process.stdin
        if stdin is None:
            raise _KordocWorkerFailure("Kordoc worker stdin is closed")
        outcome: list[BaseException | None] = []

        def write() -> None:
            try:
                stdin.write(line)
                stdin.flush()
            except BaseException as exc:  # reported to the caller below
                outcome.append(exc)
            else:
                outcome.append(None)

        writer = threading.Thread(target=write, name="kordoc-worker-stdin", daemon=True)
        writer.start()
        writer.join(max(0.0, deadline - time.monotonic()))
        if writer.is_alive() or not outcome:
            raise _KordocWorkerTimeout("Kordoc worker did not read the request in time")
        error = outcome[0]
        if isinstance(error, (OSError, ValueError)):
            raise _KordocWorkerFailure("Kordoc worker stdin is closed") from error
        if error is not None:
            raise error

    def parse(self, payload: dict[str, Any], *, timeout: float) -> bytes:
        # Sending the request and waiting for the answer share one deadline.
        deadline = time.monotonic() + max(0.0, float(timeout))
        self._next_id += 1
        self.requests += 1
        request_id = self._next_id
        line = json.dumps({**payload, "id": request_id}).encode("utf-8") + b"\n"
        self._write_request(line, deadline)
        status, body = self._read_response(request_id, deadline - time.monotonic())
        self.last_used = time.monotonic()
        if status != b"ok":
            raise _KordocWorkerFailure("Kordoc worker could not parse the document")
        return body

    def close(self) -> None:
        process = self._process
        # Kill before closing stdin: a request write blocked on a full pipe
        # holds the stdin buffer lock until the pipe breaks.
        if process.poll() is None:
            process.kill()
        try:
            if process.stdin is not None:
                process.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


_KORDOC_WORKER_LOCK = threading.Lock()
_KORDOC_WORKER: _KordocWorker | None = None
_KORDOC_WORKER_RETRY_AT = 0.0


def _kordoc_worker_enabled() -> bool:
    flag = os.getenv("KORDOC_PERSISTENT_WORKER", "1").strip().casefold()
    return flag not in {"0", "false", "no", "off"}


def _close_kordoc_worker() -> None:
    global _KORDOC_WORKER
    with _KORDOC_WORKER_LOCK:
        worker, _KORDOC_WORKER = _KORDOC_WORKER, None
    if worker is not None:
        worker.close()


atexit.register(_close_kordoc_worker)


def _parse_with_kordoc_worker(
    node: str,
    script: Path,
    payload: dict[str, Any],
    *,
    timeout: float,
    deadline: float | None = None,
) -> bytes | None:
    """Return the worker's stdout JSON, or ``None`` to use a one-shot process.

    A busy worker is never waited for: concurrent requests keep their own
    one-shot process as before.  Any worker failure other than a timeout also
    falls back, so error classification stays with the one-shot runner.
    Worker start-up and parsing only use the time left before ``deadline``
    (``time.monotonic()``), the single budget shared with the one-shot retry.
    """

    global _KORDOC_WORKER, _KORDOC_WORKER_RETRY_AT
    if deadline is None:
        deadline = time.monotonic() + float(timeout)
    if not _kordoc_worker_enabled():
        return None
    if not _KORDOC_WORKER_LOCK.acquire(blocking=False):
        return None
    try:
        worker = _KORDOC_WORKER
        if worker is not None and not worker.usable(node, script):
            _KORDOC_WORKER = None
            worker.close()
            worker = None
        if worker is None:
            if time.monotonic() < _KORDOC_WORKER_RETRY_AT:
                return None
            start_budget = min(
                deadline - time.monotonic(),
                _KORDOC_WORKER_START_TIMEOUT_SEC,
            )
            if start_budget <= 0:
                return None
            try:
                worker = _KordocWorker(node, script, start_timeout=start_budget)
            except (_KordocWorkerFailure, OSError):
                _KORDOC_WORKER_RETRY_AT = time.monotonic() + _KORDOC_WORKER_RETRY_AFTER_SEC
                return None
            _KORDOC_WORKER = worker
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        try:
            return worker.parse(payload, timeout=remaining)
        except _KordocWorkerTimeout:
            _KORDOC_WORKER = None
            worker.close()
            raise KordocParseError(f"Kordoc parsing timed out after {timeout}s") from None
        except _KordocWorkerFailure:
            _KORDOC_WORKER = None
            worker.close()
            return None
    finally:
        _KORDOC_WORKER_LOCK.release()


def _parse_with_local_kordoc(
    data: bytes,
    *,
    filename: str,
    ocr: bool,
    timeout: int,
) -> dict[str, Any]:
    node = shutil.which("node") or shutil.which("node.exe")
    script = Path(__file__).resolve().parents[2] / "scripts" / "kordoc_parse.mjs"
    if not node:
        raise _LocalKordocUnavailable("local Kordoc runtime is unavailable")
    if not script.exists():
        raise _LocalKordocUnavailable("local Kordoc bridge is unavailable")

    payload = {
        "filename": filename,
        "dataBase64": base64.b64encode(data).decode("ascii"),
        "ocr": bool(ocr),
    }
    # One budget covers the whole local parse: worker start-up, worker parsing
    # and the one-shot fallback each get only the time that is left.
    deadline = time.monotonic() + float(timeout)
    stdout = _parse_with_kordoc_worker(
        node,
        script,
        payload,
        timeout=timeout,
        deadline=deadline,
    )
    if stdout is None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise KordocParseError(f"Kordoc parsing timed out after {timeout}s")
        try:
            completed = subprocess.run(
                [node, str(script)],
                input=json.dumps(payload).encode("utf-8"),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=str(script.parents[1]),
                timeout=remaining,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise KordocParseError(f"Kordoc parsing timed out after {timeout}s") from exc
        except OSError as exc:
            raise _LocalKordocUnavailable("local Kordoc process could not start") from exc
        if completed.returncode != 0:
            detail = completed.stderr.decode("utf-8", errors="replace").strip()[-1200:]
            unavailable_markers = (
                "err_module_not_found",
                "cannot find package",
                "cannot find module",
                "module not found",
            )
            if any(marker in detail.casefold() for marker in unavailable_markers):
                raise _LocalKordocUnavailable("local Kordoc module is unavailable")
            raise KordocParseError("Kordoc could not parse the document")
        stdout = completed.stdout
    raw = stdout.decode("utf-8", errors="replace").strip()
    try:
        result = _loads_kordoc_json(raw)
    except json.JSONDecodeError as exc:
        raise KordocParseError("Kordoc returned invalid JSON") from exc
    if not result.get("success", True):
        raise KordocParseError("Kordoc could not parse the document")
    return _stamp_kordoc_result(
        result,
        expected_mode="local_node_subprocess",
    )


def parse_with_kordoc(
    data: bytes,
    filename: str = "",
    ocr: bool = False,
    *,
    allow_remote: bool = True,
) -> dict[str, Any]:
    """Parse with local Kordoc first, using the Vercel bridge only if unavailable."""

    if not data:
        raise KordocParseError("uploaded document is empty")
    timeout = clamp_timeout_to_request_budget(
        _kordoc_timeout_seconds(),
        reserve_sec=5.0,
        minimum_sec=1.0,
    )
    try:
        return _parse_with_local_kordoc(
            data,
            filename=filename,
            ocr=ocr,
            timeout=timeout,
        )
    except _LocalKordocUnavailable:
        if not allow_remote:
            raise KordocParseError(
                "local Kordoc runtime is unavailable and remote parsing is disabled"
            ) from None
        if not (os.getenv("KORDOC_BRIDGE_URL", "").strip() or os.getenv("VERCEL_URL", "").strip()):
            raise KordocParseError("Kordoc runtime is unavailable") from None
        return _parse_with_remote_kordoc(
            data,
            filename=filename,
            ocr=ocr,
            timeout=timeout,
        )


def _parser_provenance(parsed: dict[str, Any]) -> dict[str, Any]:
    """Return a whitelisted parser label for public review payloads."""

    metadata = parsed.get("metadata") if isinstance(parsed.get("metadata"), dict) else {}
    raw_parser = str(parsed.get("parser") or "").strip().casefold().replace("-", "_")
    fallback = str(metadata.get("fallback") or "").strip().casefold().replace("-", "_")
    fallback_map = {
        "pdf_text": "pdf_text_fallback",
        "hwp_text": "hwp_text_fallback",
        "hwpx_text": "hwpx_text_fallback",
    }
    parser = fallback_map.get(fallback, raw_parser)
    if parser not in _SAFE_PARSER_NAMES:
        parser = "unknown"
    provenance = {"parser": parser}
    version = str(parsed.get("parser_version") or "").strip()
    if parser == "kordoc" and re.fullmatch(r"\d+\.\d+\.\d+", version):
        provenance["parser_version"] = version
    executions = parsed.get("parser_executions")
    if not isinstance(executions, list):
        execution = parsed.get("parser_execution")
        executions = [execution] if isinstance(execution, dict) else []
    safe_executions = [dict(row) for row in executions if isinstance(row, dict)]
    if not safe_executions and parser == "plain_text":
        safe_executions = [
            {
                "schema_version": "ncscope_parser_execution_v1",
                "role": "selected",
                "parser": parser,
                "mode": "builtin_plain_text",
                "build_identity": {"kind": "python_runtime_bundle"},
            }
        ]
    if not safe_executions and parser in {
        "pdf_text_fallback",
        "hwp_text_fallback",
        "hwpx_text_fallback",
    }:
        safe_executions = [
            {
                "schema_version": "ncscope_parser_execution_v1",
                "role": "selected",
                "parser": parser,
                "mode": "local_text_fallback",
                "build_identity": {"kind": "python_runtime_bundle"},
            }
        ]
    if safe_executions:
        provenance["parser_executions"] = safe_executions
    return provenance


_SIDE_BY_SIDE_SECTIONS = frozenset(
    {"duties", "qualifications", "preferences", "knowledge", "skills", "attitudes"}
)


def _side_by_side_values(cells: list[str]) -> list[tuple[str, str]]:
    """Read "담당업무 | 값 | 자격요건 | 값" rows; empty when the row is not one."""

    labels = [(i, section) for i, cell in enumerate(cells) if (section := _section_for_label(cell))]
    if len(labels) < 2 or any(section not in _SIDE_BY_SIDE_SECTIONS for _, section in labels):
        return []
    ends = [index for index, _ in labels[1:]] + [len(cells)]
    pairs = [
        (section, " ".join(cells[index + 1 : end]).strip())
        for (index, section), end in zip(labels, ends)
    ]
    # Labels next to each other are column headings, not label/value pairs.
    return pairs if all(value for _, value in pairs) else []


def structure_job_description(parsed: dict[str, Any], filename: str = "") -> dict[str, Any]:
    markdown = str(parsed.get("markdown") or "")
    _validate_html_table_document_budget(markdown)
    _validate_markdown_table_document_budget(markdown)
    provenance = _parser_provenance(parsed)
    sections: dict[str, list[dict[str, Any]]] = {key: [] for key in _SECTION_ALIASES}
    section_text_keys: dict[str, set[str]] = {key: set() for key in _SECTION_ALIASES}
    section_items_by_key: dict[str, dict[str, dict[str, Any]]] = {
        key: {} for key in _SECTION_ALIASES
    }
    current: str | None = None
    active_ability_detail = ""
    # The filename is useful evidence when a sparse/partially parsed document
    # still declares itself to be a 직무기술서. It must never create an NCS
    # candidate, but it lets the review UI distinguish "no explicit detail"
    # from an unclassified empty state.
    diagnostic_lines: list[str] = [value for value in (filename, markdown) if value]

    def add(section: str, text: str, block: dict[str, Any] | None = None, line: int = 0) -> None:
        nonlocal active_ability_detail
        if section == "ability_units":
            ability_text = re.sub(r"\s*\|\s*", " ", str(text or ""))
            entries = _split_ability_unit_entries(ability_text)
            items = []
            for entry in entries:
                detail_hint = str(entry.get("detail_hint") or "").strip()
                if detail_hint:
                    active_ability_detail = detail_hint
                items.append(
                    (
                        str(entry.get("text") or "").strip(),
                        active_ability_detail,
                        str(entry.get("ordinal") or "").strip(),
                    )
                )
        else:
            active_ability_detail = ""
            items = [
                (item, "", "")
                for item in _split_items(
                    text, normalize_nfkc=section != "ncs_detail"
                )
            ]
        for item, detail_hint, ordinal in items:
            # "[담당업무]" leaves only its closing bracket behind.
            if not any(char.isalnum() for char in item):
                continue
            item_key = _norm(item) or item
            if item_key in section_text_keys[section]:
                continue
            evidence = _evidence(item, block=block, line=line)
            if detail_hint:
                evidence["embedded_ncs_detail"] = detail_hint
            if ordinal:
                evidence["ability_unit_ordinal"] = ordinal
            sections[section].append(evidence)
            section_text_keys[section].add(item_key)
            section_items_by_key[section][item_key] = evidence

    lines = markdown.splitlines()
    for line_no, raw_line in enumerate(lines, start=1):
        line = raw_line.strip()
        if not line:
            continue
        lowered_line = line.lower()
        if lowered_line.startswith("<table"):
            current = None
            active_ability_detail = ""
            continue
        if lowered_line.startswith(("<tr", "</table", "</tr")):
            continue
        cleaned_line = _clean_text(line)
        if re.fullmatch(r"(?:페이지\s*)?\d+(?:\s*/\s*\d+)?", cleaned_line, flags=re.IGNORECASE):
            continue
        if (
            cleaned_line.startswith("※")
            and "본 직무수행 내용" in cleaned_line
            and "NCS" in cleaned_line.upper()
        ):
            current = None
            continue
        cells = _split_table_row(line)
        if cells:
            if _is_separator_row(cells):
                continue
            pairs = _side_by_side_values(cells)
            if pairs:
                for current, value in pairs:
                    add(current, value, line=line_no)
                continue
            label_index = next((i for i, cell in enumerate(cells) if _section_for_label(cell)), -1)
            if label_index >= 0:
                current = _section_for_label(cells[label_index])
                if current and len(cells) > label_index + 1:
                    separator = "; " if current == "ability_units" else " "
                    if current == "ability_units":
                        cells = _split_table_row(line, preserve_blank_lines=True)
                    add(current, separator.join(cells[label_index + 1 :]), line=line_no)
                continue
        heading_text = re.sub(r"^#{1,6}\s*", "", line)
        heading_text = re.sub(
            r"^(?:[-*•○●□■▪▫◦ㅇ¡]+\s*)+",
            "",
            heading_text,
        )
        heading_text = re.sub(r"^(?:\d+[.)]|[가-힣][.)])\s*", "", heading_text)
        marked = re.split(r"[\[【<＜〈(（]\s*(지식|기술|태도)\s*[\]】>＞〉)）]\s*:?", heading_text)
        if len(marked) > 1 and not marked[0].strip() and (
            # "(기술)" under 자격요건 names a job group, not the skills section.
            marked[1] == "지식" or current in {"ability_units", "knowledge", "skills", "attitudes"}
        ):
            for name, value in zip(marked[1::2], marked[2::2]):
                current = {"지식": "knowledge", "기술": "skills", "태도": "attitudes"}[name]
                if value.strip():
                    add(current, value.strip(), line=line_no)
            continue
        bracketed = re.match(r"^[\[【<＜〈]\s*([^\]】>＞〉]{2,20}?)\s*[\]】>＞〉]\s*(.*)$", heading_text)
        if bracketed and _section_for_label(bracketed[1]):
            heading_text = f"{bracketed[1]} {bracketed[2]}".strip()
        transitions = _split_inline_section_transitions(heading_text)
        if transitions:
            prefix, segments = transitions
            if prefix:
                prefixed = _section_prefix_for_text(prefix)
                if prefixed:
                    current, remainder = prefixed
                    if remainder:
                        add(current, remainder, line=line_no)
                elif current:
                    add(current, prefix, line=line_no)
            for section, remainder in segments:
                current = section
                if remainder:
                    add(section, remainder, line=line_no)
            continue
        prefixed = _section_prefix_for_text(heading_text)
        if prefixed:
            current, remainder = prefixed
            if remainder:
                add(current, remainder, line=line_no)
            continue
        heading = _section_for_label(heading_text)
        if heading:
            current = heading
            remainder = re.sub(
                r"^.*?(?:수행업무|직무수행내용|주요업무|담당업무|직무내용|수행내용|담당직무|"
                r"지원자격|자격요건|응시자격|필수자격|자격기준|지원요건|응시요건|우대사항|우대조건|"
                r"가점사항|우대요건|필요지식|필요기술|직무수행태도|수행태도|직업기초능력|세분류)\s*[:：-]?\s*",
                "",
                line,
            )
            if _norm(remainder) != _norm(line):
                add(heading, remainder, line=line_no)
            continue
        if line.startswith("#"):
            current = None
            continue
        if current:
            add(current, line, line=line_no)

    # Some Kordoc versions expose table blocks more faithfully than markdown.
    def visit(block: Any) -> None:
        if not isinstance(block, dict):
            return
        block_type = str(block.get("type") or "").lower()
        if block_type == "table":
            table = block.get("table") if isinstance(block.get("table"), dict) else block
            rows = table.get("cells") if isinstance(table.get("cells"), list) else table.get("rows") or []
            if isinstance(rows, list):
                classification_context = False
                for row in rows:
                    row_cells = row if isinstance(row, list) else row.get("cells", []) if isinstance(row, dict) else []
                    values = [
                        _clean_text(_block_text(cell), normalize_nfkc=False)
                        for cell in row_cells
                    ]
                    if any(values):
                        diagnostic_lines.append("| " + " | ".join(values) + " |")
                    if values and _norm(values[0]) == _norm("직무단위"):
                        for raw_value in values[1:]:
                            hierarchy_detail = _exact_detail_from_job_unit_hierarchy(
                                raw_value
                            )
                            if hierarchy_detail:
                                add("ncs_detail", hierarchy_detail, block=block)
                    classification_context = classification_context or _row_contains_classification_marker(values)
                    if _row_declares_no_ncs_mapping(values):
                        continue
                    pairs = _side_by_side_values(values)
                    if pairs:
                        for section, value in pairs:
                            add(section, value, block=block)
                        continue
                    label_index = next((i for i, cell in enumerate(values) if _section_for_label(cell)), -1)
                    abbreviated_detail = False
                    if label_index < 0 and classification_context:
                        label_index = next(
                            (i for i, cell in enumerate(values) if _is_abbreviated_detail_label(cell)),
                            -1,
                        )
                        abbreviated_detail = label_index >= 0
                    if label_index >= 0:
                        section = "ncs_detail" if abbreviated_detail else _section_for_label(values[label_index])
                        if section:
                            if section == "ncs_detail":
                                # Preserve Kordoc's table-cell boundary. Joining
                                # numbered detail cells shifts the next ordinal
                                # onto the previous label and splits multiline
                                # parenthesized labels into false candidates.
                                for value in values[label_index + 1 :]:
                                    if _is_detail_value_stop_label(value):
                                        break
                                    add(section, re.sub(r"\s+", " ", value), block=block)
                            elif section == "ability_units":
                                # Each source cell is a separate list. A space
                                # would concatenate its last name with the
                                # next cell's first name in fallback evidence.
                                ability_values = [
                                    _clean_text(_block_text(cell), normalize_nfkc=False, preserve_blank_lines=True)
                                    for cell in row_cells[label_index + 1 :]
                                ]
                                add(section, "; ".join(ability_values), block=block)
                            else:
                                add(section, " ".join(values[label_index + 1 :]), block=block)
        for child_key in ("children", "blocks", "rows", "cells"):
            children = block.get(child_key)
            if isinstance(children, list):
                for child in children:
                    visit(child)

    for block in parsed.get("blocks") or []:
        visit(block)

    # Keep the established, conservative detail recognizer authoritative. The
    # coordinate extractor may locate many label/value pairs, but it must not
    # promote a nearby duty, ability unit, or an explicit "no mapping" row to
    # an NCS detail merely because it occupies the expected table column.
    detached_detail_items = _recover_detached_table_detail_records(parsed)
    explicit_detail_candidates = _dedup_detail_candidates(
        [
            *_extract_ncs_detail_candidates(markdown),
            *_plain_classification_detail_candidates(markdown),
            *_flattened_plain_classification_detail_candidates(markdown),
            *(item["text"] for item in detached_detail_items),
            *(item["text"] for item in sections["ncs_detail"] if not item.get("line")),
        ]
    )
    explicit_detail_candidates = _reconcile_ksa_detail_columns(parsed, markdown, explicit_detail_candidates)
    positioned_items, table_scopes = _extract_positioned_table_evidence(
        parsed,
        markdown,
        valid_detail_candidates=explicit_detail_candidates,
    )
    positioned_items.extend(detached_detail_items)
    positioned_ability_keys = {
        (
            _norm(item.get("text")),
            _scope_label_key(item.get("embedded_ncs_detail")),
        )
        for item in positioned_items
        if item.get("section") == "ability_units"
    }
    for recovered in _flattened_numbered_ability_records(
        markdown,
        explicit_detail_candidates,
    ):
        recovered_key = (
            _norm(recovered.get("text")),
            _scope_label_key(recovered.get("embedded_ncs_detail")),
        )
        if recovered_key in positioned_ability_keys:
            continue
        positioned_items.append(recovered)
        positioned_ability_keys.add(recovered_key)
    for positioned in positioned_items:
        section = str(positioned.get("section") or "")
        if section not in sections:
            continue
        text = str(positioned.get("text") or "").strip()
        if not text:
            continue
        text_key = _norm(text) or text
        existing = section_items_by_key[section].get(text_key)
        positional_evidence = {
            key: positioned[key]
            for key in (
                "source",
                "page",
                "table_index",
                "layout",
                "label",
                "label_cell",
                "value_cell",
                "raw_cell_text",
                "embedded_ncs_detail",
                "header_path",
                "scope",
                "bbox",
                "table_bbox",
            )
            if positioned.get(key) is not None
        }
        if existing is not None:
            # Enrich the established observation with coordinates without
            # changing its parser provenance. Existing clients and review
            # rules distinguish the original ``kordoc`` source from the
            # coordinate-only table projection.
            for key, value in positional_evidence.items():
                if key in {"source", "page"}:
                    continue
                if key not in existing or existing.get(key) is None or existing.get(key) == "":
                    existing[key] = value
            if not existing.get("page") and positional_evidence.get("page"):
                existing["page"] = positional_evidence["page"]
        else:
            evidence = {"text": text, **positional_evidence}
            sections[section].append(evidence)
            section_text_keys[section].add(text_key)
            section_items_by_key[section][text_key] = evidence

    detail_candidates = list(explicit_detail_candidates)
    detail_source = "explicit" if detail_candidates else ""
    if not detail_candidates:
        detail_candidates = _extract_contextual_ncs_detail_candidates(markdown)
        detail_source = "contextual" if detail_candidates else ""
    detail_candidate_evidence = _detail_candidate_evidence(detail_candidates, sections, markdown, detail_source)
    _mark_ncs_undeveloped_span_details(detail_candidate_evidence, markdown)
    self_developed_details = [
        str(row.get("detail") or "").strip()
        for row in detail_candidate_evidence
        if row.get("mapping_state") == "source_declared_self_developed"
        and str(row.get("detail") or "").strip()
    ]
    absence_diagnostics = {} if detail_candidates else _ncs_detail_absence_diagnostics("\n".join(diagnostic_lines))
    if not detail_candidates:
        warning_codes = {
            str(warning.get("code") or "").strip()
            for warning in (parsed.get("warnings") or [])
            if isinstance(warning, dict)
        }
        if "NEEDS_OCR" in warning_codes and "OCR_APPLIED" not in warning_codes:
            absence_diagnostics = {
                **absence_diagnostics,
                "reason": "ocr_required_extraction_failure",
                "state": "ocr_required_without_ocr_output",
                "evidence": "Kordoc warning NEEDS_OCR without OCR_APPLIED",
            }
        elif not str(markdown or "").strip() and not absence_diagnostics.get("reason"):
            absence_diagnostics = {
                **absence_diagnostics,
                "reason": "empty_document_extraction_failure",
                "state": "empty_parser_output",
                "evidence": "Kordoc returned empty markdown",
            }

    # Prefer coordinate-backed ability-unit cells over the earlier flattened
    # markdown observation. A Kordoc table can contain several unit cells; the
    # flattened section reader may also retain their joined surface as one
    # extra value, which is not safe for an exact NCS unit lookup.
    positioned_ability_units: list[str] = []
    positioned_ability_unit_keys: set[str] = set()
    ability_units_by_detail: dict[str, list[str]] = {}
    ability_unit_keys_by_detail: dict[str, set[str]] = {}
    for item in positioned_items:
        if item.get("section") != "ability_units":
            continue
        value = str(item.get("text") or "").strip()
        value_key = _norm(value)
        if value and value_key and value_key not in positioned_ability_unit_keys:
            positioned_ability_units.append(value)
            positioned_ability_unit_keys.add(value_key)
        scope = item.get("scope") if isinstance(item.get("scope"), dict) else {}
        scoped_details = [
            str(detail or "").strip()
            for detail in (scope.get("ncs_details") or [])
            if str(detail or "").strip()
        ]
        embedded_matches, embedded_scope_source = _exact_detail_hint_matches(
            item.get("embedded_ncs_detail"),
            detail_candidates,
        )
        if embedded_matches:
            # An explicit ``(detail)`` prefix in the source cell is stronger
            # evidence than a positional scope inherited from a malformed or
            # flattened table.  Require normalized-exact membership in the
            # document's extracted detail set; never use fuzzy matching.
            positional_details = list(scoped_details)
            scoped_details = embedded_matches
            scope_conflict = {
                _scope_label_key(detail) for detail in positional_details
            } != {_scope_label_key(detail) for detail in embedded_matches}
            item["scope"] = {
                **scope,
                "ncs_details": embedded_matches,
                "status": "single_detail" if len(embedded_matches) == 1 else "multi_detail",
                "review_required": len(embedded_matches) != 1,
                "source": embedded_scope_source,
                "positional_ncs_details": positional_details,
                "positional_scope_conflict": scope_conflict and bool(positional_details),
            }
        else:
            contextual_matches: list[str] = []
            label_column = int((item.get("label_cell") or {}).get("column") or 0)
            for context_cell in item.get("row_context_cells") or []:
                if not isinstance(context_cell, dict):
                    continue
                if int(context_cell.get("column") or 0) >= label_column:
                    continue
                context_label = _clean_detail_candidate_text(
                    str(context_cell.get("text") or "")
                )
                context_key = _scope_label_key(context_label)
                for detail in detail_candidates:
                    if (
                        context_key
                        and _scope_label_key(detail) == context_key
                        and detail not in contextual_matches
                    ):
                        contextual_matches.append(detail)
            if contextual_matches:
                positional_details = list(scoped_details)
                scoped_details = contextual_matches
                item["scope"] = {
                    **scope,
                    "ncs_details": contextual_matches,
                    "status": "single_detail"
                    if len(contextual_matches) == 1
                    else "multi_detail",
                    "review_required": len(contextual_matches) != 1,
                    "source": "coordinate_row_exact_detail_context",
                    "positional_ncs_details": positional_details,
                    "positional_scope_conflict": bool(positional_details),
                }
        if len(scoped_details) != 1:
            continue
        detail_key = scoped_details[0]
        bucket = ability_units_by_detail.setdefault(detail_key, [])
        bucket_keys = ability_unit_keys_by_detail.setdefault(detail_key, set())
        if value and value_key not in bucket_keys:
            bucket.append(value)
            bucket_keys.add(value_key)
    ability_unit_names: list[str] = []
    ability_name_keys: set[str] = set()
    for value in [
        *positioned_ability_units,
        *(str(item.get("text") or "") for item in sections["ability_units"]),
    ]:
        value = str(value or "").strip()
        value_key = _norm(value)
        if not value or not value_key or value_key in ability_name_keys:
            continue
        ability_name_keys.add(value_key)
        ability_unit_names.append(value)
    for item in sections["ability_units"]:
        value = str(item.get("text") or "").strip()
        value_key = _norm(value)
        embedded_matches, _embedded_scope_source = _exact_detail_hint_matches(
            item.get("embedded_ncs_detail"),
            detail_candidates,
        )
        if len(embedded_matches) != 1:
            continue
        detail_key = embedded_matches[0]
        bucket = ability_units_by_detail.setdefault(detail_key, [])
        bucket_keys = ability_unit_keys_by_detail.setdefault(detail_key, set())
        if value and value_key not in bucket_keys:
            bucket.append(value)
            bucket_keys.add(value_key)
    return {
        "filename": filename,
        **provenance,
        "review_required": True,
        "sections": sections,
        "fields": {
            "duties": [item["text"] for item in sections["duties"]],
            "qualifications": [item["text"] for item in sections["qualifications"]],
            "preferences": [item["text"] for item in sections["preferences"]],
            "knowledge": [item["text"] for item in sections["knowledge"]],
            "skills": [item["text"] for item in sections["skills"]],
            "attitudes": [item["text"] for item in sections["attitudes"]],
            "basic_competencies": [item["text"] for item in sections["basic_competencies"]],
            "ability_units": ability_unit_names,
            "ability_units_by_detail": ability_units_by_detail,
            "ncs_detail_candidates": detail_candidates,
            "ncs_detail_source": detail_source,
            "ncs_detail_candidate_evidence": detail_candidate_evidence,
            "ncs_self_developed_detail_candidates": self_developed_details,
            "ncs_detail_absence_reason": "" if detail_candidates else str(absence_diagnostics.get("reason") or ""),
            "ncs_detail_absence_state": "" if detail_candidates else str(absence_diagnostics.get("state") or ""),
            "ncs_detail_absence_evidence": "" if detail_candidates else str(absence_diagnostics.get("evidence") or ""),
            "ncs_detail_absence_filtered_candidate_reason": ""
            if detail_candidates
            else str(absence_diagnostics.get("filtered_candidate_reason") or ""),
            "ncs_detail_absence_saw_ncs_table": bool(absence_diagnostics.get("saw_ncs_table")) if not detail_candidates else False,
            "ncs_detail_absence_saw_detail_header": bool(absence_diagnostics.get("saw_detail_header"))
            if not detail_candidates
            else False,
            "ncs_detail_absence_blank_or_dash_detail_cell": bool(absence_diagnostics.get("blank_or_dash_detail_cell"))
            if not detail_candidates
            else False,
            "ncs_detail_absence_declared_no_mapping": bool(absence_diagnostics.get("declared_no_mapping"))
            if not detail_candidates
            else False,
            "positioned_items": positioned_items,
            "table_scopes": table_scopes,
            "table_coordinate_contract": {
                "index_base": 0,
                "coordinates": "logical_grid_after_rowspan_colspan_expansion",
                "origin_coordinates_preserved": True,
                "automatic_scope_requires_single_detail": True,
            },
        },
        "document": {
            "metadata": parsed.get("metadata") or {},
            "outline": parsed.get("outline") or [],
            "warnings": parsed.get("warnings") or [],
            "qualitySummary": parsed.get("qualitySummary"),
            "pageQuality": parsed.get("pageQuality") or [],
            "markdown": markdown,
        },
    }


# Kordoc 4.24.1 maps the symbol-font bullet U+F0FA to U+1F8AD (Wingdings
# table); both forms are the same bullet.
_BULLET_CHARS = "•○●□■▪▫◦ㅇ⚪¡\uf0fa\U0001F8AD"
_FINAL_UNIT_ROWS_BY_CODE: dict[str, dict[str, Any]] | None = None
_ORIGINAL_EXTRACT_POSITIONED_TABLE_EVIDENCE = _base_extract_positioned_table_evidence


def _final_unit_rows_by_code() -> dict[str, dict[str, Any]]:
    global _FINAL_UNIT_ROWS_BY_CODE
    if _FINAL_UNIT_ROWS_BY_CODE is not None:
        return _FINAL_UNIT_ROWS_BY_CODE
    catalog_path = Path(__file__).resolve().parents[1] / "data" / "ncs_unit_catalog.json"
    rows: dict[str, dict[str, Any]] = {}
    try:
        payload = json.loads(catalog_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        _FINAL_UNIT_ROWS_BY_CODE = rows
        return _FINAL_UNIT_ROWS_BY_CODE
    ambiguous_bases: set[str] = set()
    for row in payload.get("units") or []:
        if not isinstance(row, dict):
            continue
        code = str(row.get("code") or "").strip()
        if code:
            rows[code] = row
        base_code = str(row.get("base_code") or "").strip()
        if not re.fullmatch(r"\d{10}", base_code) or base_code in ambiguous_bases:
            continue
        existing = rows.get(base_code)
        if existing and str(existing.get("code") or "") != code:
            rows.pop(base_code, None)
            ambiguous_bases.add(base_code)
        else:
            rows[base_code] = row
    _FINAL_UNIT_ROWS_BY_CODE = rows
    return _FINAL_UNIT_ROWS_BY_CODE


def _final_clean_ability_text(value: str) -> str:
    text = str(value or "").strip()
    text = re.sub(r"^[\s\-*•○●□■▪▫◦ㅇ⚪¡\uf0fa]+", "", text)
    text = re.sub(r"[\s\-*•○●□■▪▫◦ㅇ⚪¡\uf0fa]+$", "", text)
    text = re.sub(r"(?<=[가-힣A-Za-z])[ㆍᆞ](?=[가-힣A-Za-z])", "", text)
    text = re.sub(r"\s+[·ㆍᆞ]$", "", text)
    text = re.sub(r"\s+등$", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _split_numbered_item_by_safe_commas(
    text: str,
    *,
    ordinal: str,
) -> list[dict[str, str]]:
    parts = [_final_clean_ability_text(part) for part in _split_top_level_commas(text)]
    parts = [part for part in parts if part]
    if len(parts) <= 1:
        return [{"text": _final_clean_ability_text(text), "ordinal": ordinal}]
    if len(parts) > 4 or any(len(part) > 120 for part in parts):
        return [{"text": _final_clean_ability_text(text), "ordinal": ordinal}]
    official_keys = _official_ncs_unit_name_keys()
    first_is_exact = _norm(parts[0]) in official_keys
    all_exact = all(_norm(part) in official_keys for part in parts)
    qualified_tail = all("(" in part and ")" in part for part in parts[1:])
    if all_exact:
        return [{"text": part, "ordinal": ordinal} for part in parts]
    if first_is_exact and qualified_tail:
        return [{"text": parts[0], "ordinal": ordinal}] + [
            {"text": part, "ordinal": ""} for part in parts[1:]
        ]
    return [{"text": _final_clean_ability_text(text), "ordinal": ordinal}]


def _split_joined_official_names(text: str) -> list[str]:
    """Split "인사기획·인력채용" only when every piece is an official unit name of its own."""
    official_keys = _official_ncs_unit_name_keys()
    pieces = [piece.strip() for piece in re.split(r"[·‧∙ㆍᆞ･/]", text)]
    if len(pieces) < 2 or _norm(text) in official_keys:
        return [text]
    return pieces if all(_norm(piece) in official_keys for piece in pieces) else [text]


def _split_numbered_ability_units(value: str) -> list[dict[str, str]]:
    # Keep line starts until markers have been checked; flattening whitespace
    # first makes an embedded customer number indistinguishable from a code.
    text = "\n".join(
        _final_clean_ability_text(line)
        for line in str(value or "").strip(" ,;").splitlines()
    )
    if not text:
        return []
    marker = re.compile(
        r"(?<!\d)(?:(?i:NCS)\s*)?(?:(?P<code>\d{10}(?:_?\d{2}v\d+)?)\s*[.)]\s*|"
        r"(?P<number>\d{1,2})\s*(?:[.)]\s*|\s+(?=[A-Za-z가-힣])))"
    )
    matches: list[re.Match[str]] = []
    for match in marker.finditer(text):
        if match.group("code"):
            prefix = text[:match.start()]
            explicit_start = not prefix.strip() or bool(re.search(r"[\n,;；|]\s*$", prefix))
            # Flat PDF code lists can lose their separators. An exact complete
            # preceding label and another code in the same detail establish
            # the next item start; an embedded number alone never does.
            coded_list_continuation = bool(
                matches and matches[0].group("code")
                and not text[:matches[0].start()].strip()
                and prefix and prefix[-1].isspace()
                and match.group("code")[:8] == matches[0].group("code")[:8]
                and _norm(text[matches[-1].end():match.start()]) in _official_ncs_unit_name_keys()
            )
            if not explicit_start and not coded_list_continuation:
                continue
        matches.append(match)
    if not matches:
        comma_parts = [_final_clean_ability_text(part) for part in _split_top_level_commas(text)]
        comma_parts = [part for part in comma_parts if part]
        official_keys = _official_ncs_unit_name_keys()
        # A long cell is still a list when at least half of it is NCS unit names.
        mostly_names = 2 * sum(_norm(part) in official_keys for part in comma_parts) >= len(comma_parts)
        if not (
            len(comma_parts) > 1
            and (len(text) <= 240 or mostly_names)
            and all(len(part) <= 80 for part in comma_parts)
        ):
            comma_parts = [text]
        return [
            {"text": name, "ordinal": ""}
            for part in comma_parts
            for name in _split_joined_official_names(part)
        ]

    output: list[dict[str, str]] = []
    prefix = _final_clean_ability_text(text[: matches[0].start()].strip(" ,;"))
    if prefix and len(prefix) <= 80:
        output.append({"text": prefix, "ordinal": ""})
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        item = _final_clean_ability_text(text[match.end() : end].strip(" ,;"))
        if not item:
            continue
        number = match.group("number")
        ordinal = number.zfill(2) if number else ""
        output.extend(_split_numbered_item_by_safe_commas(item, ordinal=ordinal))
    return output


def _legacy_split_ability_unit_entries_final_v1(value: str) -> list[dict[str, str]]:
    text = _clean_text(value, normalize_nfkc=False)
    if not text:
        return []
    text = re.sub(
        r"(?<!\d)(\d{10}(?:_[0-9A-Za-z]+)?\s*[.)])\s*\n+\s*(?=[A-Za-z가-힣])",
        r"\1 ",
        text,
    )
    if len(
        re.findall(
            r"(?<!\d)\d{1,2}\s*(?:[.)]\s*|\s+(?=[A-Za-z가-힣]))",
            text,
        )
    ) >= 2:
        text = re.sub(r"\s*\n+\s*", " ", text)
    bullet_class = re.escape(_BULLET_CHARS)
    chunks = re.split(
        rf"\n+|[;；]+|(?=\s*[{bullet_class}]\s*(?:\(|\d{{1,2}}\s*[.)]|[A-Za-z가-힣]))|(?=\s+\([^\n]{{1,80}}\)\s*\d{{1,2}}(?:[.)]|\s))",
        text,
    )
    output: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    active_detail = ""
    for chunk in chunks:
        chunk = re.sub(rf"^(?:[-*{bullet_class}]+\s*)+", "", chunk).strip()
        if not chunk:
            continue
        detail_hint, body = _leading_parenthetical(chunk)
        if detail_hint:
            active_detail = detail_hint
            chunk = body
        for numbered_item in _split_numbered_ability_units(chunk):
            item = _final_clean_ability_text(
                _strip_full_ncs_code_prefix(str(numbered_item.get("text") or ""))
            )
            if not item or item in {"-", "?대떦?놁쓬", "?놁쓬", "誘멸컻諛?"}:
                continue
            key = (_norm(active_detail), _norm(item))
            if key in seen:
                continue
            seen.add(key)
            output.append(
                {
                    "text": item,
                    "detail_hint": active_detail,
                    "ordinal": str(numbered_item.get("ordinal") or "").strip(),
                }
            )
    return output


def _recover_code_anchored_ability_records(
    parsed: dict[str, Any],
    markdown: str,
    *,
    valid_detail_candidates: list[str] | None = None,
) -> list[dict[str, Any]]:
    by_code = _final_unit_rows_by_code()
    valid_detail_keys = {
        _scope_label_key(detail)
        for detail in valid_detail_candidates or []
        if _scope_label_key(detail)
    }
    if not by_code or not valid_detail_keys:
        return []
    recovered: list[dict[str, Any]] = []
    seen: set[tuple[int, int, str]] = set()
    native_identities: set[tuple[str, str]] = set()
    training_label_keys = {_norm("필요교육"), _norm("직무교육과정")}
    for table_index, block in enumerate(_iter_kordoc_table_blocks(parsed)):
        rows = _block_table_rows(block)
        page = int(block.get("pageNumber", block.get("page", 0)) or 0)
        table_texts = [
            _clean_text(_block_text(cell), normalize_nfkc=False)
            for raw_row in rows
            for cell in (
                raw_row
                if isinstance(raw_row, (list, tuple))
                else raw_row.get("cells", [])
                if isinstance(raw_row, dict)
                else []
            )
        ]
        if not any(_norm(text) in training_label_keys for text in table_texts) and not _has_detached_training_header(parsed, block):
            continue
        for row_index, raw_row in enumerate(rows):
            cells = (
                raw_row
                if isinstance(raw_row, (list, tuple))
                else raw_row.get("cells", [])
                if isinstance(raw_row, dict)
                else []
            )
            texts = [
                _clean_text(_block_text(cell), normalize_nfkc=False)
                for cell in cells
            ]
            if not any(texts):
                continue
            for cell_index, text in enumerate(texts):
                source_text = _block_text(cells[cell_index])
                code_match = re.search(
                    r"(?<!\d)(?P<base>\d{10})(?:(?:_)?\d{2}v\d+)?(?!\w)",
                    source_text,
                    flags=re.IGNORECASE,
                )
                if not code_match:
                    continue
                unit = by_code.get(code_match.group(0)) or by_code.get(
                    code_match.group("base")
                )
                if not unit:
                    continue
                unit_name = str(unit.get("name") or "").strip()
                detail_name = str(unit.get("detail_name") or "").strip()
                detail_key = _scope_label_key(detail_name)
                if detail_key not in valid_detail_keys:
                    continue
                candidate_indexes = list(
                    range(cell_index + 1, min(len(texts), cell_index + 3))
                ) or list(range(len(texts)))
                matched_name = ""
                matched_name_cell_index = -1
                for candidate_cell_index in candidate_indexes:
                    candidate = texts[candidate_cell_index]
                    candidate_name = _final_clean_ability_text(
                        re.sub(r"^\d{1,2}[.)]\s*", "", candidate).strip()
                    )
                    if _norm(candidate_name) == _norm(unit_name):
                        matched_name = candidate_name
                        matched_name_cell_index = candidate_cell_index
                        break
                if not matched_name or matched_name_cell_index < 0:
                    continue
                record_key = (page, table_index, str(unit.get("code") or ""))
                if record_key in seen:
                    continue
                seen.add(record_key)
                native_identities.add((detail_key, str(unit.get("code") or "")))
                recovered.append(
                    {
                        "section": "ability_units",
                        "text": unit_name,
                        "raw_cell_text": matched_name,
                        "source": "kordoc_code_anchored_training_recovery",
                        "coordinate_source": "kordoc_table",
                        "page": page,
                        "table_index": table_index,
                        "layout": "code_anchored_training_row",
                        "label": "직무교육과정",
                        "embedded_ncs_detail": detail_name,
                        "source_unit_code": code_match.group(0),
                        "resolved_unit_code": str(unit.get("code") or ""),
                        "ability_unit_ordinal": re.sub(r"^(\d{1,2}).*$", r"\1", matched_name)
                        if re.match(r"^\d{1,2}[.)]", matched_name)
                        else "",
                        "label_cell": {
                            "row": row_index,
                            "column": max(0, cell_index - 1),
                            "row_span": 1,
                            "column_span": 1,
                        },
                        "value_cell": {
                            "row": row_index,
                            "column": matched_name_cell_index,
                            "row_span": 1,
                            "column_span": 1,
                        },
                        "row_context_cells": [
                            {
                                "text": cell_text,
                                "column": idx,
                                "row_span": 1,
                                "column_span": 1,
                            }
                            for idx, cell_text in enumerate(texts)
                            if cell_text
                        ],
                        "scope": {
                            "job_fields": [],
                            "ncs_details": [detail_name] if detail_name else [],
                            "status": "single_detail" if detail_name else "unscoped",
                            "review_required": not bool(detail_name),
                            "source": "code_anchored_training_row",
                        },
                        "header_path": [detail_name, "직무교육과정"] if detail_name else ["직무교육과정"],
                    }
                )
    table_pattern = re.compile(r"(?is)<table\b[^>]*>(?P<body>.*?)</table>")
    row_pattern = re.compile(r"(?is)<tr\b[^>]*>(?P<body>.*?)</tr>")
    cell_pattern = re.compile(r"(?is)<t[dh]\b[^>]*>(?P<body>.*?)</t[dh]>")
    base_table_index = len(list(_iter_kordoc_table_blocks(parsed)))
    training_html_tables: list[str] = []
    for table_match in table_pattern.finditer(markdown or ""):
        table_cells = [
            _clean_text(html.unescape(match.group("body")), normalize_nfkc=False)
            for match in cell_pattern.finditer(table_match.group("body"))
        ]
        if any(_norm(value) in training_label_keys for value in table_cells):
            training_html_tables.append(table_match.group("body"))
    training_rows = [
        (base_table_index + table_offset, row_index, row_match)
        for table_offset, training_html in enumerate(training_html_tables)
        for row_index, row_match in enumerate(row_pattern.finditer(training_html))
    ]
    for table_index, row_index, row_match in training_rows:
        cells = [
            _clean_text(html.unescape(cell_match.group("body")), normalize_nfkc=False)
            for cell_match in cell_pattern.finditer(row_match.group("body"))
        ]
        if not any(cells):
            continue
        for cell_index, text in enumerate(cells):
            code_match = re.search(
                r"(?<!\d)(?P<base>\d{10})(?:(?:_)?\d{2}v\d+)?(?!\w)",
                text,
                flags=re.IGNORECASE,
            )
            if not code_match:
                continue
            unit = by_code.get(code_match.group(0)) or by_code.get(
                code_match.group("base")
            )
            if not unit:
                continue
            unit_name = str(unit.get("name") or "").strip()
            detail_name = str(unit.get("detail_name") or "").strip()
            detail_key = _scope_label_key(detail_name)
            if (
                detail_key not in valid_detail_keys
                or (detail_key, str(unit.get("code") or "")) in native_identities
            ):
                continue
            candidate_indexes = list(
                range(cell_index + 1, min(len(cells), cell_index + 3))
            ) or list(range(len(cells)))
            matched_name = ""
            matched_name_cell_index = -1
            for candidate_cell_index in candidate_indexes:
                candidate = cells[candidate_cell_index]
                candidate_name = _final_clean_ability_text(
                    re.sub(r"^\d{1,2}[.)]\s*", "", candidate).strip()
                )
                if _norm(candidate_name) == _norm(unit_name):
                    matched_name = candidate_name
                    matched_name_cell_index = candidate_cell_index
                    break
            if not matched_name or matched_name_cell_index < 0:
                continue
            record_key = (0, table_index, str(unit.get("code") or ""))
            if record_key in seen:
                continue
            seen.add(record_key)
            recovered.append(
                {
                    "section": "ability_units",
                    "text": unit_name,
                    "raw_cell_text": matched_name,
                    "source": "markdown_code_anchored_training_row",
                    "page": 0,
                    "table_index": table_index,
                    "layout": "markdown_code_anchored_training_row",
                    "label": "직무교육과정",
                    "embedded_ncs_detail": detail_name,
                    "source_unit_code": code_match.group(0),
                    "resolved_unit_code": str(unit.get("code") or ""),
                    "ability_unit_ordinal": re.sub(r"^(\d{1,2}).*$", r"\1", matched_name)
                    if re.match(r"^\d{1,2}[.)]", matched_name)
                    else "",
                    "label_cell": {
                        "row": row_index,
                        "column": max(0, cell_index - 1),
                        "row_span": 1,
                        "column_span": 1,
                    },
                    "value_cell": {
                        "row": row_index,
                        "column": matched_name_cell_index,
                        "row_span": 1,
                        "column_span": 1,
                    },
                    "row_context_cells": [
                        {
                            "text": cell_text,
                            "column": idx,
                            "row_span": 1,
                            "column_span": 1,
                        }
                        for idx, cell_text in enumerate(cells)
                        if cell_text
                    ],
                    "scope": {
                        "job_fields": [],
                        "ncs_details": [detail_name] if detail_name else [],
                        "status": "single_detail" if detail_name else "unscoped",
                        "review_required": not bool(detail_name),
                        "source": "markdown_code_anchored_training_row",
                    },
                    "header_path": [detail_name, "직무교육과정"] if detail_name else ["직무교육과정"],
                }
            )
    return recovered


def _extract_positioned_table_evidence(
    parsed: dict[str, Any],
    markdown: str,
    *,
    valid_detail_candidates: list[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    positioned, table_scopes = _ORIGINAL_EXTRACT_POSITIONED_TABLE_EVIDENCE(
        parsed,
        markdown,
        valid_detail_candidates=valid_detail_candidates,
    )
    seen = {
        (
            str(item.get("section") or ""),
            _norm(item.get("text")),
            int(item.get("page") or 0),
            int(item.get("table_index") or 0),
        )
        for item in positioned
    }
    for item in _recover_code_anchored_ability_records(
        parsed,
        markdown,
        valid_detail_candidates=valid_detail_candidates,
    ):
        key = (
            str(item.get("section") or ""),
            _norm(item.get("text")),
            int(item.get("page") or 0),
            int(item.get("table_index") or 0),
        )
        if key in seen:
            continue
        seen.add(key)
        positioned.append(item)
    return positioned, table_scopes


@lru_cache(maxsize=1)
def _official_ability_word_boundaries() -> dict[str, frozenset[int]]:
    """Index spelling boundaries as layout evidence, never as code authority."""
    boundaries: dict[str, set[int]] = {}
    for row in _final_unit_rows_by_code().values():
        name = str(row.get("name") or "")
        key = _norm(name)
        if key:
            offsets = boundaries.setdefault(key, set())
            offsets.update(len(_norm(name[:match.start()])) for match in re.finditer(r"\s+", name))
    return {key: frozenset(offsets) for key, offsets in boundaries.items()}


def _join_wrapped_comma_delimited_ability_names(text: str) -> str:
    """Join only exact names with independent comma-list/word-wrap evidence."""
    if "\n" not in text or "," not in text:
        return text
    official_keys = _official_ncs_unit_name_keys()
    parts = _split_top_level_commas(text)
    lines_by_part = [[line.strip() for line in part.splitlines() if line.strip()] for part in parts]
    candidates = {
        index for index, (part, lines) in enumerate(zip(parts, lines_by_part))
        if len(lines) == 2 and not re.search(r"\n\s*\n", part)
        and not re.search(rf"(?m)^\s*[-{re.escape(_BULLET_CHARS)}(]", part)
        and _norm(part) in official_keys
        and all(_norm(line) not in official_keys for line in lines)
    }
    word_boundaries = _official_ability_word_boundaries()
    midword_wraps = {
        index for index in candidates
        if _norm(parts[index]) in word_boundaries
        and len(_norm(lines_by_part[index][0])) not in word_boundaries[_norm(parts[index])]
    }
    # A single wrap inside an otherwise comma-only list, or another proven
    # mid-word wrap in that list, is layout evidence. A bare leading pair such
    # as "경영평가활동\n수행, ..." supplies no such evidence.
    complete_comma_list = all(_norm(part) in official_keys for part in parts)
    word_boundary_wraps = candidates - midword_wraps
    changed = False
    for index in candidates:
        comma_layout = complete_comma_list and (
            bool(midword_wraps)
            or (len(word_boundary_wraps) == 1 and 0 < index < len(parts) - 1)
            or (len(word_boundary_wraps) == 1 and index == len(parts) - 1 and index >= 2)
        )
        if index in midword_wraps or comma_layout:
            parts[index] = " ".join(lines_by_part[index])
            changed = True
    return ", ".join(parts) if changed else text


def _parenthetical_ability_headings(text: str) -> list[dict[str, str]]:
    """Read explicit unit headings followed by descriptions in a bullet list.

    Every bullet must have an exact unit heading (and not a detail heading).
    Mixed or unknown subgroups continue through the conservative splitter.
    The caller keeps the original cell as evidence, including descriptions.
    """
    bullet = rf"[-{re.escape(_BULLET_CHARS)}]"
    chunks = [chunk.strip() for chunk in re.split(rf"(?m)^\s*{bullet}\s*", text) if chunk.strip()]
    if len(chunks) < 2 or not re.match(rf"^\s*{bullet}\s*\(", text):
        return []
    units = _official_ncs_unit_name_keys()
    details = _official_ncs_detail_name_keys()
    result = []
    for chunk in chunks:
        heading, body = _leading_parenthetical(chunk)
        if not body or _norm(heading) not in units or _norm(heading) in details:
            return []
        result.append({"text": heading, "detail_hint": "", "ordinal": ""})
    return result


_EMPTY_ABILITY_KEYS = frozenset({"", "해당없음", "해당사항없음", "없음", "미개발"})


def _numbered_parenthetical_detail_hint(hint: str, declared: dict[str, str]) -> str:
    """Remove a source ordinal only when the remaining scope is exact."""
    match = re.fullmatch(r"\d{1,2}[.)]\s*(.+)", hint)
    if match:
        name = match.group(1).strip()
        if _scope_label_key(name) in declared or _norm(name) in _official_ncs_detail_name_keys():
            return name
    return hint


def _split_ability_unit_entries(
    value: str,
    *,
    declared_details: list[str] | None = None,
) -> list[dict[str, str]]:
    """Split an ability-unit cell using only source-explicit structure.

    Newlines/bullets are item boundaries. A leading parenthetical is a detail
    scope only when it exactly matches a detail declared in the same table;
    otherwise it is retained as a subgroup prefix. A spaced dash separates a
    source heading from descriptive metadata, so only its left side is emitted.
    """

    text = _clean_text(value, normalize_nfkc=False, preserve_blank_lines=True)
    if not text:
        return []
    unit_headings = _parenthetical_ability_headings(text)
    if unit_headings:
        return unit_headings
    text = _join_wrapped_comma_delimited_ability_names(text)
    text = re.sub(
        r"(?<!\d)(\d{10}(?:_[0-9A-Za-z]+)?\s*[.)])\s*\n+\s*(?=[A-Za-z가-힣])",
        r"\1 ",
        text,
    )
    bullet_class = re.escape(_BULLET_CHARS)
    declared_by_key = {
        _scope_label_key(detail): str(detail or "").strip()
        for detail in declared_details or []
        if _scope_label_key(detail)
    }
    official_detail_keys = _official_ncs_detail_name_keys()

    # A lone internal bullet in prose is not an item boundary. Explicit
    # leading bullets and parenthetical detail switches remain structural.
    bullet_matches = list(re.finditer(rf"[{bullet_class}]", text))
    leading_bullet = bool(re.search(rf"(?m)^\s*[{bullet_class}]", text))
    explicit_switch = bool(
        re.search(rf"[{bullet_class}]\s*\([^\n()]{{1,80}}\)", text)
    )
    bullet_after_comma = bool(re.search(rf"[,;]\s*[{bullet_class}]", text))
    if len(bullet_matches) == 1 and not (leading_bullet or explicit_switch or bullet_after_comma):
        detail_hint, body = _leading_parenthetical(text)
        item = _final_clean_ability_text(_strip_full_ncs_code_prefix(body))
        return (
            [{"text": item, "detail_hint": detail_hint, "ordinal": ""}]
            if item
            else []
        )
    if len(
        re.findall(
            r"(?<!\d)\d{1,2}\s*(?:[.)]\s*|\s+(?=[A-Za-z가-힣]))",
            text,
        )
    ) >= 2:
        text = re.sub(r"\s*\n+\s*", " ", text)
    generic_bullet_split = len(bullet_matches) >= 2 or leading_bullet or bullet_after_comma
    bullet_pattern = (
        rf"(?=\s*[{bullet_class}]\s*(?:\(|\d{{1,2}}\s*[.)]|[A-Za-z가-힣]))"
        if generic_bullet_split
        else rf"(?=\s*[{bullet_class}]\s*\()"
    )
    chunks = re.split(
        rf"\n+|[;；]+|{bullet_pattern}|(?=\s+\([^\n]{{1,80}}\)\s*\d{{1,2}}(?:[.)]|\s))",
        text,
    )
    output: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    active_detail = ""
    for chunk in chunks:
        chunk = re.sub(rf"^(?:[-*{bullet_class}]+\s*)+", "", chunk).strip()
        if not chunk:
            continue
        detail_hint, body = _leading_parenthetical(chunk)
        subgroup = ""
        if detail_hint:
            detail_hint = _numbered_parenthetical_detail_hint(detail_hint, declared_by_key)
            detail_key = _scope_label_key(detail_hint)
            base_detail_key = _scope_label_key(
                _legacy_strip_trailing_parenthetical_qualifier(detail_hint)
            )
            is_exact_detail_scope = bool(
                declared_by_key.get(detail_key)
                or declared_by_key.get(base_detail_key)
                or _norm(detail_hint) in official_detail_keys
                or _norm(_legacy_strip_trailing_parenthetical_qualifier(detail_hint))
                in official_detail_keys
            )
            if is_exact_detail_scope:
                active_detail = detail_hint
            elif declared_details is not None:
                subgroup = detail_hint
                active_detail = ""
            else:
                active_detail = detail_hint
            chunk = body

        dash_parts = re.split(r"\s+[–—]\s+", chunk, maxsplit=1)
        if len(dash_parts) == 2 and dash_parts[0].strip():
            numbered_items = [
                {"text": part, "ordinal": ""}
                for part in _split_top_level_commas(dash_parts[0])
            ]
        else:
            numbered_items = _split_numbered_ability_units(chunk)

        for numbered_item in numbered_items:
            item = _final_clean_ability_text(
                _strip_full_ncs_code_prefix(str(numbered_item.get("text") or ""))
            )
            if not item or _norm(item) in _EMPTY_ABILITY_KEYS:
                continue
            if subgroup:
                item = f"{subgroup}: {item}"
            key = (_norm(active_detail), _norm(item))
            if key in seen:
                continue
            seen.add(key)
            output.append(
                {
                    "text": item,
                    "detail_hint": active_detail,
                    "ordinal": str(numbered_item.get("ordinal") or "").strip(),
                }
            )
    return output


# Notice headings and the review box their text belongs to; "" is none of the four.
_NOTICE_HEADINGS: dict[str, str] = {
    **{
        _norm(alias): field
        for field, aliases in _NOTICE_REVIEW_ALIASES.items()
        for alias in aliases
        if alias != "직무기술서"
    },
    **{
        _norm(name): field
        for field, names in {
            "duty_text": (
                "업무내용", "담당직무", "담당업무내용", "주요업무수행내용", "채용분야담당업무", "주요직무", "세부업무",
            ),
            "qualification_text": (
                "필수사항", "필수요건", "필수조건", "응시요건", "지원조건", "자격조건", "자격기준", "공통자격",
                "필요자격", "지원자격요건", "응시자격요건",
            ),
            "preference_text": (
                "우대", "우대항목", "우대자격", "가점", "가점항목", "가산점", "가산점항목", "우대가점",
            ),
            "": (
                "근무조건", "근로조건", "보수수준", "처우수준", "전형절차", "전형일정", "전형단계", "채용절차",
                "채용일정", "선발절차", "시험일정", "접수기간", "접수방법", "원서접수", "응시원서접수", "지원방법",
                "응시방법", "지원서접수", "제출서류", "합격자발표", "합격자결정", "결격사유", "응시결격사유",
                "채용결격사유", "유의사항", "응시자유의사항", "문의처", "채용개요", "채용내용", "채용조건",
            ),
        }.items()
        for name in names
    },
}
# These words are also ordinary duty items ("- 급여"), so a low-level bullet or a
# run of numbered words does not make them a heading.
_NOTICE_WEAK_HEADINGS = frozenset(
    _norm(name)
    for name in (
        "채용분야", "채용인원", "모집분야", "모집부문", "모집인원", "보수", "급여", "임금", "처우", "복리후생",
        "근무지", "근무장소", "근무시간", "근무기간", "근무형태", "계약기간", "임용", "임용예정일", "기타",
        "기타사항",
    )
)
_NOTICE_POSITION_COLUMNS = frozenset(
    _norm(name)
    for name in (
        "채용분야", "모집분야", "모집부문", "응시분야", "채용직종", "채용직급", "직종", "직급", "직무", "인원",
        "채용인원", "모집인원", "선발인원",
    )
)
# Of those, the ones that name the position; 직무 says more than 직종 or 모집부문.
_NOTICE_POSITION_NAMES = (
    "채용분야", "모집분야", "모집부문", "응시분야", "채용직종", "직종", "분야", "직무", "직무명", "채용직무",
)
_NOTICE_POSITION_LINE_RE = re.compile(
    r"^(?:" + "|".join(sorted(_NOTICE_POSITION_NAMES, key=len, reverse=True)) + r")\s*\d{0,2}\s*[:：]\s*(.{1,40})$"
)
# Column names that a table header leaves behind when its row is read as text.
_NOTICE_COLUMN_KEYS = (
    _NOTICE_POSITION_COLUMNS
    | (_NOTICE_WEAK_HEADINGS - {"급여", "보수", "임용", "처우", "기타"})
    | {_norm(name) for name in ("구분", "분야", "비고", "연번", "번호", "합계", "대상", "내용", "주요내용")}
)
_NOTICE_TOP_MARKER_RE = re.compile(
    r"^(?:#{1,6}|\d{1,2}[.)]|\d{1,2}\s+(?=[가-힣]{2})|[가-힣][.)]|[IVX]+[.)]|[□■▣◆◇▢◼▶【\[<])\s*"
)
# ᄋ and ᆞ are old Hangul letters that Hangul files use as round bullets.
_NOTICE_LOW_MARKER_RE = re.compile(r"^(?:[-*•●·‧∙ㆍ○◦▪❍ㅇᄋᆞ※]|[\uf000-\uf8ff])\s*")
# "간호사 면허 소지자(필수)", "[우대] 병동 경력": the line itself says which box it belongs to.
_NOTICE_REQUIRED_RE = re.compile(r"^\W*필수\s*[)\]>:]|[(\[<]\s*필수\s*[)\]>]\s*$")
_NOTICE_PREFERRED_RE = re.compile(r"^\W*우대(?:사항|조건|요건)?\s*[)\]>:]|[(\[<]\s*우대\s*[)\]>]\s*$")
_NOTICE_NUMBER_RE = re.compile(r"^\D{0,2}?(\d{1,2})[.)]")
_NOTICE_CELL_ITEM_RE = re.compile(
    r"^(?:[-*•●·‧∙ㆍ○◦▪❍◼■□ㅇᄋᆞ※①-⑳]|[\uf000-\uf8ff]|\d{1,2}[.)]|\((?:필수|우대|공통|신입|경력)\))"
)


def _notice_heading_parts(line: str, *, in_list: bool = False) -> tuple[str, str] | None:
    """Return (review box, inline value) for a notice heading, None for body text."""

    raw = str(line or "").strip()
    if not raw or raw.startswith("|"):
        return None
    low = bool(_NOTICE_LOW_MARKER_RE.match(raw))
    text = _clean_text(raw)
    body = _strip_notice_marker(text)
    top = bool(_NOTICE_TOP_MARKER_RE.match(text))
    bracket = re.match(r"^[【\[<]\s*([^】\]>]{2,20}?)\s*[】\]>]\s*:?\s*(.*)$", body)
    if bracket and _norm(bracket[1]) in _NOTICE_HEADINGS:
        return _NOTICE_HEADINGS[_norm(bracket[1])], bracket[2].strip()
    body = re.sub(r"^[【\[<]\s*[^】\]>]{1,6}\s*[】\]>]\s*", "", body)
    body = _NOTICE_TOP_MARKER_RE.sub("", body)
    split = re.match(r"^([^:(]*)(\([^)]*\))?\s*(:?)\s*(.*)$", body, flags=re.DOTALL)
    head, colon, value = split[1].strip(), split[3], split[4].strip()
    value = value if colon else ""
    if re.search(r"\d", split[2] or ""):
        value = f"{split[2]} {value}".strip()  # "응시자격(경력 3년 이상)", "우대사항(2026. 12. 1. 기준)"
    key = _norm(re.sub(r"\s*(?:등|안내)$", "", head))
    if key in _NOTICE_HEADINGS:
        return _NOTICE_HEADINGS[key], value
    if low:
        return None
    if key in _NOTICE_WEAK_HEADINGS:
        return None if in_list and not value else ("", value)
    if top and not in_list and not colon and len(head) <= 30:
        # "3. 전형절차 및 일정", "2. 모집인원 및 응시자격"
        parts = [_norm(part) for part in re.split(r"\s*(?:및|[/,·])\s*", head)]
        known = [_NOTICE_HEADINGS[part] for part in parts if part in _NOTICE_HEADINGS]
        if len(parts) > 1 and (known or parts[0] in _NOTICE_WEAK_HEADINGS):
            return next((field for field in known if field), ""), ""
    return None


def _notice_marker(line: str) -> tuple[str, int]:
    """Return the kind and number of a line's marker, to tell siblings from content."""

    text = re.sub(r"^#{1,6}\s*", "", line.strip()).strip("*_ ")
    if number := re.match(r"(\d{1,2})[.)]", text):
        return "number", int(number[1])
    if letter := re.match(r"([가나다라마바사아자차카타파하])[.)]", text):
        return "letter", "가나다라마바사아자차카타파하".index(letter[1]) + 1
    if symbol := re.match(r"[□■▣◆◇▢◼▶【\[\-*•●·‧∙ㆍ○◦▪❍ㅇ]", text):
        return symbol[0], 0
    return ("#", 0) if line.startswith("#") else ("", 0)


def _notice_rank(kind: str) -> int:
    """Return how deep a marker usually sits: 1. above □ above 가. above ○ above -."""

    for rank, kinds in enumerate(("number #", "□ ■ ▣ ◆ ◇ ▢ ◼ ▶ 【 [", "letter", "○ ◦ ● ❍ ㅇ")):
        if kind in kinds.split():
            return rank
    return 4


def _notice_cell_lines(cell: str) -> list[str]:
    """Undo line wrapping inside a table cell while keeping its bulleted items apart."""

    lines = [line.strip() for line in str(cell or "").split("\n") if line.strip()]
    if not any(_NOTICE_CELL_ITEM_RE.match(line) for line in lines):
        return [" ".join(lines)] if lines else []
    out: list[str] = []
    for line in lines:
        if out and not _NOTICE_CELL_ITEM_RE.match(line):
            out[-1] = f"{out[-1]} {line}"
        else:
            out.append(line)
    return out


def _flatten_inner_tables(table: str) -> str:
    """Read a table inside a cell as that cell's text."""

    depth = 0

    def outer_only(match: re.Match[str]) -> str:
        nonlocal depth
        tag = match[0].lower()
        if "table" in tag:
            depth += -1 if tag.startswith("</") else 1
            return " "
        return match[0] if depth <= 1 else " "

    return re.sub(r"(?i)</?(?:table|tr|t[dh])\b[^<>]*>", outer_only, table)


def _notice_units(markdown: str) -> list[tuple[int, str, list[list[str]]]]:
    """Return (line number, text, table rows) in document order."""

    units: list[tuple[int, str, list[list[str]]]] = []
    lines = markdown.splitlines()
    index = 0
    while index < len(lines):
        start, raw = index, lines[index].strip()
        index += 1
        if raw.lower().startswith("<table"):
            depth, chunk = 0, []
            for index in range(start, len(lines)):
                line = lines[index].lower()
                chunk.append(lines[index])
                depth += line.count("<table") - line.count("</table>")
                if depth <= 0:
                    break
            index += 1
            # "* 접수 마감일 기준" starts an item; cleaning would drop the star and join the lines.
            table = re.sub(r"(?m)^\s*\\?\*\s+", "- ", _CLEAN_TEXT_BR_RE.sub("\n", "\n".join(chunk)))
            grid = _html_table_grid(_flatten_inner_tables(table))
            units.append((start + 1, "", [cells for cells, _fresh in grid]))
        elif raw.startswith("|"):
            rows = [_split_table_row(raw)]
            while index < len(lines) and lines[index].strip().startswith("|"):
                rows.append(_split_table_row(lines[index]))
                index += 1
            units.append((start + 1, "", [row for row in rows if not _is_separator_row(row)]))
        elif raw and not raw.startswith("!["):
            units.append((start + 1, raw, []))
    return units


def _notice_row_label(cells: list[str]) -> str:
    parts: list[str] = []
    for cell in cells:
        lines = [_NOTICE_LOW_MARKER_RE.sub("", line).strip() for line in _notice_cell_lines(cell)]
        parts.append(", ".join(line for line in lines if line))
    return " / ".join(part for part in parts if part)


def _notice_by_tag(field: str, lines: list[str], *, shared: bool = False) -> dict[str, list[str]]:
    """Put "(우대) …" and "…(필수)" lines into the box their own tag names."""

    boxes: dict[str, list[str]] = {}
    for line in lines:
        box = field
        if field in {"qualification_text", "preference_text"}:
            if _NOTICE_PREFERRED_RE.search(line) or (shared and line.rstrip(" .").endswith("우대")):
                box = "preference_text"
            elif _NOTICE_REQUIRED_RE.search(line):
                box = "qualification_text"
        boxes.setdefault(box, []).append(line)
    return boxes


def _notice_of_position(position: str, lines: list[str]) -> list[str]:
    """With two or more positions, every line says whose duty or qualification it is."""

    return [f"{position}: {_NOTICE_LOW_MARKER_RE.sub('', line)}" for line in lines] if position else lines


def _notice_table_texts(rows: list[list[str]], section: str | None) -> dict[str, list[str]]:
    """Collect review text from a table by its column names, row names or the heading above it."""

    texts: dict[str, list[str]] = {}
    columns: dict[int, str] = {}
    name_column = -1
    several: dict[int, bool] = {}  # whether that column names two or more positions

    def add(field: str, label: str, cell: str, position: str = "") -> None:
        for box, lines in _notice_by_tag(field, _notice_cell_lines(cell)).items():
            if label:
                lines[0] = f"{label}: {_NOTICE_LOW_MARKER_RE.sub('', lines[0])}"
            texts.setdefault(box, []).extend(_notice_of_position(position, lines))

    for number, row in enumerate(rows):
        keys = [
            # "자격요건(우대사항)" is a column of preferences.
            "우대사항" if re.search(r"\(\s*우대(?:사항|조건|요건)?\s*\)$", cell) else _norm(re.sub(r"\([^()]*\)", "", cell))
            for cell in row
        ]
        filled = [index for index, key in enumerate(keys) if key]
        if not filled:
            continue
        if len({keys[index] for index in filled}) == 1 and len(filled) > 1:
            continue  # a note spanning the whole row
        labels = [index for index in filled if keys[index] in _NOTICE_HEADINGS]
        named = {index: field for index in labels if (field := _NOTICE_HEADINGS[keys[index]])}
        known = {
            index for index in filled if keys[index] in _NOTICE_HEADINGS or keys[index] in _NOTICE_COLUMN_KEYS
        }
        pairs = [index for index in labels if index + 1 < len(row) and index + 1 not in known and row[index + 1]]
        if named and labels[0] == filled[0] and len(pairs) == len(labels) > 1:
            for index in pairs:
                if field := _NOTICE_HEADINGS[keys[index]]:
                    add(field, "", row[index + 1])
            continue
        header = len(known) == len(filled) > 1 or (
            number == 0
            and len(named) > 0
            and labels[0] != filled[0]
            and all(len(keys[index]) <= 12 for index in filled)
        )
        if header:
            texts.setdefault("", []).extend(row)
            if any(keys[index] in _NOTICE_POSITION_COLUMNS for index in filled) or len(set(named.values())) > 1:
                columns = named or columns
                name_column = max(
                    (index for index in filled if keys[index] in _NOTICE_POSITION_NAMES),
                    key=lambda index: _NOTICE_POSITION_NAMES.index(keys[index]),
                    default=name_column,
                )
                if name_column >= 0 and name_column not in several:
                    names = {_norm(other[name_column]) for other in rows if name_column < len(other)}
                    several[name_column] = len(names - _NOTICE_COLUMN_KEYS - {"", "직무", "직무명"}) > 1
            elif named:
                # 구분 | 대상 | 가점: each row says one thing, so keep the row together.
                section = next(iter(named.values()))
            continue
        if columns:
            position = " ".join(row[name_column].split())[:40] if several.get(name_column) and name_column < len(row) else ""
            for index, field in columns.items():
                cell = row[index] if index < len(row) else ""
                before = row[index - 1] if columns.get(index - 1) == field else ""
                if columns.get(index + 1) == field and index + 1 < len(row) and row[index + 1] != cell:
                    continue  # the label half of a two-column heading
                if _NOTICE_HEADINGS.get(_norm(before)) == "preference_text":
                    field = "preference_text"
                label = before if before not in {cell, ""} and _norm(before) not in {"필수", "공통", "우대"} else ""
                add(field, label, cell, position)
            for index in filled:
                if index in columns:
                    continue
                for line in _notice_cell_lines(row[index]):
                    # "1. 업무내용: 진단검사" inside a 비고 column.
                    if (parts := _notice_heading_parts(line)) and all(parts):
                        add(parts[0], "", parts[1])
            continue
        distinct = [row[index] for position, index in enumerate(filled) if not position or row[index] != row[index - 1]]
        label_key = keys[filled[0]]
        if label_key in _NOTICE_HEADINGS or (
            label_key in _NOTICE_WEAK_HEADINGS and not (section and label_key.startswith("기타"))
        ):
            if field := _NOTICE_HEADINGS.get(label_key):
                for cell in distinct[1:]:
                    add(field, "", cell)
        elif section and len(distinct) > 1:
            if number == 0 and all(len(_norm(cell)) <= 8 for cell in distinct):
                continue  # 구분 | 세부내용
            add(section, _notice_row_label(distinct[:-1]), distinct[-1])
        elif section:
            add(section, "", distinct[0])
    return texts


_INTERVIEW_ROW_RE = re.compile(r"^(?:\d차)?면접(?:전형|시험|심사|평가)?$")
_INTERVIEW_CRITERIA_RE = re.compile(
    r"평가|배점|역량|능력|인성|전문성|태도|적합|점수|고득점|심층|\d점|\(\s*\d{1,3}\s*%?\s*\)"
)
_INTERVIEW_SCHEDULE_RE = re.compile(r"일시|장소|일정|합격자|결과\s*발표|발표일|통보|안내|지참|신분증|\d{4}\s*[.년]\s*\d{1,2}\s*[.월]")


def _notice_interview_rows(units: list[tuple[int, str, list[list[str]]]]) -> list[str]:
    """Read what a "면접전형 | 100점 | 평가요소" table row says about the interview."""

    out: list[str] = []
    for _, _, rows in units:
        for row in rows:
            cells = [cell for index, cell in enumerate(row) if cell and (not index or cell != row[index - 1])]
            for index, cell in enumerate(cells[:2]):
                if not _INTERVIEW_ROW_RE.match(_norm(re.sub(r"\([^()]*\)", "", cell))):
                    continue
                lines = [line for value in cells[index + 1 :] for line in _notice_cell_lines(value)]
                lines = [
                    line
                    for line in lines
                    if _INTERVIEW_CRITERIA_RE.search(line) or not _INTERVIEW_SCHEDULE_RE.search(line)
                ]
                name = " ".join(cell.split())
                if _INTERVIEW_CRITERIA_RE.search("\n".join([name, *lines])):
                    head = f"{name} {lines.pop(0)}" if lines and len(lines[0]) <= 6 else name
                    out.append("\n".join([head, *lines]))
                break
    return out


def _notice_section_texts(
    units: list[tuple[int, str, list[list[str]]]],
) -> dict[str, list[str]]:
    """Collect the text under each notice heading, stopping at the next heading."""

    texts: dict[str, list[str]] = {}
    field: str | None = None
    shared = False
    marker, order, inline, run = "", 0, False, 0
    named = [
        "" if rows else (match[1].strip() if (match := _NOTICE_POSITION_LINE_RE.match(_strip_notice_marker(raw))) else "")
        for _, raw, rows in units
    ]
    several = len({_norm(name) for name in named if name}) > 1
    position = ""

    def put(field: str, lines: list[str]) -> None:
        for box, kept in _notice_by_tag(field, lines, shared=shared).items():
            own = box in {"duty_text", "qualification_text", "preference_text"}
            texts.setdefault(box, []).extend(_notice_of_position(position if own else "", kept))

    numbered = [bool(_NOTICE_NUMBER_RE.match(raw)) for _, raw, _ in units] + [False]
    was_heading = False
    for index, (_, raw, rows) in enumerate(units):
        if several and named[index]:
            position = named[index]
        if len(rows) == 1:
            # "| 1 |  | 모집 분야 및 지원자격 |" is a heading drawn as a small table.
            filled = [cell for cell in rows[0] if cell]
            words = [cell for cell in filled if not re.fullmatch(r"[\dIVXⅠ-Ⅹ.]{1,4}", cell)]
            if len(words) == 1 and len(words[0]) <= 40:
                if _notice_heading_parts(f"# {words[0]}"):
                    raw, rows = f"# {words[0]}", []
                elif len(filled) > 1:
                    field = ""
        if rows:
            for name, lines in _notice_table_texts(rows, field).items():
                put(name, lines)
            was_heading = False
            continue
        # "1. 급여 / 2. 제출서류 및 자격 검증" is a list of duties, not two sections.
        in_list = numbered[index] and (
            numbered[index + 1] or (index > 0 and numbered[index - 1] and not was_heading)
        )
        kind, number = _notice_marker(raw)
        parts = _notice_heading_parts(raw, in_list=in_list)
        was_heading = parts is not None
        if parts is not None:
            field, value = parts
            # "응시자격 및 우대사항" speaks for both boxes, so neither is searched for again.
            shared = field == "qualification_text" and "우대" in raw and not value
            if shared:
                texts.setdefault("preference_text", [])
            marker, order, inline, run = kind, number, bool(value), 0
            if field and value:
                if field == "evaluation_text":
                    # "면접전형:" or "평가항목:" is part of what the line says.
                    value = re.sub(r"^#{1,6}\s*", "", _clean_text(raw))
                put(field, [value])
            continue
        if not field:
            if field is not None:
                texts.setdefault("", []).append(_clean_text(raw))
            continue
        low = bool(_NOTICE_LOW_MARKER_RE.match(raw))
        if kind == "number" and number in {1, run + 1}:
            run = number
        elif kind and kind == marker and (
            number == order + 1 if number else (inline or not low) and (kind != "#" or len(raw) <= 30)
        ):
            # The next heading at the same level has a name we do not know.
            field = ""
            continue
        elif kind == "#" and marker and len(raw) <= 25:
            field = ""
            continue
        elif kind and marker and _notice_rank(kind) < _notice_rank(marker):
            field = ""  # a heading above the one that opened this box
            continue
        if text := _clean_text(raw):
            put(field, [text])
    return texts


def _notice_section_ends(line: str, field: str) -> bool:
    if title := re.match(r"^\d{1,2}\s*\|[\s|]*([^|]{2,40})$", line):
        line = f"# {title[1]}"  # "| 4 |  | 제출서류 |" drawn as a small table
        if _notice_heading_parts(line) is None:
            return True
    parts = _notice_heading_parts(line)
    return parts is not None and parts[0] != field


def _looks_like_new_notice_section(line: str) -> bool:
    text = _clean_text(line)
    if not text:
        return False
    if text.startswith("#"):
        return True
    text = re.sub(r"^#{1,6}\s*", "", text).strip()
    if re.match(r"^(?:#{1,6}\s*)?(?:\d+[.)]|[가-힣][.)]|[IVX]+[.)])\s*\S{2,30}\s*$", text):
        return True
    key = _norm(text)
    headings = {
        "채용분야",
        "채용인원",
        "근무조건",
        "보수",
        "전형절차",
        "접수기간",
        "제출서류",
        "합격자발표",
        "임용",
        "기타사항",
        "문의처",
    }
    return key in {_norm(x) for x in headings}


def _extract_notice_windows(
    markdown: str, field: str, max_lines: int = 9, max_chars: int = 2200
) -> list[str]:
    aliases = _NOTICE_REVIEW_ALIASES[field]
    lines = [_clean_text(line) for line in str(markdown or "").splitlines()]
    lines = [line for line in lines if line]
    out: list[str] = []
    seen: set[str] = set()
    alias_keys = [_norm(alias) for alias in aliases]
    for idx, line in enumerate(lines):
        line_key = _norm(line)
        if not line_key or not any(alias_key and alias_key in line_key for alias_key in alias_keys):
            continue
        window: list[str] = [line]
        for next_line in lines[idx + 1 : idx + max_lines]:
            if _looks_like_new_notice_section(next_line) and len(window) > 1:
                break
            if _notice_section_ends(next_line, field):
                break
            window.append(next_line)
        value = "\n".join(window)
        value = value[:max_chars].strip()
        key = _norm(value)
        if value and key not in seen:
            seen.add(key)
            out.append(value)
    return out[:4]


def _strip_notice_marker(line: str) -> str:
    text = re.sub(r"^#{1,6}\s*", "", _clean_text(line)).strip()
    text = re.sub(r"^(?:[-*•·‧○◦▪□■\uf000-\uf8ff]\s*)+", "", text).strip()
    text = re.sub(r"^(?:[가-힣]\.|\d+[.)]|[IVX]+[.)])\s*", "", text, flags=re.IGNORECASE).strip()
    return text


def _looks_like_interview_section_start(line: str) -> bool:
    text = _strip_notice_marker(line)
    key = _norm(text)
    if not key or "면접" not in key:
        return False
    if "면접전형시" in key or "면접시" in key:
        return False
    if "예정" in key and "평가" not in key and "심사" not in key and "기준" not in key:
        return False
    section_keys = (
        "면접전형",
        "면접시험",
        "면접심사",
        "면접평가",
        "면접평가기준",
        "면접평가항목",
    )
    return any(key.startswith(section_key) for section_key in section_keys)


def _extract_interview_notice_windows(markdown: str, max_chars: int = 1800) -> list[str]:
    lines = [_clean_text(line) for line in str(markdown or "").splitlines()]
    lines = [line for line in lines if line]
    out: list[str] = []
    seen: set[str] = set()
    for idx, line in enumerate(lines):
        if not _looks_like_interview_section_start(line):
            continue
        window: list[str] = [line]
        kind, number = _notice_marker(line)
        for next_line in lines[idx + 1 :]:
            if _looks_like_new_notice_section(next_line) and len(window) > 1:
                break
            if _looks_like_interview_section_start(next_line) and len(window) > 1:
                break
            if number and _notice_marker(next_line) == (kind, number + 1):
                break  # "다. 면접전형" ends at "라. 최종합격자 발표"
            if _INTERVIEW_SCHEDULE_RE.search(next_line) and not _INTERVIEW_CRITERIA_RE.search(next_line):
                continue
            if _notice_section_ends(next_line, "evaluation_text"):
                break
            window.append(next_line)
            if len("\n".join(window)) >= max_chars:
                break
        value = "\n".join(window)[:max_chars].strip()
        key = _norm(value)
        if value and key not in seen:
            seen.add(key)
            out.append(value)
    return out[:3]


def structure_job_notice(parsed: dict[str, Any], filename: str = "") -> dict[str, Any]:
    """Return reviewable duty/evaluation text candidates from a broader job notice.

    A notice usually does not contain a clean NCS classification table.  The goal
    is therefore not to auto-confirm anything, but to pre-fill the human review
    fields with the most relevant duty/evaluation windows.
    """

    markdown = str(parsed.get("markdown") or "")
    jd_like = structure_job_description(parsed, filename=filename)
    provenance = _parser_provenance(parsed)
    fields = jd_like.get("fields", {}) if isinstance(jd_like.get("fields"), dict) else {}
    units = _notice_units(markdown)
    section_texts = _notice_section_texts(units)
    headed = any(section_texts.get(name) for name in ("duty_text", "qualification_text", "preference_text"))
    read = _norm("\n".join(line for lines in section_texts.values() for line in lines)) if headed else ""

    def candidates(field: str, name: str) -> list[str]:
        """Text under the notice's own headings; the looser readings only without it."""

        items = section_texts.get(field) or [
            item
            for item in fields.get(name) or []
            if " | " not in item and _norm(item) not in read and _notice_heading_parts(item) is None
        ]
        # Bullets and item numbers go; "※" stays because it marks a note.
        return [
            item if item.startswith("※") else _ITEM_MARKER_RE.sub("", _NOTICE_LOW_MARKER_RE.sub("", item))
            for item in (re.sub(r"^#{1,6}\s*", "", _clean_text(item)) for item in items)
        ] or ([] if headed else _extract_notice_windows(markdown, field))

    duty_candidates = candidates("duty_text", "duties")
    interview_rows = _notice_interview_rows(units)
    row_keys = _norm("\n".join(interview_rows))
    interview_windows = _extract_interview_notice_windows(markdown)

    def unread_criteria(line: str) -> bool:
        return bool(
            _INTERVIEW_CRITERIA_RE.search(line)
            and not _INTERVIEW_SCHEDULE_RE.search(line)
            and _norm(line.rpartition(": ")[2]) not in row_keys
        )

    criteria = [
        line for line in section_texts.get("evaluation_text") or [] if "면접" in line and unread_criteria(line)
    ]
    for window in interview_windows if interview_rows else []:
        # "1차 면접" in a table and "2차 면접" in the text below it.
        lines = [re.sub(r"^#{1,6}\s*", "", line) for line in window.splitlines()]
        if "|" not in window and any(unread_criteria(line) for line in lines):
            criteria.extend(lines)
    evaluation_candidates = (
        (interview_rows and interview_rows + criteria)
        or [text for text in interview_windows if _INTERVIEW_CRITERIA_RE.search(text)]
        or criteria
        or interview_windows
        or section_texts.get("evaluation_text")
        or _extract_notice_windows(markdown, "evaluation_text")
    )
    qualification_candidates = candidates("qualification_text", "qualifications")
    preference_candidates = candidates("preference_text", "preferences")

    def dedup_join(values: list[str], max_chars: int = 3000) -> str:
        out: list[str] = []
        seen: set[str] = set()
        size = 0
        for value in values:
            text = _clean_text(value)
            key = _norm(text)
            if not key or key in seen:
                continue
            size += len(text) + 1
            if size > max_chars + 1:
                # Half a sentence would read as a different condition.
                return "\n".join(out) if out else text[:max_chars].strip()
            seen.add(key)
            out.append(text)
        return "\n".join(out)

    return {
        "filename": filename,
        **provenance,
        "review_required": True,
        "fields": {
            "duty_text": dedup_join(duty_candidates),
            "evaluation_text": dedup_join(evaluation_candidates, max_chars=2200),
            "qualification_text": dedup_join(qualification_candidates, max_chars=1800),
            "preference_text": dedup_join(preference_candidates, max_chars=1800),
        },
        "candidates": {
            "duty_text": duty_candidates[:6],
            "evaluation_text": evaluation_candidates[:6],
            "qualification_text": qualification_candidates[:6],
            "preference_text": preference_candidates[:6],
        },
        "document": {
            "metadata": parsed.get("metadata") or {},
            "outline": parsed.get("outline") or [],
            "warnings": parsed.get("warnings") or [],
            "qualitySummary": parsed.get("qualitySummary"),
            "pageQuality": parsed.get("pageQuality") or [],
            "markdown": markdown,
        },
    }
