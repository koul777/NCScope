"""올린 문서의 숫자와 조건이 확인 화면의 제 칸에 그대로 들어가는지 봄."""

from __future__ import annotations

import time

import pytest

from app import main
from app.services import jd_strategy, kordoc_parser
from app.services.kordoc_parser import _clean_text, structure_job_description, structure_job_notice


def _jd(markdown: str) -> dict:
    return structure_job_description({"markdown": markdown}, filename="직무기술서.txt")["fields"]


def _notice(markdown: str) -> dict[str, list[str]]:
    fields = structure_job_notice({"markdown": markdown}, filename="공고문.txt")["fields"]
    return {name: text.split("\n") if text else [] for name, text in fields.items()}


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("관련 경력 3~5년", "관련 경력 3~5년"),
        ("만 18\\~34세", "만 18~34세"),
        ("토익 800～900점", "토익 800~900점"),
        ("2026. 12. 1. ~ 12. 15.", "2026. 12. 1. ~ 12. 15."),
        ("~~삭제한 글~~ 남은 글", "삭제한 글 남은 글"),
        ("\\* 해당자에 한함", "해당자에 한함"),
        ("\\<NCS 분류체계> 참조", "<NCS 분류체계> 참조"),
        ("**굵은 글**", "굵은 글"),
    ],
)
def test_ranges_and_literal_marks_survive_cleaning(source: str, expected: str) -> None:
    assert _clean_text(source) == expected


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("1.5배 가산", "1.5배 가산"),
        ("○ 3.0 이상 학점", "3.0 이상 학점"),
        ("2026. 12. 1.부터 근무 가능한 자", "2026. 12. 1.부터 근무 가능한 자"),
        ("12. 1.부터 근무 가능한 자", "12. 1.부터 근무 가능한 자"),
        ("1. 경력 3년 이상", "경력 3년 이상"),
        ("2) 2026년 졸업 예정자", "2026년 졸업 예정자"),
        ("3. 2026년 졸업 예정자", "2026년 졸업 예정자"),
        ("가. 전기기사", "전기기사"),
    ],
)
def test_only_item_numbers_are_removed(line: str, expected: str) -> None:
    assert _jd(f"자격요건\n{line}")["qualifications"] == [expected]


def test_labels_side_by_side_in_one_row_keep_their_own_values() -> None:
    fields = _jd("| 담당업무 | 인사 운영 | 자격요건 | 경력 3~5년 | 우대사항 | 공인노무사 |")
    assert fields["duties"] == ["인사 운영"]
    assert fields["qualifications"] == ["경력 3~5년"]
    assert fields["preferences"] == ["공인노무사"]


@pytest.mark.parametrize("value", ["해당없음", "해당 없음", "없음", "-", "미개발"])
def test_empty_ability_unit_cell_is_not_an_ability_unit(value: str) -> None:
    assert _jd(f"| 구분 | 내용 |\n| --- | --- |\n| 능력단위 | {value} |")["ability_units"] == []


NUMBERED = """1. 채용분야 및 인원
○ 행정 2명
2. 담당업무
○ 급여
○ 제출서류 및 자격 검증
3. 응시자격 및 결격사유
○ 관련 경력 3~5년
4. 우대사항 및 가점
○ 취업지원대상자: 만점의 5~10%
5. 전형절차 및 일정
○ 면접전형: 2027. 1. 8.(예정)
6. 근무조건
○ 보수: 연봉 3,500만원"""
SQUARE = """□ 직무내용
 ○ 급여
 ○ 제출서류 및 자격 검증
□ 자격요건
 ○ 관련 경력 3~5년
□ 우대사항
 ○ 취업지원대상자: 만점의 5~10%
□ 제출서류
 ○ 입사지원서"""
PLAIN = """담당업무
1. 급여
2. 제출서류 및 자격 검증
응시자격
- 관련 경력 3~5년
우대사항
- 취업지원대상자: 만점의 5~10%
전형절차
- 서류전형 및 면접
접수기간
2026. 12. 1. ~ 12. 15. 18:00"""
INLINE = """[담당업무]
- 급여
- 제출서류 및 자격 검증
나. 응시자격: 관련 경력 3~5년
다. 우대사항: 취업지원대상자: 만점의 5~10%
라. 근무지: 경기도 성남시"""
TABLE = """2. 채용분야 및 자격요건
| 채용분야 | 담당업무 | 응시자격 | 우대사항 | 인원 |
| --- | --- | --- | --- | --- |
| 인사 | 급여 | 관련 경력 3~5년 | 취업지원대상자: 만점의 5~10% | 1 |
| 총무 | 제출서류 및 자격 검증 | | | 2 |
3. 기타사항
※ 세부내용은 직무기술서 참조"""


@pytest.mark.parametrize("markdown", [NUMBERED, SQUARE, PLAIN, INLINE])
def test_each_notice_section_goes_only_to_its_own_box(markdown: str) -> None:
    fields = _notice(markdown)
    assert fields["duty_text"] == ["급여", "제출서류 및 자격 검증"]
    assert fields["qualification_text"] == ["관련 경력 3~5년"]
    assert fields["preference_text"] == ["취업지원대상자: 만점의 5~10%"]


def test_table_with_several_positions_says_whose_line_it_is() -> None:
    fields = _notice(TABLE)
    assert fields["duty_text"] == ["인사: 급여", "총무: 제출서류 및 자격 검증"]
    assert fields["qualification_text"] == ["인사: 관련 경력 3~5년"]
    assert fields["preference_text"] == ["인사: 취업지원대상자: 만점의 5~10%"]


def test_condition_shared_by_two_positions_is_kept_for_both() -> None:
    fields = _notice(
        """| 채용분야 | 담당업무 | 자격요건 |
| --- | --- | --- |
| 행정 | - 급여<br>- 예산 | - 전산회계 자격<br>- 경력 3년 |
| 전산 | - 서버<br>- 예산 | - 정보처리기사<br>- 경력 3년 |"""
    )
    assert fields["duty_text"] == ["행정: 급여", "행정: 예산", "전산: 서버", "전산: 예산"]
    assert fields["qualification_text"] == [
        "행정: 전산회계 자격", "행정: 경력 3년", "전산: 정보처리기사", "전산: 경력 3년",
    ]


@pytest.mark.parametrize(
    ("heading", "first"),
    [
        ("# 응시자격(경력 3년 이상)", ["(경력 3년 이상)"]),
        ("3. 응시자격(2026. 12. 1. 기준): 모두 갖춘 사람", ["(2026. 12. 1. 기준) 모두 갖춘 사람"]),
        ("3. 응시자격(공통)", []),
    ],
)
def test_condition_written_in_the_heading_is_kept(heading: str, first: list[str]) -> None:
    assert _notice(f"{heading}\n- 정보처리기사 보유")["qualification_text"] == [*first, "정보처리기사 보유"]


def test_interview_stages_split_between_a_table_and_text_are_both_read() -> None:
    notice = """| 전형 | 배점 | 평가항목 |
| --- | --- | --- |
| 1차 면접 | 40점 | 전문성 40점 |

# 면접전형
2차 면접
인성 60점"""
    assert _notice(notice)["evaluation_text"] == ["1차 면접 40점", "전문성 40점", "면접전형", "2차 면접", "인성 60점"]


def test_sections_repeated_for_each_position_say_whose_line_it_is() -> None:
    notice = """1. 채용분야: 인사
가. 담당업무
- 채용 및 교육 운영
- 급여 지급
나. 자격요건
- 인사 경력 3년 이상
2. 채용분야: 전산
가. 담당업무
ᄋ 서버 운영 및 보안
나. 자격요건
- 정보처리기사"""
    fields = _notice(notice)
    assert fields["duty_text"] == ["인사: 채용 및 교육 운영", "인사: 급여 지급", "전산: 서버 운영 및 보안"]
    assert fields["qualification_text"] == ["인사: 인사 경력 3년 이상", "전산: 정보처리기사"]
    only = _notice(notice[: notice.index("2. 채용분야")])
    assert only["duty_text"] == ["채용 및 교육 운영", "급여 지급"], "분야가 하나면 이름을 붙이지 않음"


def test_both_interview_stages_and_no_dates_are_in_the_evaluation_box() -> None:
    staged = """| 전형 | 배점 | 평가요소 |
| --- | --- | --- |
| 서류전형 | 100 | 직무적합성 |
| 1차 면접 | 100 | 직무지식(50), 문제해결(50) |
| 2차 면접 | 100 | 인성(60), 조직이해(40) |"""
    assert _notice(staged)["evaluation_text"] == [
        "1차 면접 100", "직무지식(50), 문제해결(50)", "2차 면접 100", "인성(60), 조직이해(40)",
    ]
    listed = """다. 면접전형
- 발표면접(40점): 문제해결, 논리성
- 일시: 2027. 1. 8.
라. 최종합격자 발표
- 2027. 1. 15."""
    assert _notice(listed)["evaluation_text"] == ["다. 면접전형", "발표면접(40점): 문제해결, 논리성"]


@pytest.mark.parametrize(
    ("lines", "required", "preferred"),
    [
        (["간호사 면허 소지자(필수)", "병동 경력 3년 이상(우대)"], ["간호사 면허 소지자(필수)"], ["병동 경력 3년 이상(우대)"]),
        (["(필수) 간호사 면허", "[우대] 병동 경력"], ["(필수) 간호사 면허"], ["병동 경력"]),
        (["간호사 면허 소지자", "병동 경력자 우대"], ["간호사 면허 소지자"], ["병동 경력자 우대"]),
        (["간호사 면허 소지자"], ["간호사 면허 소지자"], []),
    ],
)
def test_shared_heading_does_not_put_every_condition_in_both_boxes(
    lines: list[str], required: list[str], preferred: list[str]
) -> None:
    body = "\n".join(f"- {line}" for line in lines)
    fields = _notice(f"1. 응시자격 및 우대사항\n{body}\n2. 전형절차\n서류 후 면접")
    assert fields["qualification_text"] == required
    assert fields["preference_text"] == preferred


@pytest.mark.parametrize(
    ("name", "box"),
    [("자격요건(우대사항)", "preference_text"), ("자격요건(우대사항 포함)", "qualification_text"), ("자격요건", "qualification_text")],
)
def test_column_named_as_preference_in_brackets(name: str, box: str) -> None:
    fields = _notice(f"| 구분 | {name} |\n| --- | --- |\n| 행정직 | 전산회계 자격증 소지자 |")
    assert fields.pop(box) == ["행정직: 전산회계 자격증 소지자"]
    assert not any(fields.values())


def test_interview_text_stops_at_the_next_heading() -> None:
    assert _notice(NUMBERED)["evaluation_text"] == ["○ 면접전형: 2027. 1. 8.(예정)"]


def test_long_notice_is_cut_between_lines_not_inside_a_condition() -> None:
    lines = [f"경력 {number}년 이상이며 관련 자격을 가진 사람" for number in range(1, 200)]
    kept = _notice("응시자격\n" + "\n".join(f"- {line}" for line in lines))["qualification_text"]
    assert kept == lines[: len(kept)] and len(kept) > 50


MERGED_TABLE = """| 1 |  | 모집 분야 및 지원자격 |
| --- | --- | --- |

<table>
<tr><th colspan="2">모집부문</th><th rowspan="2">모집<br>인원</th><th rowspan="2">업무내용</th><th rowspan="2">응시자격</th><th rowspan="2">비고</th></tr>
<tr><td>직종</td><td>직무</td></tr>
<tr><td rowspan="2">계약직</td><td>전산</td><td>1명</td><td>○ 정보시스템<br>운영 및 점검<br>○ 보안 관리</td><td>(필수) 정보처리기사<br>소지자<br>(우대) &lt;보안 교육&gt; 이수자</td><td>경력</td></tr>
<tr><td>사무</td><td>2명</td><td>○ 급여 지급</td><td>자격 무관</td><td>신입</td></tr>
<tr><td colspan="6">* 분야별 조건을 반드시 확인하시기 바랍니다.</td></tr>
</table>

| 2 |  | 임금 및 복리후생 |
| --- | --- | --- |

• 사무: 세전 약 280만원/월"""


def test_notice_table_with_merged_cells_is_read_by_column() -> None:
    fields = _notice(MERGED_TABLE)
    assert fields["duty_text"] == ["전산: 정보시스템 운영 및 점검", "전산: 보안 관리", "사무: 급여 지급"]
    assert fields["qualification_text"] == [
        "전산: (필수) 정보처리기사 소지자",
        "사무: 자격 무관",
    ]
    assert fields["preference_text"] == ["전산: (우대) <보안 교육> 이수자"]


def test_required_and_preferred_rows_under_one_heading_are_told_apart() -> None:
    fields = _notice(
        """□ 응시자격 및 우대사항
<table>
<tr><th>채용분야</th><th colspan="2">응시자격</th></tr>
<tr><td rowspan="2">전산</td><td>필수</td><td>· 정보처리기사 자격증 보유자</td></tr>
<tr><td>우대</td><td>· 관련 근무경력 1년 이상 보유자</td></tr>
</table>
□ 근무조건
<table>
<tr><th>채용분야</th><th colspan="2">근무조건</th></tr>
<tr><td>전산</td><td>처우</td><td>월 330만원 상당</td></tr>
</table>"""
    )
    assert fields["qualification_text"] == ["정보처리기사 자격증 보유자"]
    assert fields["preference_text"] == ["관련 근무경력 1년 이상 보유자"]


def test_table_under_a_heading_keeps_each_row_together() -> None:
    fields = _notice(
        """3. 자격요건
| 구 분 | 요 건 |
| --- | --- |
| 학 력 | 통번역대학원 학위 소지자 |
| 기 타 | - 해외 출장이 가능한 자<br>- 즉시 근무 가능한 자 |
4. 우대조건
| 분야 | 우대항목 | 주요내용 | 우대사항 |
| --- | --- | --- | --- |
| 법정 | 장애인 | 장애인 등록증 소지자 | 만점의 5% |"""
    )
    assert fields["qualification_text"] == [
        "학 력: 통번역대학원 학위 소지자",
        "기 타: 해외 출장이 가능한 자",
        "즉시 근무 가능한 자",
    ]
    assert fields["preference_text"] == ["법정 / 장애인 / 장애인 등록증 소지자: 만점의 5%"]


def test_job_description_rows_are_read_by_their_own_labels() -> None:
    fields = _notice(
        """| 채용분야 | 행정지원 |
| --- | --- |
| 직무수행<br>내용 | ○ 문서 작성 및 관리<br>○ 자료 관리 |
| 필요지식 | ○ 문서관리규정 |
| 필요자격 | ○ 없음 |
| 직업기초능력 | ○ 의사소통능력 |"""
    )
    assert fields["duty_text"] == ["문서 작성 및 관리", "자료 관리"]
    assert fields["qualification_text"] == ["없음"]


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        # Kordoc이 본문 줄에도 "###"을 붙인 공고
        ("지원 자격\n\n### □ 학력 제한 없음\n\n### □ 즉시 근무 가능한 자\n\n전형 절차\n\n### □ 접수", 2),
        # 항목 안의 번호 목록이 다음 제목 번호와 이어지는 공고
        ("3. 응시자격\n1. 학력 제한 없음\n2. 즉시 근무 가능한 자\n3. 전형절차\n- 서류", 2),
        # 이름을 모르는 제목이 같은 모양으로 이어지는 공고
        ("□ 응시자격\n○ 학력 제한 없음\n○ 즉시 근무 가능한 자\n□ 기관 소개\n○ 설립 1990년", 2),
        # 낮은 단계의 항목 뒤에 윗단계 제목이 나오는 공고
        ("○ 응시자격\n- 학력 제한 없음\n- 즉시 근무 가능한 자\n□ 검사방법: 온라인\n- 안내 예정", 2),
        ("- 응시자격: 학력 제한 없음\n- 설립: 1990년", 1),
    ],
)
def test_section_ends_where_the_next_heading_of_the_same_or_higher_level_starts(
    body: str, expected: int
) -> None:
    assert _notice(body)["qualification_text"] == ["학력 제한 없음", "즉시 근무 가능한 자"][:expected]


@pytest.mark.parametrize("marks", ["<>", "＜＞", "[]", "【】"])
def test_headings_in_brackets_open_their_section(marks: str) -> None:
    left, right = marks
    markdown = f"{left}담당업무{right}\n- 인사 운영\n{left}자격요건{right}\n- 경력 3년\n{left}우대사항{right}\n- 노무사"
    fields = _jd(markdown)
    assert fields["duties"] == ["인사 운영"]
    assert fields["qualifications"] == ["경력 3년"]
    assert fields["preferences"] == ["노무사"]
    assert _notice(markdown)["duty_text"] == ["인사 운영"]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("(우대) <보안 교육> 이수자", "(우대) <보안 교육> 이수자"),
        ("＜참고＞ 붙임 1", "<참고> 붙임 1"),
        ("<u>밑줄</u> 글", "밑줄 글"),
        ("<img src=x alt='그림'>끝", "끝"),
        ("<script 가>값</script>", "값"),
        ("<svg 가 onload=값>끝", "끝"),
    ],
)
def test_korean_words_in_angle_brackets_are_text_not_markup(source: str, expected: str) -> None:
    assert _clean_text(source) == expected
    assert _clean_text(_clean_text(source)) == expected


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("[붙임 1] 누리집 [www.ncs.go.kr](http://www.ncs.go.kr)", "[붙임 1] 누리집 www.ncs.go.kr"),
        ("[필수] 정보처리기사, [우대] [CPPG](https://example.org)", "[필수] 정보처리기사, [우대] CPPG"),
        ("[[붙임 1] 공고문](https://example.org)", "[붙임 1] 공고문"),
    ],
)
def test_links_leave_other_brackets_alone(source: str, expected: str) -> None:
    assert _clean_text(source) == expected


def test_a_long_run_of_marks_does_not_stall_reading() -> None:
    started = time.perf_counter()
    for mark in "[<*~":
        _clean_text(mark * 20_000)
    assert time.perf_counter() - started < 5


def test_evaluation_box_holds_interview_criteria_not_the_schedule() -> None:
    notice = """4. 전형절차
| 구분 | 일시 | 내용 |
| --- | --- | --- |
| 면접전형 | 2027. 1. 8. 10:00 | - 본관 3층 회의실 |
| 면접전형 합격자 발표 | 2027. 1. 10. | - 문자 개별통보 |
5. 전형방법
<table>
<tr><th>구분</th><th>배점</th><th>내용</th></tr>
<tr><td>서류전형</td><td>100</td><td>○ 입사지원서 적격 여부</td></tr>
<tr><td>면 접</td><td>100</td><td>○ 직무수행능력(60점)<br>- 평가요소: 직무이해도,<br>문제해결<br>○ 조직적합성(40점)<br>○ 일시와 장소는 문자로 안내</td></tr>
</table>
※ 면접위원 평균 점수가 60점 미만이면 불합격
| 6 |  | 제출서류 |
| --- | --- | --- |
가. 통장 사본 1부"""
    assert _notice(notice)["evaluation_text"] == [
        "면 접 100",
        "○ 직무수행능력(60점)",
        "- 평가요소: 직무이해도, 문제해결",
        "○ 조직적합성(40점)",
        "※ 면접위원 평균 점수가 60점 미만이면 불합격",
    ]


def test_evaluation_text_stops_at_a_heading_drawn_as_a_table() -> None:
    notice = """| 3 |  | 전형방법 |
| --- | --- | --- |
1) 서류전형: 고득점자 순
2) 면접전형: 평정항목별(전문성, 표현성, 예절) 고득점자 순
| 4 |  | 지원서 제출기간 및 방법 |
| --- | --- | --- |
가. 제출방법: 누리집 접수"""
    assert _notice(notice)["evaluation_text"] == ["2) 면접전형: 평정항목별(전문성, 표현성, 예절) 고득점자 순"]


def test_header_repeated_on_every_page_does_not_stall_the_reading() -> None:
    rows = [
        row for number in range(1200) for row in (["채용분야", "담당업무"], [f"행정{number}", f"업무{number}"])
    ]
    started = time.perf_counter()
    texts = kordoc_parser._notice_table_texts(rows, None)
    assert time.perf_counter() - started < 1.5
    assert len(texts["duty_text"]) == 1200 and texts["duty_text"][0] == "행정0: 업무0"


@pytest.mark.parametrize(
    ("cell", "expected"),
    [
        ("인사기획, ○ 인력채용", ["인사기획", "인력채용"]),
        ("인사기획 · 인력채용", ["인사기획", "인력채용"]),
        ("인사기획/인력채용, 임금관리", ["인사기획", "인력채용", "임금관리"]),
        # 가운뎃점이 이름의 일부인 능력단위는 그대로 둠
        ("회의 운영·지원, 문서관리", ["회의 운영·지원", "문서관리"]),
        ("제품생산·출하관리", ["제품생산·출하관리"]),
        ("기획·운영 지원", ["기획·운영 지원"]),
    ],
)
def test_ability_units_written_side_by_side_are_read_one_by_one(cell: str, expected: list[str]) -> None:
    assert _jd(f"| 능력단위 | {cell} |\n| --- | --- |")["ability_units"] == expected


def test_long_list_of_ability_units_in_one_cell_is_not_glued_together() -> None:
    names = [
        "인사기획", "직무관리", "인력채용", "인력이동관리", "인사평가", "핵심인재관리", "교육훈련운영", "임금관리",
        "급여지급", "복리후생관리", "조직문화관리", "인사 아웃소싱", "퇴직업무지원", "전직지원", "노사관계 계획",
        "단체교섭준비", "단체교섭", "단체협약이행", "노동쟁의 대응", "노사협의회 운영", "위원회 운영", "노사갈등 해결",
        "노사관계 평가", "문서작성", "문서관리", "데이터 관리", "회의 운영·지원", "전표관리", "자금관리", "결산관리",
        "기관 자체 업무",
    ]
    cell = ", ".join(names)
    cell += ", " + ", ".join(f"{name} 지원" for name in names[:9])
    assert len(cell) > 240
    assert _jd(f"| 능력단위 | {cell} |\n| --- | --- |")["ability_units"][: len(names)] == names


@pytest.mark.parametrize("marks", ["()", "[]", "【】"])
def test_knowledge_lines_after_the_units_are_not_ability_units(marks: str) -> None:
    left, right = marks
    fields = _jd(
        f"능력단위: 인력채용\n{left}지식{right} 노동법, 채용 절차\n{left}기술{right} 문서 작성 {left}태도{right} 책임감\n"
        "자격요건\n(기술) 전기기사 자격 보유자"
    )
    assert fields["ability_units"] == ["인력채용"]
    assert (fields["knowledge"], fields["skills"], fields["attitudes"]) == (["노동법, 채용 절차"], ["문서 작성"], ["책임감"])
    assert fields["qualifications"] == ["(기술) 전기기사 자격 보유자"], "자격요건의 (기술)은 직렬 이름임"


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("전기설비(22.9kV) 점검, 연 2.5회 정기점검 보고서 작성", ["전기설비(22.9kV) 점검, 연 2.5회 정기점검 보고서 작성"]),
        ("산업안전보건법(2022) 개정에 따른 안전점검 계획 수립", ["산업안전보건법(2022) 개정에 따른 안전점검 계획 수립"]),
        ("2026. 3. 1. 시행 규정에 따른 안전점검 기록 관리", ["2026. 3. 1. 시행 규정에 따른 안전점검 기록 관리"]),
        (
            "1. 전기설비 안전점검 업무 수행 2. 1.5톤 지게차 안전운전 및 점검 3)분기별 안전점검 보고서 작성",
            ["전기설비 안전점검 업무 수행", "1.5톤 지게차 안전운전 및 점검", "분기별 안전점검 보고서 작성"],
        ),
    ],
)
def test_numbers_in_a_duty_are_not_taken_for_item_numbers(source: str, expected: list[str]) -> None:
    assert jd_strategy.split_source_items(source) == expected
    assert main._presentation_source_segments(source, ["점검"]) == expected
    assert sorted(main._presentation_work_segments(source, ["점검"])) == sorted(expected)
    # 발췌는 앞의 두 대목까지만 씀
    assert expected[0] in jd_strategy._job_context_excerpt(source, anchors=["점검"], limit=400)


def test_question_quotes_the_duty_with_its_numbers_whole() -> None:
    question = main._question_for_method(
        method="상황면접", subject="전기설비 점검", focus="점검 결과 기록", detail="전기설비운영", comp_def="",
        job_context_text="[담당업무]전기설비(22.9kV) 점검 및 유지보수, 산업안전보건법(2022) 준수 여부 확인",
    )
    assert "전기설비(22.9kV) 점검 및 유지보수, 산업안전보건법(2022) 준수 여부 확인" in question
