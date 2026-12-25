"""발표 문항이 여러 능력단위로 나뉠 때 자료·과제·산출물이 문항의 능력단위와 맞는지 봄."""

from __future__ import annotations

from app.main import _attach_presentation_material_packet, _build_presentation_material_packet

FIRST = {
    "ncsClCd": "0202030201_25v3",
    "ncsSubdCdnm": "인사",
    "compeUnitName": "인력채용",
    "compeUnitDef": "채용 계획을 세우고 전형을 운영하는 능력",
}
SECOND = {
    "ncsClCd": "0202030204_25v3",
    "ncsSubdCdnm": "인사",
    "compeUnitName": "교육훈련 운영",
    "compeUnitDef": "교육 수요를 조사하고 과정을 운영하는 능력",
}


def _inputs() -> dict:
    return {
        "interview_methods": ["발표면접"],
        "jd_text": "채용 계획 수립. 교육 과정 운영.",
        "notice_text": "인사 담당자는 채용과 교육을 맡는다.",
        "duty_text": "",
        "question_plan": {"selected_items": [{"detail": "인사", "enabled": True, "main_count": 2}]},
        "ncs_matches": [FIRST, SECOND],
        "ncs_ksa": [
            {"ncsClCd": FIRST["ncsClCd"], "factorName": "전형 기준 설정"},
            {"ncsClCd": SECOND["ncsClCd"], "factorName": "교육 수요 분석"},
        ],
        "supplemental_text": "",
    }


def _question(unit: dict, method: str = "발표면접") -> dict:
    return {"type": method, "ncsClCd": unit["ncsClCd"], "competency": unit["compeUnitName"], "task_conditions": {}}


def test_each_presentation_question_gets_the_material_of_its_own_unit() -> None:
    inputs = _inputs()
    packet = _build_presentation_material_packet(**inputs)
    strategy = {"interview_questions": [_question(FIRST), _question(SECOND), _question(SECOND, "상황면접")]}

    _attach_presentation_material_packet(strategy, packet, inputs)

    first, second, other = strategy["interview_questions"]
    assert first["presentation_material"] == packet
    assert second["presentation_material"]["competency"] == "교육훈련 운영"
    assert second["presentation_material"]["focus"] == "교육 수요 분석"
    conditions = second["task_conditions"]
    assert "교육훈련 운영" in conditions["presentation_task"]
    assert "인력채용" not in str(conditions) and "전형 기준 설정" not in str(conditions)
    assert "presentation_material" not in other and other["task_conditions"] == {}
    assert strategy["presentation_material"] == packet


def test_unknown_unit_keeps_the_representative_material() -> None:
    inputs = _inputs()
    packet = _build_presentation_material_packet(**inputs)
    strategy = {"interview_questions": [_question({**SECOND, "ncsClCd": "9999999999_25v1"})]}

    _attach_presentation_material_packet(strategy, packet, inputs)

    assert strategy["interview_questions"][0]["presentation_material"] == packet
