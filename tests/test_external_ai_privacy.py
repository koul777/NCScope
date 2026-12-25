from __future__ import annotations

import time

import pytest

from app.services.ai_question_quality_review import _review_prompt
from app.services.external_ai_privacy import sanitize_external_ai_source_text
from app.services.jd_strategy import _ai_authored_generation_prompt
from app.services import jd_strategy
from app.services.question_generation import _render_question_generation_prompt


SENSITIVE_SOURCE = """담당자: 홍길동
채용 담당자 김영희
담당자 박민수 문의 010-1111-2222
담당자 이솔 연락 02-111-2222
담당자 남궁민수 이메일 people@example.org
채용 문의 recruit@example.go.kr / 02-1234-5678
담당메일hr2@example.com
이메일 hr@example.org, 휴대전화 010-9876-5432
900101-1234567
김철수 (서명)
계약 서명본을 검토하고 문서 오류를 정정하는 업무"""


def _assert_private_values_removed(prompt: str) -> None:
    for value in (
        "홍길동",
        "김영희",
        "박민수",
        "이솔",
        "남궁민수",
        "김철수",
        "recruit@example.go.kr",
        "hr@example.org",
        "hr2@example.com",
        "02-1234-5678",
        "010-9876-5432",
        "900101-1234567",
    ):
        assert value not in prompt


def test_external_ai_source_sanitizer_removes_direct_identifiers_without_erasing_work() -> None:
    cleaned = sanitize_external_ai_source_text(SENSITIVE_SOURCE)

    _assert_private_values_removed(cleaned)
    assert "[연락처 정보 제거]" in cleaned
    assert "[이메일 제거]" in cleaned
    assert "[전화번호 제거]" in cleaned
    assert "[주민등록번호 제거]" in cleaned
    assert "[서명 정보 제거]" in cleaned
    assert "계약 서명본을 검토하고 문서 오류를 정정하는 업무" in cleaned


def test_ai_authored_prompt_sanitizes_every_job_context_layer() -> None:
    prompt = _ai_authored_generation_prompt(
        planned_sequence=[
            {
                "index": 1,
                "type": "상황면접",
                "detail": "사무행정",
                "ncsClCd": "0202030203_22v4",
                "compeUnitName": "자료 관리",
                "compeUnitDef": "업무 자료를 안전하게 관리하는 능력",
                "required_element_name": "자료 보안 관리하기",
                "evidence_id": "ksa_test",
                "required_ksa_type": "지식",
                "required_factorName": "개인정보보호법",
            }
        ],
        target_count=1,
        follow_up_count=3,
        notice_text=SENSITIVE_SOURCE,
        jd_text=SENSITIVE_SOURCE,
        duty_text=SENSITIVE_SOURCE,
        evaluation_text=SENSITIVE_SOURCE,
        extra_context=SENSITIVE_SOURCE,
    )

    _assert_private_values_removed(prompt)
    assert "계약 서명본을 검토하고 문서 오류를 정정하는 업무" in prompt


def test_independent_review_prompt_sanitizes_job_context() -> None:
    prompt = _review_prompt(
        questions=[
            {
                "type": "상황면접",
                "question": "문서 오류를 발견하면 어떻게 처리하시겠습니까?",
                "follow_ups": ["무엇을 먼저 확인합니까?"],
                "evaluation_points": ["확인 근거를 설명한다"],
                "question_evidence_id": "ksa_test",
            }
        ],
        ncs_matches=[],
        ncs_ksa=[],
        interview_methods=["상황면접"],
        job_context={"notice": SENSITIVE_SOURCE, "job_description": SENSITIVE_SOURCE},
    )

    _assert_private_values_removed(prompt)


def test_auxiliary_generation_prompt_sanitizes_job_context() -> None:
    prompt = _render_question_generation_prompt(
        ncs_rows=[],
        ksa_rows=[],
        jd_text=SENSITIVE_SOURCE,
        strengths=SENSITIVE_SOURCE,
        mode="ksa_driven",
        target_count=1,
        extra_context=SENSITIVE_SOURCE,
    )

    _assert_private_values_removed(prompt)
    assert "[연락처 정보 제거]" in prompt


def test_ncs_ai_rerank_sanitizes_job_description_before_transport(monkeypatch) -> None:
    captured: dict = {}
    monkeypatch.setenv("ENABLE_AI_RERANK", "true")
    monkeypatch.setattr(
        jd_strategy,
        "_check_openai_connectivity",
        lambda api_key, ttl_sec=60: (True, ""),
    )

    def fake_post(**kwargs):
        captured.update(kwargs["payload"])
        return {"choices": [{"message": {"content": '{"ordered_codes":["02020302","02020301"]}'}}]}

    monkeypatch.setattr(jd_strategy, "post_chat_completions_with_retries", fake_post)
    result = jd_strategy._ai_rerank_ncs_matches(
        jd_text=SENSITIVE_SOURCE,
        ranked_items=[
            {"ncsClCd": "02020302", "compeUnitName": "자료 관리", "score": 2.0},
            {"ncsClCd": "02020301", "compeUnitName": "문서 작성", "score": 1.0},
        ],
        top_k=2,
        api_key_override="test-key",
        generation_provider="openai_api",
    )

    assert result
    user_content = captured["messages"][1]["content"]
    _assert_private_values_removed(user_content)
    assert "계약 서명본을 검토하고 문서 오류를 정정하는 업무" in user_content


@pytest.mark.parametrize(
    "line",
    [
        "※ 문의처 : 인사팀 홍길동 주임 ☏ 031)709-1234",
        "- 담당자 : 홍길동(031) 709-1234",
        "9. 채용문의: 홍길동 031 - 709 - 1234",
        "인사담당 : 홍길동 (031)709-1234",
        "인사담당자 홍길동 주임, 031.709.1234",
        "작성자 | 홍길동",
        "검토자: 인사팀 홍길동",
        "접수처 전화 031) 709-1234",
        "문의처 | 인사팀 홍길동 | 070-7709-1234",
        "문의처 / 인사팀 홍길동",
        "담당자(연락처) | 홍길동",
        "담당자 / 홍길동: 031-709-1234",
        "채용담당 / 홍길동",
        "행정 | 홍길동 | 031-709-1234",
        "총무과 홍길동 과장(0505-709-1234)",
        "홍길동 | 080-709-1234",
    ],
)
def test_notice_contact_notations_do_not_reach_the_external_ai(line: str) -> None:
    cleaned = sanitize_external_ai_source_text(line)

    assert "홍길동" not in cleaned
    assert "709" not in cleaned and "1234" not in cleaned


@pytest.mark.parametrize(
    "line",
    [
        "담당자 홍길동 031-709-1234",
        "담당자(홍길동, 031-709-1234)",
        "인사팀 홍길동(031-709-1234)",
        "홍길동 031-709-1234",
        "인사팀 홍길동, 031-709-1234",
        "담당 홍길동 과장 031-709-1234",
        "담당 : 홍 길 동 (031-709-1234)",
        "E-mail : a@example.org (담당 홍길동)",
        "감사실 홍길동 / 이메일 a@example.org",
        "제출처: 인사과 홍길동 앞 / 031-709-1234",
        "행정직: 담당자 홍길동 031-709-1234",
        "031-709-1234, 홍길동",
        "연락처(담당자 홍길동): 031-709-1234",
        "성 명 : 홍길동    생년월일 : 900101-1234567",
        "담당자 남궁길동 031-709-1234",
        "남궁길동 팀장 031-709-1234",
    ],
)
def test_a_name_beside_a_phone_number_or_address_is_masked(line: str) -> None:
    cleaned = sanitize_external_ai_source_text(line)

    assert "길동" not in cleaned and "홍 길 동" not in cleaned
    assert "709" not in cleaned and "example.org" not in cleaned and "900101" not in cleaned


@pytest.mark.parametrize(
    "line",
    [
        "0202030101_23v3 인사기획",
        "능력단위 0202030101, 0101010101_23v2",
        "공고번호 제2026-0123-4567호",
        "접수기간 2026. 12. 24. ~ 2027. 1. 5.",
        "- 문의 응대 및 예약 관리",
        "담당자 교육 및 민원 응대",
        "검토자와 협의하여 결산서 확정",
        "사업비 1234-5678 정산",
        "능력단위 0801020304, 0702030101",
        "산업안전 담당자 양성",
        "사업별 담당자 지정",
        "인사담당 / 채용 및 교육 운영",
        "담당 부서 | 인사팀",
        "문의처 안내",
        "담당 부서와 협의해 예산 편성",
        "주임 이상 직급의 업무 지원",
        "이름표 제작 및 행사장 운영",
        "전화 상담사 배치 및 통화 품질 평가",
    ],
)
def test_ncs_codes_and_work_descriptions_are_sent_unchanged(line: str) -> None:
    assert sanitize_external_ai_source_text(line) == line


def test_masking_a_phone_number_keeps_the_brackets_around_it() -> None:
    assert sanitize_external_ai_source_text("총무과(02-709-1234)로 문의") == "총무과([전화번호 제거])로 문의"
    assert sanitize_external_ai_source_text("전화 (02) 709-1234") == "전화 [전화번호 제거]"
    # 부서 이름은 사람 이름처럼 보여도 남김.
    assert sanitize_external_ai_source_text("인사팀 02-709-1234") == "인사팀 [전화번호 제거]"


@pytest.mark.parametrize("line", ["070{gap}X", "{gap}가", "900101{gap}-", "담당자{gap}홍길동 주임"])
def test_long_blanks_in_extracted_text_do_not_stall_the_masking(line: str) -> None:
    started = time.perf_counter()
    sanitize_external_ai_source_text(line.format(gap=" " * 16_000))
    assert time.perf_counter() - started < 0.5


def test_resident_number_is_masked_with_any_separator() -> None:
    for text in ("900101-1234567", "900101 1234567", "900101 - 1234567", "900101\t1234567"):
        assert sanitize_external_ai_source_text(text) == "[주민등록번호 제거]"


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("행정: 작성자: 홍길동", "행정: [서명 정보 제거]"),
        ("시설기술A (건축): 문의처 | 인사팀 홍길동", "시설기술A (건축): [연락처 정보 제거]"),
        ("행정: 문의처: 홍길동", "행정: [연락처 정보 제거]"),
        ("행정: 작성자 지정 및 검토", "행정: 작성자 지정 및 검토"),
        ("담당자: 이름: 홍길동", "[연락처 정보 제거]"),
    ],
)
def test_position_name_in_front_does_not_hide_a_contact_or_signature_line(line: str, expected: str) -> None:
    assert sanitize_external_ai_source_text(line) == expected
