"""면접위원에게 나눠 주는 질문 목록(화면과 복사본)에 진행에 필요한 내용이 빠지지 않는지 봄."""

from __future__ import annotations

import json

import pytest

from app.main import (
    _behavior_anchored_evaluation,
    _build_generated_question_text_rows,
    _extract_all_generated_question_items,
    _extract_generated_question_items,
    _normalize_generated_questions,
    _structured_follow_ups_for_question,
)
from tests.test_frontend_document_switching import _run, _slice

POINTS = [
    "요구사항과 기준을 확인해 맡은 범위를 정한다.",
    "자료를 대조하고 우선순위를 판단해 직접 처리한다.",
    "결과를 문서·수치·기록으로 확인한다.",
    "실제 결과와 개선할 점을 설명한다.",
]
PAGE = """
class Node {
  constructor() { this.children = []; this.own = ''; this.style = {}; }
  appendChild(child) { this.children.push(child); return child; }
  addEventListener() {}
  set innerHTML(value) { this.children = []; this.own = value; }
  set textContent(value) { this.children = []; this.own = String(value); }
  get textContent() { return [this.own, ...this.children.map(child => child.textContent)].filter(Boolean).join('\\n'); }
}
const nodes = {};
const document = {
  getElementById: (id) => (nodes[id] ||= new Node()),
  createElement: () => new Node(),
  createTextNode: (text) => { const node = new Node(); node.own = text; return node; },
};
let currentQuestions = []; let currentQPage = 0; const questionListMode = 'all'; const QUESTION_PAGE_SIZE = 5;
const currentQualityControl = null; const questionReviewStates = new Map();
const rememberQuestions = () => {}; const updateQNav = () => {};
"""


def _question(method: str, question: str, follow_ups: list[str]) -> dict:
    return {
        "question": question,
        "type": method,
        "ncsClCd": "0202030201_25v3",
        "competency": "인력채용",
        "question_source": "openai_api",
        "follow_ups": follow_ups,
        "structured_follow_ups": _structured_follow_ups_for_question(method, follow_ups, POINTS),
        "evaluation_points": POINTS,
        "assessment_guide": _behavior_anchored_evaluation(method, "채용 기준 확인", POINTS, "기술"),
    }


def _sheet(question: dict) -> dict[str, str]:
    """담당자가 보는 화면 글과 '목록 복사'로 나가는 글."""

    rows = _build_generated_question_text_rows({"interview_questions": [question]})
    return _run(
        PAGE
        + _slice("const INTERVIEW_PROBE_TRIGGER_LABELS", "function releasedPayloadForDisplay(")
        + _slice("function buildGeneratedQuestionsText(", "function renderGeneratedQuestionsText(")
        + f"""
const rows = {json.dumps(rows, ensure_ascii=False)};
renderQuestionList(rows);
console.log(JSON.stringify({{ screen: nodes.questionList.textContent, copied: buildGeneratedQuestionsText(rows) }}));
"""
    )


FOLLOW_UPS = ["어떤 기준을 먼저 확인했습니까?", "왜 그렇게 판단했습니까?", "결과는 무엇으로 확인했습니까?"]


def test_shared_alternative_scenario_reaches_the_interviewer() -> None:
    question = _question("경험면접", "채용 기준을 확인해 처리한 경험을 말씀해 주세요.", FOLLOW_UPS)
    prompt = question["assessment_guide"]["candidate_evidence_policy"]["standardized_alternative_scenario"]["prompt"]

    for text in _sheet(question).values():
        assert prompt in text
        assert "추가 사실을 임의로 만들지 않는다" in text
        assert "Σ(차원점수 × 차원가중치) ÷ 100" in text


def test_common_task_questions_do_not_offer_a_second_scenario() -> None:
    question = _question("상황면접", "마감 전에 자료가 서로 다릅니다. 어떻게 처리하시겠습니까?", FOLLOW_UPS)

    for text in _sheet(question).values():
        assert "대체상황 제시 방법" not in text


@pytest.mark.parametrize("length", [420, 480, 1200])
def test_long_questions_and_follow_ups_are_not_cut_short(length: int) -> None:
    ending = "어느 안을 택할지 근거와 함께 말씀해 주세요."
    question = ("두 부서가 낸 예산 자료가 서로 다릅니다. " * 80)[: length - len(ending)].strip()
    question = f"{question}{ending}"
    follow_up = ("그 판단을 바꾼 자료는 무엇이었습니까. " * 20)[:300].strip() + " 어떻게 확인했습니까?"
    item = _question("토론면접", question, [follow_up, *FOLLOW_UPS[1:]])
    strategy = {"interview_questions": [item]}

    rows = [
        _extract_all_generated_question_items(strategy)[0],
        _extract_generated_question_items(strategy)[0],
        _normalize_generated_questions([item])[0],
    ]
    for row in rows:
        assert row["question"] == question
        assert row["follow_ups"][0] == follow_up
    for text in _sheet(item).values():
        assert question in text and follow_up in text
        assert text.count("항상 질문") == 1
