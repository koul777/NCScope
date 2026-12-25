"""Count made-up names that would still reach the external AI after redaction.

python scripts/benchmark_name_redaction.py [--root OTHER_CHECKOUT]

Every name and line below is invented. ``TUNED`` forms were looked at while the
rules were written; ``FRESH`` forms were fixed before their first measurement.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

SURNAMES = "김이박최정강조윤장임한오서신권황안송류유홍전고문양손배백허남심노하곽성차주우구민나"
GIVEN = (
    "민준 서준 도윤 예준 시우 하준 주원 지호 지후 준서 서연 서윤 지우 서현 하은 하윤 민서 지유 윤서 채원 "
    "영수 영호 영희 정숙 미경 은주 현정 지영 은정 수진 지은 혜진 민지 유진 지훈 성민 상훈 동현 준호 민수 "
    "정훈 성호 재현 승현 진우 현우 태윤 은우 시은 다은 예은 수아 지아 하린 소율 가은 보은 원희 용호 도현 "
    "정민 정석 정은 정원 상민 상은 동원 동은 동하 기원 기은 명은 명수 지원 지은 산하 전원 수원 주은 시원 "
    "비안 서안 이안 가온 라온 세훈 경수 성은 고은 다온 은지 상우 용수 문수 진서"
).split()
TUNED = (
    "담당자 {} 과장",
    "작성자 {} (총무과)",
    "총무과 {} 주임이 확인",
    "인사담당자 {}, 채용 안내",
    "책임자: {}",
    "문의: 인사팀 {} (02-555-0142)",
    "채용 담당 {} 대리",
    "접수 담당자는 {}입니다.",
    "| 담당자 | {} |",
    "{} 팀장 02-555-0142",
    "작성: 기획예산과 {}",
    "검토 {} / 승인 부서장",
    "성명: {}",
    "인사위원회 간사 {}",
    "안내 전화 02-555-0142, {} 주무관",
    "채용총괄 {}",
    "본 공고의 담당은 {} 주무관이다.",
    "기안 {} (인사과) / 전결 부서장",
    "회계 담당 {}, 시설 담당 별도",
    "{} (인사팀, 02-555-0142)",
    "면접 안내는 {} 선생님이 맡습니다.",
    "담당 부서: 인사팀 / 담당: {}",
    "{}(인사팀장)",
    "작성일 2026. 12. 1. 작성자 {}",
    "평가위원 {}, 외부위원 2명",
)
FRESH = (
    "{} 사무관이 면접을 진행함",
    "교육 강사: {} 박사",
    "본 전형의 총괄은 {}이며 실무는 인사팀이 맡음",
    "인사팀 {}, 이메일 문의 가능",
    "면접위원장 {}",
    "{} 과장(인사팀)에게 제출",
    "제출처: 본관 3층 {} 앞",
    "전임자 {}의 업무를 이어받음",
    "대표이사 {}",
    "{}, 인사팀 근무",
)
WORK = (
    "산업안전 담당자 양성 과정 운영",
    "사업별 담당자 지정 및 관리",
    "인사담당자 교육 자료 작성",
    "책임자 승인 절차 정비",
    "채용 담당 부서와 일정 협의",
    "검토 의견 정리 및 승인 요청",
    "작성: 이력서 및 자기소개서",
    "검토: 지원서",
    "담당자는 신청자에게 결과를 안내함",
    "확인 서류 / 승인 절차",
    "작성: 인사기획팀 채용안",
    "검토 신청건 / 승인 처리",
    "간사 회의 운영 지원",
    "승인: 예산안",
    "책임자는 안전점검을 실시",
    "작성: 총무과 공고문",
    "담당자는 이의신청을 접수함",
    "검토 예산안 / 확인 정산표",
    "평가 담당자는 사전에 자료를 준비함",
    "정책국 국장 보고 자료 작성",
    "연구원 과장급 이상 대상 교육",
    "안전과 과장 결재 문서 관리",
    "이용자 대리 신청 처리",
    "신입 직원 팀장 면담 운영",
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    sys.path.insert(0, str(parser.parse_args().root.resolve()))
    from app.services.external_ai_privacy import sanitize_external_ai_source_text as clean

    names = list(dict.fromkeys(surname + given for surname in SURNAMES for given in GIVEN))
    for title, forms in (("고칠 때 본 형식", TUNED), ("처음 재는 형식", FRESH)):
        total = 0
        for form in forms:
            leaked = sum(name in clean(form.format(name)) for name in names)
            total += leaked
            print(f"  {form:32s} {leaked:>5,} / {len(names):,}")
        print(f"{title} {len(forms)}개: 가려지지 않은 이름 {total:,} / {len(names) * len(forms):,}")
    kept = sum(clean(line).strip() == line for line in WORK)
    print(f"이름이 없는 업무 글: 그대로 남은 줄 {kept} / {len(WORK)}")


if __name__ == "__main__":
    main()
