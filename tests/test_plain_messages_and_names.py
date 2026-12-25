"""담당자가 보는 안내에 내부 이름이 없는지, 연락처가 없는 줄의 이름도 외부 AI로 나가지 않는지."""

from __future__ import annotations

import json

import pytest
from fastapi import HTTPException

from app import main
from app.services.external_ai_privacy import sanitize_external_ai_source_text
from tests.test_frontend_document_switching import _run, _slice


@pytest.mark.parametrize(
    ("label", "spoken"),
    [("jd_file", "직무기술서 파일"), ("notice_file", "공고문 파일"), ("presentation_material_file", "발표자료 파일")],
)
def test_a_broken_image_is_explained_without_the_field_name(monkeypatch, label: str, spoken: str) -> None:
    def broken(*args, **kwargs):
        raise main.KordocParseError("broken image")

    monkeypatch.setattr(main, "parse_with_kordoc", broken)
    with pytest.raises(HTTPException) as caught:
        main._parse_single_document_upload(b"not an image", "scan.png", label)
    assert caught.value.detail.startswith(spoken)
    assert label not in caught.value.detail and "다시 올려 주세요" in caught.value.detail


@pytest.mark.parametrize(
    ("detail", "expected"),
    [
        ("jd_file archive contents exceed MAX_UPLOAD_MB (20 MB)", "모두 풀면"),
        ("request concurrency limit reached", "잠시 뒤"),
        ("jd_review_json.review_confirmed must be the boolean true", "확정한 뒤"),
        ("notice_review_json is invalid: Expecting value: line 1 column 1 (char 0)", "다시 선택"),
        ("the active review changed; refresh the run before saving the decision again", "새로 고친 뒤"),
        ({"code": "generation_input_capacity_exceeded", "message": "duty_text exceeds the generation input limit of 3000"}, "길이를 넘었습니다"),
        ({"code": "parser_execution_attestation_invalid"}, "관리자"),
        ("some new English error with internal_name", "요청을 처리하지 못했습니다"),
    ],
)
def test_server_messages_never_reach_the_screen_in_english(detail: object, expected: str) -> None:
    message = _run(
        _slice("function apiErrorMessage(", "function syncGenerationButtonState(")
        + _slice("const API_ERROR_CODE_MESSAGES", "// 보완 텍스트 칸에")
        + "console.warn = () => {};"
        + f"console.log(JSON.stringify(readableApiError({json.dumps(json.dumps({'detail': detail}))})));"
    )
    assert expected in message
    assert "_" not in message


@pytest.mark.parametrize(
    "text",
    [
        "직무기술서 작성자 홍길동 (안전부)",
        "검토자 / 승인자: 홍길동 / 김길동",
        "책임자: 홍길동 과장 / 실무자: 김길동 주무관",
        "인사팀장 홍길동, 채용담당 김길동",
        "전임자 홍길동, 후임자 채용 예정",
        "문의는 운영지원과 홍길동에게 해 주세요.",
        "안전실 홍길동 차장이 작성함",
        "작성 2026.10.02. 총무팀 홍길동",
        "행정: 부서장 확인: 홍길동 (인)",
        "담당자 - 홍길동 (기획팀)",
        "담당주무관 [홍길동]",
        "인사과 (수신: 홍길동)",
        "공고는 인사과장 홍길동이 확인함",
        "현장소장 피길동에게 문의",
        "부서 | 성명 | 내선\n시설팀 | 홍길동 | 1127\n총무팀 | 김길동 | 1128",
        "결재 | 담당 | 팀장 | 부장\n | 홍길동 | 김길동 | 박길동",
        "행정: 기안 | 검토 | 결재\n행정: 홍길동 | 김길동 | 박길동",
    ],
)
def test_a_name_without_a_phone_number_is_masked(text: str) -> None:
    assert "길동" not in sanitize_external_ai_source_text(text)


@pytest.mark.parametrize(
    "text",
    [
        "담당자 안내문, 점검표 작성",
        "담당 문화재(지정문화재) 관리",
        "책임자 선임된 뒤 교육",
        "팀장 주재로, 회의 운영",
        "시설과 주민들에게 안내",
        "담당자 전문성이 필요함",
        "책임자 인건비(급여 및 4대 보험) 관리",
        "과장 이상 직급",
        "수신: 전 부서, 발신: 총무과",
        "구분 | 담당 | 비고\n시설 | 전기실 | 야간",
        "번호 | 담당자 | 업무\n1 | 총무과 | 문서 수발",
        "책임자 [상주] 배치",
    ],
)
def test_work_descriptions_after_a_role_are_kept(text: str) -> None:
    assert sanitize_external_ai_source_text(text) == text


@pytest.mark.parametrize("name", ["이동원", "유지은", "조정석", "정도현", "나윤서"])
def test_a_name_that_starts_like_a_work_word_is_still_masked(name: str) -> None:
    assert name not in sanitize_external_ai_source_text(f"작성자 {name} (총무과)")


def test_a_masked_name_is_not_masked_twice() -> None:
    cleaned = sanitize_external_ai_source_text("행정과(☎ 031-709-1234, 인사담당 홍길동)으로 문의")
    assert "길동" not in cleaned and cleaned.count("이름") == 1


def test_field_names_inside_a_korean_message_are_replaced_on_screen() -> None:
    message = _run(
        _slice("const API_ERROR_CODE_MESSAGES", "// fetch가 연결에 실패하면")
        + "console.log(JSON.stringify(koreanApiErrorText(\"generation_provider는 'openai_api'만 지원합니다. 다른 로그인은 쓸 수 없습니다.\")));"
    )
    assert message.startswith("이 화면에서는 OpenAI API로만") and "_" not in message


def test_table_shape_is_kept_when_names_are_masked() -> None:
    cleaned = sanitize_external_ai_source_text("| 부서 | 성명 | 내선 |\n| 시설팀 | 홍길동 | 1127 |")
    assert cleaned.splitlines()[1] == "| 시설팀 | [이름 제거] | 1127 |"
