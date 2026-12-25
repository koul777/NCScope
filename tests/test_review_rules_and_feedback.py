"""면접 형태마다 채점 규칙이 진행 방법과 맞는지, 검토 의견이 다음 문항 요청에 들어가는지 봄."""

from __future__ import annotations

import pytest

from app import main

POINTS = ["사실 확인", "대안 판단", "행동 순서", "결과 검증"]
CODE = "0202030201_25v3"


def _rule_text(method: str) -> tuple[bool, str]:
    guide = main._assessment_operating_fields(POINTS, method=method, focus_label="급여 내역 대조")
    policy = guide["candidate_evidence_policy"]
    parts = [guide["no_answer_rule"]["rule"]]
    for row in guide["dimension_rubrics"]:
        parts += [row["no_answer_rule"], *row["anchors"].values()]
    parts += [state["interviewer_action"] for state in policy["evidence_state_rules"].values()]
    return policy["standardized_alternative_scenario"]["enabled"], " ".join(parts)


@pytest.mark.parametrize("method", ["상황면접", "토론면접", "인바스켓면접", "직무지식면접", "창의적 문제해결력면접"])
def test_method_without_a_substitute_scenario_does_not_ask_for_one(method: str) -> None:
    enabled, text = _rule_text(method)
    assert enabled is False
    assert "대체상황" not in text and "유사경험" not in text
    assert "주질문과 정해진 꼬리질문을 모두 한 뒤에도" in text


def test_experience_interview_keeps_the_substitute_scenario_rule() -> None:
    enabled, text = _rule_text("경험면접")
    assert enabled is True
    assert "유사경험 확인과 표준화 대체상황 제시 뒤에도" in text and "정해진 꼬리질문을 모두" not in text


@pytest.mark.parametrize("reviewed", [1, 8])
def test_review_feedback_fits_in_the_part_of_the_prompt_that_is_sent(monkeypatch, reviewed: int) -> None:
    codes = [f"02020302{index:02d}_25v3" for index in range(2)]
    events = [
        {
            "ncs_code": code,
            "verdict": "needs_edit",
            "issue_codes": ["legal_or_bias_risk"],
            "question_text": f"{index}번째 급여대장 업무에서 출신 지역이 도움이 된 " + "경험과 처리 근거 " * 20,
        }
        for index in range(reviewed)
        for code in codes
    ]
    monkeypatch.setattr(main, "list_question_quality_feedback", lambda codes, limit: events)
    earlier = [f"{index}번째 급여대장 업무에서 " + "처리 근거와 확인한 내용 " * 20 for index in range(20)]

    context = main._reviewed_history_context(earlier, [{"ncsClCd": code} for code in codes])

    sent = context[:2200]
    assert "이전 거절·수정 피드백" in sent and "법적·블라인드 채용 위험" in sent
    assert sent.count("번째 급여대장 업무에서 처리 근거") >= 3, "피할 문항도 함께 들어가야 함"
    whole = main._quality_feedback_context([{"ncsClCd": code} for code in codes]).splitlines()
    kept = context.split("[반복 금지")[0].strip().splitlines()
    assert set(kept) <= {*whole, ""}, "의견을 줄 가운데에서 끊지 않아야 함"


def test_failed_save_does_not_leave_the_saved_values_in_the_log() -> None:
    from app.db import engine

    with pytest.raises(Exception) as caught, engine.connect() as connection:
        connection.exec_driver_sql("insert into no_such_table values (?)", ("2026 급여담당(홍길동).hwp",))
    assert "no_such_table" in str(caught.value) and "홍길동" not in str(caught.value)
