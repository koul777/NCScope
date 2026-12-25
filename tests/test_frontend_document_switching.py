"""여러 채용 건을 이어서 처리할 때 화면이 앞 건의 값을 섞지 않는지 봄."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

INDEX_HTML = Path(__file__).resolve().parents[1] / "app" / "static" / "index.html"


def _script() -> str:
    return re.findall(r"<script>([\s\S]*?)</script>", INDEX_HTML.read_text(encoding="utf-8"))[0]


def _slice(start: str, end: str) -> str:
    script = _script()
    begin = script.index(start)
    return script[begin : script.index(end, begin)]


def _run(source: str) -> object:
    node = shutil.which("node")
    assert node, "node가 필요함"
    done = subprocess.run(
        [node, "--input-type=commonjs"], input=source, text=True, encoding="utf-8",
        capture_output=True, check=False,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def _merge_functions() -> str:
    return _slice("const documentTextLines", "function reviewedConvergenceSuggestions(")


def test_replacing_a_document_removes_only_its_own_lines() -> None:
    result = _run(
        _merge_functions()
        + """
const el = { value: '직접 적은 업무' };
mergeTextareaValue(el, '채용계획 수립\\n면접 운영', 'jd');
mergeTextareaValue(el, '면접 운영\\n공고 전용 업무', 'notice');
clearDocumentText('jd');
mergeTextareaValue(el, '전기설비 점검', 'jd');
console.log(JSON.stringify(el.value.split('\\n')));
"""
    )
    assert sorted(result) == sorted(["직접 적은 업무", "면접 운영", "공고 전용 업무", "전기설비 점검"])


def test_merge_keeps_the_more_detailed_line_once() -> None:
    result = _run(
        _merge_functions()
        + """
const el = { value: '' };
mergeTextareaValue(el, '채용계획 수립\\n면접 운영', 'jd');
mergeTextareaValue(el, '채용계획 수립 및 면접위원 위촉\\n면접운영', 'notice');
console.log(JSON.stringify(el.value.split('\\n')));
"""
    )
    assert result == ["채용계획 수립 및 면접위원 위촉", "면접 운영"]


@pytest.mark.parametrize(
    ("detail", "expected"),
    [
        ("uploaded file is empty", "내용이 없습니다"),
        ("jd_file could not be parsed by Kordoc", "읽지 못했습니다"),
        ("jd_file exceeds MAX_UPLOAD_MB (20 MB)", "허용 크기"),
        ("notice_file is not a readable ZIP archive", "손상"),
        ("jd_review_json.review_session_id is expired or unknown", "만료"),
        ({"code": "document_parse_concurrency_limit_reached", "retryable": True}, "잠시 뒤"),
        ({"code": "document_structure_limit_exceeded"}, "표나 줄"),
    ],
)
def test_parse_errors_are_shown_in_korean(detail: object, expected: str) -> None:
    source = (
        _slice("function apiErrorMessage(", "function syncGenerationButtonState(")
        + _slice("const API_ERROR_CODE_MESSAGES", "// 보완 텍스트 칸에")
        + f"console.log(JSON.stringify(readableApiError({json.dumps(json.dumps({'detail': detail}))})));"
    )
    message = _run(source)
    assert expected in message
    assert "{" not in message and "_file" not in message


def test_late_parse_responses_and_edits_after_confirmation_are_guarded() -> None:
    script = _script()
    assert script.count("if (requestId !== jdParseRequestId) return;") >= 3
    assert script.count("if (requestId !== noticeParseRequestId) return;") >= 2
    assert "[reviewDuties, reviewQualifications, reviewPreferences].forEach" in script


def test_copied_list_is_numbered_by_visible_order() -> None:
    body = _slice("function buildGeneratedQuestionsText(", "const question = String(")
    assert "const no = position + 1;" in body
    assert "item.index" not in body


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Failed to fetch", "서버와 연결되지 않았습니다"),
        ("NetworkError when attempting to fetch resource.", "서버와 연결되지 않았습니다"),
        ("uploaded file is empty", "내용이 없습니다"),
        ("검토 세션을 확인해 주세요.", "검토 세션을 확인해 주세요."),
    ],
)
def test_connection_failures_are_explained_in_korean(message: str, expected: str) -> None:
    result = _run(
        _slice("const API_ERROR_CODE_MESSAGES", "function readableApiError(")
        + f"console.log(JSON.stringify(thrownErrorText(new Error({json.dumps(message)}))));"
    )
    assert expected in result


def test_edited_jd_lines_replace_the_copied_supplement_lines() -> None:
    result = _run(
        _merge_functions()
        + """
const el = { value: '직접 적은 업무' };
mergeTextareaValue(el, '회계 업무\\n예산 편성\\n결산', 'jd');
mergeTextareaValue(el, '예산 편성', 'notice');
el.value = el.value.split('\\n').filter(line => line !== '결산').join('\\n');
const moved = syncDocumentText(el, '시설 점검\\n결산', 'jd');
const again = syncDocumentText(el, '시설 점검\\n결산', 'jd');
console.log(JSON.stringify({ moved, again, lines: el.value.split('\\n') }));
"""
    )
    # 회계 업무는 고쳐져 빠지고, 예산 편성은 공고문에도 있어 남고, 담당자가 지운 결산은 되살아나지 않음.
    assert result == {"moved": True, "again": False, "lines": ["직접 적은 업무", "예산 편성", "시설 점검"]}


@pytest.mark.parametrize(
    ("requested", "has_row", "expected"),
    [(0, True, "질문을 만들 세분류를 선택해 주세요"), (0, False, None), (3, True, None), (7, True, "주질문을 5개 이하로 조정")],
)
def test_empty_question_plan_is_stopped_before_generation(requested: int, has_row: bool, expected: str | None) -> None:
    result = _run(
        f"""
const questionPlanRows = {{ querySelector: () => {json.dumps(has_row)} || null }};
const renderQuestionPlanCapacity = () => ({{ requested: {requested}, maximum: 5, exceeded: {requested} > 5 }});
"""
        + _slice("function generationCapacityBlockReason()", "function renderQuestionPlanRows()")
        + "console.log(JSON.stringify(generationCapacityBlockReason()?.button ?? null));"
    )
    assert result == expected


@pytest.mark.parametrize(
    ("typed", "expected"), [("9", "5"), ("-1", "0"), ("2.4", "2"), ("", "1"), ("abc", "1"), ("3", "3")]
)
def test_count_boxes_show_the_number_that_is_sent(typed: str, expected: str) -> None:
    result = _run(
        _slice("function clampCountInput(", "defaultFollowCount.addEventListener('change'")
        + f"const input = {{ value: {json.dumps(typed)} }}; clampCountInput(input, 0, 5, 1);"
        + "console.log(JSON.stringify(input.value));"
    )
    assert result == expected


# 화면 요소와 표시 함수는 아무 일도 하지 않는 대역으로 두고, 요청과 상태만 봄.
_STUBS = """
const nothing = new Proxy(function () {}, {
  get: (_, key) => (key === Symbol.toPrimitive ? () => '' : nothing),
  set: () => true,
  apply: () => nothing,
});
const known = new Set(__KNOWN__);
const page = new Proxy({}, {
  has: (_, key) => typeof key === 'string' && !(key in globalThis) && !known.has(key),
  get: (_, key) => (key === Symbol.unscopables ? undefined : nothing),
});
"""


def _with_page(known: list[str], declared: str, functions: str, scenario: str) -> object:
    return _run(
        _STUBS.replace("__KNOWN__", json.dumps([*known, "nothing", "known", "page"]))
        + declared
        + f"with (page) {{ {functions}\n(async () => {{ {scenario} }})(); }}"
    )


@pytest.mark.parametrize(
    ("kind", "parse", "end", "discard"),
    [
        ("jd", "parseJdForReview", "async function parseNoticeForReview(", "discardJdReview"),
        ("notice", "parseNoticeForReview", "\n    function ", "discardNoticeReview"),
    ],
)
def test_replacing_or_removing_a_file_stops_the_request_in_flight(kind: str, parse: str, end: str, discard: str) -> None:
    counter, abort = f"{kind}ParseRequestId", f"{kind}ParseAbort"
    result = _with_page(
        [counter, abort, "signals", "fetch", parse, discard, "requestId", "file", "requestSignal"],
        f"""
let {counter} = 0; let {abort} = null; const signals = [];
globalThis.fetch = (_, options) => {{ signals.push(options.signal); return new Promise(() => {{}}); }};
globalThis.FormData = class {{ append() {{}} }};
""",
        _slice("function requestSignal(", "let reviewAbilityAbort")
        + _slice(f"async function {parse}(", end) + _slice(f"function {discard}()", "\n    }\n") + "\n    }\n",
        f"""
{parse}({{ name: 'a.pdf' }}); {parse}({{ name: 'b.pdf' }});
const afterReplace = signals.map(signal => signal.aborted);
{discard}();
console.log(JSON.stringify({{ afterReplace, afterRemove: signals.map(signal => signal.aborted) }}));
process.exit(0);
""",
    )
    assert result == {"afterReplace": [True, False], "afterRemove": [True, True]}


def test_engine_status_that_never_answers_releases_the_buttons() -> None:
    result = _with_page(
        ["generationProviderRequestId", "generationProviderLoading", "generationProviderLoadError",
         "generationProviderStatus", "loadGenerationProviderStatus", "thrownErrorText", "API_ERROR_CODE_MESSAGES",
         "API_ERROR_TEXT_MESSAGES", "koreanApiErrorText"],
        """
let generationProviderRequestId = 0; let generationProviderLoading = false;
let generationProviderLoadError = ''; let generationProviderStatus = null;
AbortSignal.timeout = (ms) => {
  if (ms > 30000) throw new Error('제한 시간이 너무 김');
  return AbortSignal.abort(new DOMException('signal timed out', 'TimeoutError'));
};
globalThis.fetch = async (_, { signal }) => { signal.throwIfAborted(); };
""",
        _slice("async function loadGenerationProviderStatus()", "function scheduleGenerationProviderDetection(")
        + _slice("const API_ERROR_CODE_MESSAGES", "function readableApiError("),
        """
await loadGenerationProviderStatus();
console.log(JSON.stringify({ loading: generationProviderLoading, error: generationProviderLoadError }));
""",
    )
    assert result["loading"] is False
    assert "너무 늦어" in result["error"]


def test_long_reviewed_text_is_stopped_before_it_is_copied() -> None:
    result = _run(
        """
const box = value => ({ value });
const UPLOAD_TEXT_FIELD_LIMITS = { dutyText: 3000, qualificationText: 2400, preferenceText: 2400 };
const reviewDuties = box('가'.repeat(3001)); const reviewQualifications = box('나'); const reviewPreferences = box('');
"""
        + _slice("function reviewTextLimits()", "function textBoundaryIssue(")
        + _slice("function firstTooLongText(", "function clientInputBoundaryIssue(")
        + "console.log(JSON.stringify(firstTooLongText(reviewTextLimits()).message));"
    )
    assert result == "직무기술서 수행업무은(는) 3,000자 이하로 입력해 주세요. 현재 3,001자입니다."
    confirm = _slice("btnConfirmReview.addEventListener('click'", "btnConfirmNoticeReview.addEventListener")
    assert confirm.index("firstTooLongText(reviewTextLimits())") < confirm.index("syncDocumentText(")


def test_changing_the_job_ends_the_same_condition_wording() -> None:
    result = _with_page(
        ["btn", "runHint", "currentQuestions", "resultsStale", "inputMode", "document", "staleNotice",
         "generationProviderBlockReason", "clientInputBoundaryIssue", "generationCapacityBlockReason",
         "questionPlanCapacityState", "jdFile", "noticeFile", "reviewConfirmed", "noticeReviewConfirmed",
         "setResultsStale", "refreshRunButtonState", "nextQuestionButtonText", "inputRevision",
         "questionGenerationInFlight", "pendingQuestionReviewCount", "jdParsing", "noticeParsing",
         "syncGenerationButtonState"],
        """
const btn = { style: {} }; const runHint = {}; let currentQuestions = [{ question: '앞 채용 건 질문' }]; let resultsStale = false;
const inputMode = { value: 'upload' }; const staleNotice = { hidden: true };
const document = { getElementById: () => staleNotice };
const generationProviderBlockReason = () => null; const clientInputBoundaryIssue = () => null;
const generationCapacityBlockReason = () => null; const questionPlanCapacityState = () => ({ requested: 1 });
const jdFile = { files: [{}] }; const noticeFile = { files: [{}] };
let reviewConfirmed = true; let noticeReviewConfirmed = true;
let questionGenerationInFlight = false; const pendingQuestionReviewCount = 0; const jdParsing = false; const noticeParsing = false;
""",
        _slice("function setResultsStale(", "function currentQuestionTexts()")
        + _slice("function syncGenerationButtonState(", "function beginQuestionReviewRequest(")
        + _slice("function nextQuestionButtonText(", "function setFlowStep("),
        """
const read = () => { refreshRunButtonState(); return [btn.textContent, staleNotice.hidden]; };
const same = read(); setResultsStale(true); const changed = read(); setResultsStale(false);
const renewed = read(); questionGenerationInFlight = true;
console.log(JSON.stringify({ same, changed, renewed, running: [read()[0], btn.disabled] }));
""",
    )
    assert result["running"] == ["실행 중...", True], "만드는 중에는 다른 단추를 눌러도 다시 켜지지 않아야 함"
    assert result["same"] == ["같은 조건으로 다른 질문 1개 생성", True] == result["renewed"]
    assert result["changed"] == ["NCS KSA 기반 면접 질문 1개 생성", False]
    script = _script()
    for source in ("document.getElementById('jdFile')", "noticeFile", "ncsSelect", "noticeText"):
        handler = script[script.index(f"{source}.addEventListener('change'") :][:200]
        assert "setResultsStale(true);" in handler, source


def test_changing_a_confirmed_value_brings_back_the_confirm_button() -> None:
    result = _with_page(
        ["btnConfirmReview", "jdReviewStatus", "reviewConfirmed", "unconfirmJdReview"],
        """
const btnConfirmReview = { textContent: '검토 확정 완료', style: {} }; const jdReviewStatus = {}; let reviewConfirmed = true;
""",
        _slice("function unconfirmJdReview(", "reviewNcsDetail.addEventListener('change'"),
        """
unconfirmJdReview('다시 확정해 주세요.');
console.log(JSON.stringify([btnConfirmReview.textContent, jdReviewStatus.textContent, reviewConfirmed]));
""",
    )
    assert result == ["추출 결과 검토·확정", "다시 확정해 주세요.", False]
    handlers = _slice("reviewNcsDetail.addEventListener('change'", "interviewMethodSelect?.addEventListener")
    assert handlers.count("unconfirmJdReview(") == 4


def test_candidate_choice_starts_from_the_current_job() -> None:
    result = _with_page(
        ["noticeText", "evalTextManual", "dutyText", "evalText", "reviewDuties", "inputMode", "handleNcsMatchError"],
        """
const noticeText = { value: '회계 전표처리' }; const evalTextManual = { value: '앞 채용 건 평가항목' };
const dutyText = { value: '시설 안전점검' }; const evalText = { value: '' }; const reviewDuties = { value: '' };
const inputMode = { value: 'upload' };
""",
        _slice("function handleNcsMatchError(", "function handleApiFailure("),
        """
handleNcsMatchError({ unmatched_detail_terms: ['시설'], suggested_ncs_units: [{}] });
console.log(JSON.stringify([inputMode.value, noticeText.value, evalTextManual.value]));
""",
    )
    assert result == ["manual", "시설 안전점검", ""]


@pytest.mark.parametrize(("status", "expected"), [(413, "용량"), (504, "제한 시간"), (500, "잠시 뒤")])
def test_gateway_error_pages_are_not_shown_as_they_are(status: int, expected: str) -> None:
    message = _run(
        _slice("async function readApiResponse(", "function apiErrorMessage(")
        + _slice("function unreadableResponseText(", "function readableApiError(")
        + f"readApiResponse(new Response('<html>Gateway</html>', {{ status: {status} }}))"
        + ".then(data => console.log(JSON.stringify(data.detail)));"
    )
    assert expected in message and "<" not in message


def test_lines_typed_by_the_person_survive_every_document() -> None:
    result = _run(
        _merge_functions()
        + """
const el = { value: '급여 지급\\n면접 운영' };
const show = () => el.value.split('\\n').sort();
mergeTextareaValue(el, '급여 지급 및 연말정산\\n면접 운영\\n채용 공고', 'notice');
const first = show();
clearDocumentText('notice');
const between = show();
mergeTextareaValue(el, '교육 운영', 'notice');
syncDocumentText(el, '교육 과정 운영', 'notice');
const last = show();
el.value = '교육 과정 운영';
mergeTextareaValue(el, '급여 지급', 'jd');
clearDocumentText('jd');
console.log(JSON.stringify({ first, between, last, deleted: show() }));
"""
    )
    assert result["first"] == sorted(["급여 지급", "급여 지급 및 연말정산", "면접 운영", "채용 공고"])
    assert result["between"] == ["급여 지급", "면접 운영"]
    assert result["last"] == sorted(["급여 지급", "면접 운영", "교육 과정 운영"])
    assert result["deleted"] == ["교육 과정 운영"], "지운 줄은 문서가 다시 넣어도 사람이 적은 줄로 보지 않음"


def test_questions_made_for_the_previous_document_are_marked() -> None:
    handler = _slice("btn.onclick = async", "btnSearchNcs.onclick")
    assert handler.index("const requestInputRevision = inputRevision;") < handler.index("await fetch(")
    assert handler.index("render(data);") < handler.index("setResultsStale(inputRevision !== requestInputRevision);")
    result = _with_page(
        ["resultsStale", "currentQuestions", "document", "notice", "setResultsStale", "inputRevision"],
        """
let resultsStale = false; const currentQuestions = [{}]; const notice = { hidden: true };
const document = { getElementById: () => notice };
""",
        _slice("function setResultsStale(", "function currentQuestionTexts()"),
        """
const started = inputRevision;
setResultsStale(inputRevision !== started); const same = notice.hidden;
setResultsStale(true); setResultsStale(inputRevision !== started);
console.log(JSON.stringify([same, notice.hidden]));
""",
    )
    assert result == [True, False]


@pytest.mark.parametrize(
    ("known", "start", "end", "act"),
    [
        ("interviewMethodSelect", "interviewMethodSelect?.addEventListener('change'", "defaultMainCount.addEventListener", "handler();"),
        ("markNoticeReviewDirty", "function markNoticeReviewDirty(", "\n    function ", "markNoticeReviewDirty();"),
        ("unconfirmJdReview", "function unconfirmJdReview(", "reviewNcsDetail.addEventListener('change'", "unconfirmJdReview();"),
    ],
)
def test_changing_a_condition_marks_the_questions_on_screen(known: str, start: str, end: str, act: str) -> None:
    result = _with_page(
        ["resultsStale", "currentQuestions", "document", "notice", "setResultsStale", "inputRevision", "handler",
         "interviewMethodSelect", known],
        """
let resultsStale = false; const currentQuestions = [{}]; const notice = { hidden: true }; let handler;
const document = { getElementById: () => notice };
const interviewMethodSelect = { addEventListener: (_, listener) => { handler = listener; } };
""",
        _slice("function setResultsStale(", "function currentQuestionTexts()") + _slice(start, end),
        act + "console.log(JSON.stringify([resultsStale, notice.hidden]));",
    )
    assert result == [True, False]


def test_asking_for_more_questions_still_avoids_the_earlier_ones() -> None:
    result = _run(
        _slice("function normalizedQuestionHistoryKey(", "function setResultsStale(").rsplit("//", 1)[0]
        + """
const MAX_QUESTION_HISTORY_ITEMS = 50;
let questionHistory = []; let questionHistoryContext = ''; let questionGenerationOffset = 0;
const context = (method, main, follow) => 'upload|' + JSON.stringify({
  questionPlanItems: [{ detail: '인사', enabled: true, main_count: main, follow_up_count: follow }], interviewMethods: [method],
});
prepareQuestionHistory(context('경험면접', 1, 3)); rememberQuestions([{ question: '채용 계획을 세운 경험은?' }]);
questionGenerationOffset = 1;
prepareQuestionHistory(context('경험면접', 3, 4)); const more = [questionHistory.length, questionGenerationOffset];
prepareQuestionHistory(context('상황면접', 3, 4)); const other = [questionHistory.length, questionGenerationOffset];
console.log(JSON.stringify({ more, other }));
"""
    )
    assert result == {"more": [1, 1], "other": [0, 0]}


def test_copy_button_says_whether_the_list_was_copied() -> None:
    assert re.search(r'<button id="btnCopyGeneratedQuestionsText"[^>]*\bdisabled>', INDEX_HTML.read_text(encoding="utf-8"))
    result = _with_page(
        ["btnCopyGeneratedQuestionsText", "generatedQuestionsText", "renderGeneratedQuestionsText",
         "copyGeneratedQuestionsText", "buildGeneratedQuestionsText", "document", "navigator", "window", "copies",
         "questionTextCopyTimer"],
        """
const btnCopyGeneratedQuestionsText = { disabled: true, textContent: '목록 복사' };
const generatedQuestionsText = { value: '', select() {} };
const buildGeneratedQuestionsText = (items) => items.join('\\n'); let questionTextCopyTimer = 0;
let copies = true; const document = { execCommand: () => copies }; const window = { setTimeout: () => 1, clearTimeout() {} };
const navigator = { clipboard: { writeText: () => Promise.reject(new Error('막힘')) } };
""",
        _slice("function renderGeneratedQuestionsText(", "function renderNcs("),
        """
const press = async () => { copyGeneratedQuestionsText(); await new Promise((done) => setTimeout(done)); return btnCopyGeneratedQuestionsText.textContent; };
renderGeneratedQuestionsText(['1. 질문']); const filled = btnCopyGeneratedQuestionsText.disabled;
const copied = await press(); copies = false; const failed = await press();
renderGeneratedQuestionsText([]); const emptied = btnCopyGeneratedQuestionsText.disabled;
console.log(JSON.stringify({ filled, copied, failed, emptied }));
""",
    )
    assert result == {
        "filled": False, "copied": "복사 완료", "failed": "복사 안 됨 · 아래 글을 Ctrl+C로 복사", "emptied": True,
    }


def test_cancelling_works_in_a_browser_without_combined_signals() -> None:
    result = _run(
        "AbortSignal.any = undefined;"
        + _slice("function requestSignal(", "let reviewAbilityAbort")
        + "const c = new AbortController(); const signal = requestSignal(c, 1000); c.abort();"
        + "console.log(JSON.stringify(signal.aborted));"
    )
    assert result is True


def test_pressing_enter_again_while_searching_asks_only_once() -> None:
    result = _with_page(
        ["btnSearchNcs", "ncsSearch", "loadNcsOptions", "press", "asked"],
        """
const btnSearchNcs = { disabled: false }; let press; let asked = 0;
const ncsSearch = { value: '인사', addEventListener: (_, handler) => { press = handler; } };
const loadNcsOptions = () => { asked += 1; return new Promise(resolve => setTimeout(resolve, 10)); };
""",
        _slice("btnSearchNcs.onclick = async", "btnRefreshNcs.onclick = async")
        + _slice("ncsSearch.addEventListener('keydown'", "inputMode.addEventListener("),
        """
const enter = { key: 'Enter', preventDefault() {} };
await Promise.all(Array.from({ length: 10 }, () => press(enter)));
const first = asked;
await press(enter);
console.log(JSON.stringify([first, asked, btnSearchNcs.disabled]));
""",
    )
    assert result == [1, 2, False]


def test_choosing_another_detail_stops_the_unit_lookup_in_flight() -> None:
    result = _with_page(
        ["reviewAbilityRequestId", "reviewAbilityAbort", "signals", "requestSignal",
         "loadReviewedOfficialAbilityUnits", "clearJdReviewExtractedFields", "abilityUnitsForReviewedDetail"],
        """
let reviewAbilityRequestId = 0; const signals = [];
const abilityUnitsForReviewedDetail = () => [];
globalThis.fetch = (_, options) => { signals.push(options.signal); return new Promise(() => {}); };
""",
        _slice("function requestSignal(", "function positionedAbilityItemsForReviewedDetail(")
        + _slice("function clearJdReviewExtractedFields()", "\n    }\n") + "\n    }\n",
        """
for (const detail of ['인사', '총무', '인사']) loadReviewedOfficialAbilityUnits({}, detail);
const afterChange = signals.map(signal => signal.aborted);
clearJdReviewExtractedFields();
console.log(JSON.stringify([afterChange, signals.at(-1).aborted]));
process.exit(0);
""",
    )
    assert result == [[True, True, False], True]


def test_slow_answer_for_an_earlier_posting_does_not_replace_the_chosen_one() -> None:
    result = _with_page(
        ["alioInspectAbort", "alioAttachmentList", "alioSourceStatus", "shown", "renderAlioAttachments",
         "requestSignal", "inspectAlioUrl", "answer"],
        """
let alioInspectAbort = null; let shown = ['앞 공고의 첨부'];
const alioAttachmentList = { replaceChildren() { shown = []; } }; const alioSourceStatus = { textContent: '' };
const renderAlioAttachments = data => { shown = data.attachments; };
globalThis.fetch = (_, { body, signal }) => new Promise((resolve, reject) => {
  signal.addEventListener('abort', () => reject(signal.reason));
  const { url } = JSON.parse(body);
  const answer = { ok: true, text: async () => JSON.stringify({ status: 'ok', attachments: [`${url}의 첨부`] }) };
  setTimeout(() => resolve(answer), url === '첫 공고' ? 60 : 5);
});
""",
        _slice("function requestSignal(", "let reviewAbilityAbort")
        + _slice("async function inspectAlioUrl(", "btnInspectAlio.addEventListener("),
        """
const slow = inspectAlioUrl('첫 공고');
const waiting = [...shown];
const quick = inspectAlioUrl('둘째 공고');
const results = await Promise.allSettled([slow, quick]);
await new Promise(resolve => setTimeout(resolve, 80));
console.log(JSON.stringify({ waiting, shown, states: results.map(r => r.status), status: alioSourceStatus.textContent }));
process.exit(0);
""",
    )
    assert result == {
        "waiting": [], "shown": ["둘째 공고의 첨부"], "states": ["fulfilled", "fulfilled"],
        "status": "ALIO 조회가 완료되었습니다.",
    }


@pytest.mark.parametrize(
    ("start", "end", "press"),
    [
        ("const submit = async (verdict) =>", "approve.addEventListener('click'", "await submit('approve');"),
        ("rollback.addEventListener('click', async", "review.appendChild(issue);", "await undo();"),
    ],
)
def test_review_that_never_gets_an_answer_releases_the_generate_button(start: str, end: str, press: str) -> None:
    result = _with_page(
        ["questionReviewStates", "reviewStateKey", "pending", "beginQuestionReviewRequest", "endQuestionReviewRequest",
         "submit", "undo", "rollback", "thrownErrorText", "limits"],
        """
const reviewStateKey = 'a'; const questionReviewStates = new Map([['a', { phase: START, reviewId: 7 }]]);
let pending = 0; const limits = []; let undo;
const rollback = { addEventListener: (_, handler) => { undo = handler; } };
const beginQuestionReviewRequest = () => { pending += 1; }; const endQuestionReviewRequest = () => { pending -= 1; };
AbortSignal.timeout = (ms) => { limits.push(ms); return AbortSignal.abort(new DOMException('', 'TimeoutError')); };
globalThis.fetch = (_, { signal }) => (signal ? Promise.reject(signal.reason) : new Promise(() => {}));
""".replace("START", "'idle'" if "submit" in press else "'recorded'"),
        _slice(start, end) + _slice("function thrownErrorText(", "// 배포 환경의"),
        f"""
{press}
console.log(JSON.stringify({{ pending, short: limits[0] <= 60000, message: questionReviewStates.get('a').message }}));
""",
    )
    assert result["pending"] == 0 and result["short"] is True
    assert "너무 늦어" in result["message"]


def test_generation_waits_longer_than_the_server_limit_but_not_forever() -> None:
    script = _script()
    limit = int(re.search(r"GENERATION_WAIT_LIMIT_MS = (\d+);", script)[1])
    assert 300_000 < limit <= 600_000
    assert script.count("signal: AbortSignal.timeout(GENERATION_WAIT_LIMIT_MS)") == 2


def test_posting_list_stays_when_the_first_posting_cannot_be_read() -> None:
    result = _with_page(
        ["alioInspectAbort", "alioSourceStatus", "alioPostingChoice", "alioPostingSelect", "alioAttachmentList",
         "document", "requestSignal", "inspectAlioUrl", "renderAlioAttachments", "asked"],
        """
let alioInspectAbort = null; const asked = []; const alioSourceStatus = { textContent: '' };
const alioPostingChoice = { hidden: true };
const alioAttachmentList = { text: '', replaceChildren() { this.text = ''; }, append(...items) { this.text += items.map(x => x.textContent || '').join(); } };
const alioPostingSelect = { value: '첫 공고', replaceChildren() {}, append() {} };
const document = { createElement: () => ({ style: {}, addEventListener() {}, append() {} }) };
globalThis.fetch = async (_, { body }) => {
  const { url } = JSON.parse(body); asked.push(url);
  if (url === '첫 공고') return { ok: false, text: async () => JSON.stringify({ detail: '첨부 목록을 읽지 못했습니다.' }) };
  const postings = ['첫 공고', '둘째 공고'].map(name => ({ url: name, title: name }));
  return { ok: true, text: async () => JSON.stringify(url === '목록' ? { source_kind: 'posting_list', postings } : { attachments: [] }) };
};
""",
        _slice("function requestSignal(", "let reviewAbilityAbort")
        + _slice("function renderAlioAttachments(", "function alioAttachmentFilename(")
        + _slice("async function inspectAlioUrl(", "btnInspectAlio.addEventListener("),
        """
await inspectAlioUrl('목록');
const first = [alioPostingChoice.hidden, alioSourceStatus.textContent.startsWith('ALIO 상세 조회 실패')];
alioPostingSelect.value = '둘째 공고';
await alioPostingSelect.onchange();
console.log(JSON.stringify({ first, asked, hidden: alioPostingChoice.hidden, shown: alioAttachmentList.text }));
process.exit(0);
""",
    )
    assert result["first"] == [False, True]
    assert result["asked"] == ["목록", "첫 공고", "둘째 공고"]
    assert result["hidden"] is False, "첨부를 보여 준 뒤에도 다른 공고를 고를 수 있어야 함"


@pytest.mark.parametrize("kind", ["notice", "job_description"])
def test_importing_from_alio_marks_the_questions_on_screen(kind: str) -> None:
    result = _with_page(
        ["importAlioAttachment", "setResultsStale", "marked", "uploadPayloadBoundaryState", "parseNoticeForReview",
         "parseJdForReview"],
        """
const marked = []; const setResultsStale = value => marked.push(value); const uploadPayloadBoundaryState = () => null;
const parseNoticeForReview = async () => {}; const parseJdForReview = async () => {};
globalThis.fetch = async () => ({ ok: true, blob: async () => new Blob(['x']), headers: { get: () => '' } });
globalThis.DataTransfer = class { items = { add() {} }; };
""",
        _slice("async function importAlioAttachment(", "async function inspectAlioUrl("),
        f"await importAlioAttachment({{ kind: '{kind}', name: 'a.pdf', url: 'u' }}); console.log(JSON.stringify(marked));",
    )
    assert result == [True]


def test_typed_question_counts_survive_looking_at_another_detail() -> None:
    result = _with_page(
        ["renderQuestionPlanRows", "questionPlanMemory", "typedCount", "questionPlanRows", "document", "chosen",
         "currentQuestionPlanDetails", "normSclassLabel", "defaultMainCount", "defaultFollowCount",
         "generationMaxMainQuestions", "show"],
        """
let chosen = ''; const currentQuestionPlanDetails = () => [chosen]; const normSclassLabel = label => label;
const defaultMainCount = { value: '1' }; const defaultFollowCount = { value: '3' }; const generationMaxMainQuestions = () => 20;
const document = { createElement: () => ({
  dataset: {}, children: [], appendChild(node) { this.children.push(node); },
  querySelector(name) { return this.children.find(node => `.${node.className}` === name) || null; },
}) };
const questionPlanRows = {
  rows: [], appendChild(row) { this.rows.push(row); }, set innerHTML(_) { this.rows = []; }, querySelectorAll() { return this.rows; },
};
""",
        _slice("function generationCapacityBlockReason()", "function collectQuestionPlan()"),
        """
const show = name => {
  chosen = name; renderQuestionPlanRows();
  return ['.plan-main', '.plan-follow'].map(field => questionPlanRows.rows[0].querySelector(field));
};
const [main] = show('인사');
main.value = '5'; main.dataset.touched = '1';
const other = show('총무').map(input => input.value);
defaultFollowCount.value = '4';
console.log(JSON.stringify({ other, back: show('인사').map(input => input.value) }));
""",
    )
    # 직접 적은 주질문 수는 남고, 적지 않은 꼬리질문 수는 그 사이 바뀐 기본값을 따름.
    assert result == {"other": ["1", "3"], "back": ["5", "4"]}
