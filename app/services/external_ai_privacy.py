from __future__ import annotations

import re


_EMAIL_RE = re.compile(
    r"(?<![A-Z0-9._%+-])[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}(?![A-Z0-9.-])",
    re.IGNORECASE,
)
# 031)709-1234, (02) 709-1234처럼 괄호와 띄어쓰기를 섞은 번호도 같은 번호로 봄.
_PHONE_GAP = r"[ \t]*(?:[-.)][ \t]*)?"
# 국번은 0으로 시작하지 않고 번호 뒤에 밑줄이 오지 않음. 이 조건이 없으면
# 0202030101_23v3 같은 NCS 능력단위 코드와 제2026-0123-4567호가 전화번호로 지워짐.
_KOREAN_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+?82" + _PHONE_GAP + r")?(?:\((?=\d{1,4}[ \t]*\)))?"
    r"(?:0?10" + _PHONE_GAP + r"\d{4}|(?:0?1[16789]|0?2|0?[3-6][1-5])" + _PHONE_GAP + r"[1-9]\d{2,3}"
    # 인터넷전화(070)와 안심번호(050X). 080은 NCS 대분류 08 코드와 겹쳐 구분 기호가 있을 때만.
    r"|070" + _PHONE_GAP + r"[1-9]\d{3}|050\d" + _PHONE_GAP + r"[1-9]\d{2,3}|080[-. )]+[1-9]\d{2,3}[-. ])"
    + _PHONE_GAP + r"\d{4}(?![\d_])"
)
_RESIDENT_ID_RE = re.compile(r"(?<!\d)\d{6}(?:\s+|\s*-\s*)[1-8]\d{6}(?!\d)")
# 공고문은 "※ 문의처 :", "- 담당자 :", "9. 문의 :"처럼 기호나 번호를 앞에 붙임.
_LINE_START = r"^\s*(?:[^\w\s]{1,2}\s*|\(?(?:\d{1,2}|[가-하])[.)]\s*)?"
_CONTACT_LABEL_RE = re.compile(
    _LINE_START
    + r"(?:(?:채용|인사)\s*담당|(?:(?:채용|인사)\s*)?(?:문의(?:처|전화|메일|이메일)?|연락처|담당자|담당자명|담당\s*부서))"
    r"\s*[:：]\s*.+$"
    # 표에서 온 "문의처 | 인사팀 홍길동", "연락처 / 홍길동" 줄.
    r"|" + _LINE_START + r"(?:(?:채용|인사)\s*)?(?:문의(?:처|전화|메일|이메일)|연락처)\s*[|/]\s*.{1,40}$",
    re.IGNORECASE,
)
_SIGNATURE_LABEL_RE = re.compile(
    _LINE_START
    # "검토자 / 승인자: …"처럼 이름표를 나란히 적은 줄도 같음.
    + r"(?:(?:작성자|검토자|확인자|승인자|결재자)\s*[/,·]\s*){0,3}"
    r"(?:성[ \t]*명|이[ \t]*름|서명|서명란|직인|날인|작성자|검토자|확인자|승인자|결재자)\s*[:：|]\s*.*$",
    re.IGNORECASE,
)
_SIGNATURE_ONLY_RE = re.compile(
    r"^\s*(?:\(?\s*(?:서명|직인|날인)\s*\)?|(?:인|印))\s*$",
    re.IGNORECASE,
)
_LABEL_NOTE = r"(?:\s*\([^()\n]{1,12}\))?"
_SURNAME = (
    "[김이박최정강조윤장임한오서신권황안송류유홍전고문양손배백허남심노하곽성차주우구민진지엄채"
    "원천방공현함변염여추도소석선설마길연위표명기반왕금옥육인맹제모탁국어은편용예경봉사부가복태목나라피좌빈팽승갈]"
)
_JOB_TITLE = r"(?:주임|대리|과장|차장|팀장|부장|실장|선임|책임|주무관|사무관|연구원)"
# 성씨로 시작해 이름처럼 보이지만 남겨야 하는 업무 낱말과, 사람을 뭉뚱그린 말.
_COMMON_WORD = (
    r"(?!임직원|공무원|변호사|민원실|정비창|고객[님들사]|민원인|신청[인자]|지원[자금]|이용[자객]|구직자|방문[자객]|조합[원장]|전문[가직성]|나머지|피해자|피고인|승강기|소비자|입주자|유가족|장애인"
    r"|사용자|사업[자주]|공급자|수급자|구매자|노동자|유권자|임차인|임대인|원장님|이사[장회]|위원[장회]|경영진|강사진|임원진|연구진"
    # 이름 끝 글자로 쓰지 않는 말로 끝나는 낱말.
    r"|[가-힣]{2}[들직부망점력물회고장차역청법료품]"
    r"|이하[로는의]"
    # "지정된", "안내문", "선정표"처럼 두 글자 업무 낱말에 토씨나 끝말이 붙은 것. "유지은", "이동원"처럼 이름으로도 쓰는 짝은 이름으로 봄.
    r"|(?:전원|전체|전결|전용|전산|전기|주관|주재|주도|주요|지시|지원|선임|선발|선정|임명|임용|위임|위촉|부재|부서|변경|양성|안내|안전|명단|인원|인력"
    r"|연락|유의|문의|문서|조사|조치|조율|기준|기록|용역|허가|공사|공고|현장|현황|예산|정산|정비|설비|설계|신규|심사|심의|민원|복무|홍보|구매|장비|지역|기관|구역|조직|서류|차량|계약|견적|문화|정부|승인|승진|나열|갈등|피해|조달|기술|성실|신속|신뢰)"
    r"[은는이가을를의에도만로서표문안비함된할한중시후급자별용원등도철재하되받해성란]|도서관|박물관|미술관|체육관|우체국|방송국|소방서|경찰서|여객선|연구소|사무소|보건소|대학원|유치원|어린이|송수관|배수관|지하철|장학금|보조금|지원금|공문서|제안서|보고서|기안문|주차권|안전모|인건비|유지비|유지보|구성[원품]|신고[서자]|이력서|(?:신청|지원|채용|설명|추천|명세|소개|서약|지침|심사|공고|예산|정산)[서건안표분함철란]|이동[식용]|변동[분률]|연수[생원]|서명란|선임이|(?:지정|조정|신고|구성|유지|이동|변동|서명)[된될할한함하되표안문])"
)
_LABELED_PERSON_RE = re.compile(
    r"(?P<label>(?:채용\s*)?담당자(?:명)?|성[ \t]*명|이름)" + _LABEL_NOTE + r"\s*[:：|]\s*"
    # 표 머리글에서 이름표 옆 칸 제목은 이름이 아님.
    r"(?!(?:담당\s*)?(?:업무|내선|비고|직급|직위|직책|연락처|전화|소속|부서|구분|기간|전공|주소|서명|이메일|생년월일)[ \t]*(?:[|/]|$))[가-힣]{2,4}"
)
_LABEL_THEN_PERSON = (
    r"(?P<label>(?:(?:채용|인사|실무)\s*담당자?|담당자)(?:명)?|성명|이름)" + _LABEL_NOTE + r"(?:\s*/\s*|\s+)"
    r"(?!연락처|전화|소속|주소|이메일|부서|직위|직급)" + _COMMON_WORD + _SURNAME
)
_AFTER_PERSON = r"[:(/,|]|전화|연락|문의|이메일|메일|" + _JOB_TITLE
# "담당자 지정", "담당자 양성" 같은 업무 문장이 있어 두 글자 이름은 직위가 이어질 때만 가림.
_UNDELIMITED_LABELED_PERSON_RE = re.compile(
    _LABEL_THEN_PERSON
    + rf"(?:[가-힣]{{2,3}}(?=\s*(?:$|{_AFTER_PERSON}))|[가-힣](?=\s*{_JOB_TITLE}))"
)
# 아래 두 규칙은 전화번호나 전자우편이 있는 줄에만 씀. 연락처 줄이라 업무 내용이 지워질 걱정이 적어 넓게 가림.
_CONTACT_REMOVED = r"\[(?:전화번호|이메일) 제거\]"
_NOT_A_PERSON = r"(?!연락처|전화|소속|주소|이메일|부서|직위|직급|기관|기업|직원|인력|공무원|변호사)"
_COMPOUND_SURNAME = r"(?:남궁|황보|제갈|선우|독고|사공|서문|동방)"
# 세 글자 이름(성이 두 글자면 네 글자까지). "인사팀", "민원실" 같은 부서 이름은 빼고 "홍 길 동"은 넣음.
_FULL_NAME = (
    rf"(?:{_COMPOUND_SURNAME}[가-힣]{{1,2}}|{_SURNAME}(?![가-힣][팀과실부처])[가-힣]{{2}}"
    rf"|{_SURNAME}[ \t][가-힣][ \t][가-힣])(?![가-힣])"
)
_TITLE_BESIDE_CONTACT = (
    rf"(?:{_JOB_TITLE}|본부장|센터장|처장|국장|원장|소장|계장|사원|매니저|연구사|교수|위원|이사|감사관|조사관|노무사|변호사|회계사|세무사|담당자?|님|씨|앞)"
)
# "담당 홍길동", "담당자(허준, …)"처럼 이름표 뒤에 오는 이름. 두 글자 이름도 가림.
_LABELED_PERSON_BESIDE_CONTACT_RE = re.compile(
    r"(?<!\[)(?P<label>(?:(?:채용|인사|실무|접수)\s*)?담당자?(?:명)?|성명|이름)" + _LABEL_NOTE + r"[ \t]*[:：(/|]?[ \t]*"
    + _NOT_A_PERSON
    + rf"(?:{_FULL_NAME}|{_SURNAME}[가-힣](?![가-힣]))"
)
# "홍길동 과장", "홍길동(031-…)", "031-…, 홍길동", 표의 이름 칸 "행정 | 홍길동 | 031-…".
_PERSON_BESIDE_CONTACT_RE = re.compile(
    rf"(?<![가-힣]){_NOT_A_PERSON}(?:"
    rf"(?:{_COMPOUND_SURNAME}[가-힣]{{1,2}}|{_SURNAME}(?![가-힣][팀과실부처])[가-힣]{{2}})[ \t]*{_TITLE_BESIDE_CONTACT}(?![가-힣])"
    rf"|{_FULL_NAME}(?=[ \t]*[(,/:|]?[ \t]*(?:☎|℡|(?:TEL|T|H\.?P|M)(?![A-Z])\.?|전화|휴대폰|연락처)?[ \t]*[:.)]?[ \t]*{_CONTACT_REMOVED})"
    rf")|(?<=제거\])[ \t]*[,/(]?[ \t]*{_NOT_A_PERSON}{_FULL_NAME}|(?:^|(?<=[|/]))[ \t]*{_NOT_A_PERSON}{_FULL_NAME}[ \t]*(?=[|/]|$)"
    # 부서 이름 바로 뒤에 오는 이름: "감사실 홍길동 / …", "본인 홍길동)"
    rf"|(?<=[팀과실부처국단인])[ \t]+{_NOT_A_PERSON}{_FULL_NAME}(?=[ \t]*(?:[/,()|]|$))",
    re.IGNORECASE,
)
# 아래 규칙은 번호가 없는 줄에도 씀. 역할이나 부서 바로 뒤의 세 글자 이름만 봄.
_ROLE = (
    r"(?:작성자|검토자|확인자|승인자|결재자|책임자|실무자|전임자|후임자|감독자|감독관|[수발]신인?|받는 사람|(?:채용|인사|접수|실무|업무)담당자?|담당자|담당주무관|간사|면접관|면접위원|심사위원"
    r"|[가-힣]{0,8}(?:팀장|부장|실장|과장|센터장|처장|국장|소장|단장|위원장))"
)
_AFTER_NAME_WITH_TITLE = r"(?:[이가은는의께 \t,/()|]|$)"
_BEFORE_PARTICLE = rf"(?:{_COMPOUND_SURNAME}[가-힣]{{1,2}}|{_SURNAME}[가-힣]{{2}})(?=님?께|에게)"
# "작성자 홍길동 (안전부)", "책임자: 홍길동 과장", "인사팀장 홍길동, …", "담당자 홍길동 앞".
_SUBJECT_PARTICLE = r"(?=[이가은는][ \t])"
_ROLE_THEN_PERSON_RE = re.compile(
    rf"(?<![가-힣])(?P<label>{_ROLE}){_LABEL_NOTE}(?:[ \t]*[:：=\-–~\[<(][ \t]*|[ \t]+)(?:[가-힣]{{1,12}}[팀과실부처국단][ \t]+)?{_NOT_A_PERSON}{_COMMON_WORD}"
    rf"(?:{_SURNAME}[가-힣]{{2}}{_SUBJECT_PARTICLE}|{_FULL_NAME}(?=[ \t]*(?:$|[(,/|)\]>]|외 \d|(?:{_JOB_TITLE}|교수){_AFTER_NAME_WITH_TITLE}|(?:앞|님|씨)(?![가-힣])))|{_BEFORE_PARTICLE})"
)
# "접수 담당자는 홍길동입니다."
_ROLE_IS_PERSON_RE = re.compile(
    rf"(?<![가-힣])(?P<label>{_ROLE})[은는][ \t]+(?:[가-힣]{{1,12}}[팀과실부처국단][ \t]+)?{_NOT_A_PERSON}{_COMMON_WORD}"
    rf"(?:{_COMPOUND_SURNAME}[가-힣]{{1,2}}|{_SURNAME}[가-힣]{{2}})(?=입니다|이며|이고|이다|[ \t]*{_JOB_TITLE})"
)
# "홍길동 주무관이", "홍길동(인사팀장)"처럼 직위가 바로 이어지는 이름. 앞말과 상관없이 가림.
# "선임", "책임"은 업무 글에도 흔해 빼고, "정책국 국장"처럼 부서로 끝나는 말도 뺌.
_TITLE_AFTER_NAME = r"(?:주임|대리|과장|차장|팀장|부장|실장|계장|국장|처장|주무관|사무관|서기관|연구원|연구사|교수|박사|선생님|매니저)"
_PERSON_THEN_TITLE_RE = re.compile(
    rf"(?<![가-힣]){_NOT_A_PERSON}{_COMMON_WORD}(?!연구원)(?:{_COMPOUND_SURNAME}[가-힣]{{1,2}}|{_SURNAME}(?![가-힣][팀과실부처국단소회관])[가-힣]{{2}})"
    rf"(?=[ \t]+{_TITLE_AFTER_NAME}(?:[이가은는의께에을를과와 \t,/().|]|입니다|$)|[ \t]*\([가-힣 ]{{0,10}}{_TITLE_AFTER_NAME}\))"
)
# "작성: 기획예산과 홍길동", "검토 홍길동 / 승인 …". 쌍점이 없으면 결재 단계가 둘 이상 적힌 줄만 봄.
_SIGN_STEP = r"(?:기안|작성|검토|확인|승인|결재|전결)"
_SIGN_STEP_THEN_PERSON = (
    rf"(?:[가-힣]{{1,12}}[팀과실부처국단][ \t]+)?{_NOT_A_PERSON}{_COMMON_WORD}{_FULL_NAME}"
    rf"(?=[ \t]*(?:{_JOB_TITLE}[ \t]*)?(?:$|[(,/|)]))"
)
_SIGN_STEP_COLON_RE = re.compile(rf"(?<![가-힣])(?P<label>{_SIGN_STEP})[ \t]*[:：][ \t]*{_SIGN_STEP_THEN_PERSON}")
_SIGN_STEPS_RE = re.compile(rf"(?<![가-힣])(?P<label>{_SIGN_STEP})[ \t]+{_SIGN_STEP_THEN_PERSON}")
_SEVERAL_SIGN_STEPS_RE = re.compile(rf"(?:^|[/|,][ \t]*){_SIGN_STEP}[ \t][^/|,]{{1,30}}[/|,][ \t]*{_SIGN_STEP}(?![가-힣])")
# "운영지원과 홍길동에게", "안전실 홍길동 차장이".
_DEPARTMENT_THEN_PERSON_RE = re.compile(
    rf"(?P<label>[팀과실부처국단]|(?<![가-힣])담당)[ \t]+{_NOT_A_PERSON}{_COMMON_WORD}"
    rf"(?:{_FULL_NAME}(?=[ \t]*(?:{_JOB_TITLE}{_AFTER_NAME_WITH_TITLE}|(?:앞|님|씨)(?![가-힣])))|{_BEFORE_PARTICLE})"
)
# "작성 2026.10.02. 총무팀 홍길동"처럼 날짜, 부서, 이름만 적고 끝나는 줄.
_DATED_PERSON_RE = re.compile(
    r"(?P<label>\d{4}[.\-/] ?\d{1,2}[.\-/] ?\d{1,2}\.?[ \t]+(?:[가-힣]{1,12}[팀과실부처국단][ \t]+)?)"
    rf"{_NOT_A_PERSON}{_COMMON_WORD}{_FULL_NAME}$"
)
_ENGLISH_PERSON_RE = re.compile(
    r"\b(?P<label>Contact|Name|Attn|Manager|Prepared by)(?:[ \t]*[:：][ \t]*|\.[ \t]+)[A-Z][a-z]+(?:[ \t-][A-Z]?[a-z]+){1,2}"
)
_NAME_COLUMN_RE = re.compile(r"성[ \t]*명|이[ \t]*름|담당자명?|작성자|책임자|실무자")
# 결재란: 칸이 모두 결재 단계 이름인 줄. 그 아래 줄에는 이름이 온다.
_APPROVAL_CELL_RE = re.compile(r"(?:기안|작성|검토|확인|승인|결재|담당|주임|대리|과장|차장|팀장|부장|실장|국장|처장|본부장|원장|기관장)?")
_NAME_CELL_RE = re.compile(rf"{_NOT_A_PERSON}{_COMMON_WORD}(?:{_FULL_NAME}|{_SURNAME}[가-힣])(?:[ \t]*{_JOB_TITLE})?")
_PERSON_CELL_RE = re.compile(rf"{_NOT_A_PERSON}{_COMMON_WORD}(?!담당|책임|실무){_FULL_NAME}")
_NAMED_SIGNATURE_RE = re.compile(
    r"^\s*[가-힣]{2,4}\s*[\(（]\s*(?:서명|인|印)\s*[\)）]\s*$"
)
# 분야가 둘 이상인 공고는 줄 앞에 "행정: "이 붙어 있어 그 뒤부터 다시 봄.
_POSITION_PREFIX_RE = re.compile(r"[^:：|]{1,40}: (?=\S)")
_CONTACT_MARKER_RE = re.compile(r"(?:채용\s*문의|문의처|연락처|채용\s*담당)", re.IGNORECASE)


class _NameColumns:
    """표에서 성명 칸과 결재란 아래에 오는 이름을 가린다. 칸 수와 구분 기호는 그대로 둔다."""

    def __init__(self) -> None:
        self.columns: list[int] = []
        self.count = 0
        self.approval = False

    def mask(self, line: str) -> str:
        if "|" not in line:
            self.columns, self.count = [], 0
            return line
        prefix = _POSITION_PREFIX_RE.match(line)
        position = prefix.group() if prefix else ""
        parts = line[len(position):].strip().strip("|").split("|")
        cells = [part.strip() for part in parts]
        approval = len(cells) > 2 and all(_APPROVAL_CELL_RE.fullmatch(cell) for cell in cells)
        named = [index for index, cell in enumerate(cells) if _NAME_COLUMN_RE.fullmatch(cell)]
        # "성명 | 홍길동 | 소속 | 총무과"처럼 값이 함께 있는 줄은 머리글이 아님.
        if approval or (named and len(cells) > 2 and not any(_PERSON_CELL_RE.fullmatch(cell) for cell in cells)):
            # 결재란은 맨 앞 "결재" 칸이 아래 줄에서 비어 있기도 해 그 칸을 뺀 줄도 같은 표로 봄.
            self.columns, self.count = list(range(len(cells))) if approval else named, len(cells)
            self.approval = approval
            return line
        if len(cells) != self.count and not (self.count and self.approval and len(cells) == self.count - 1):
            self.columns, self.count = [], 0
            return line
        hidden = [index for index in self.columns if index < len(cells) and _NAME_CELL_RE.fullmatch(cells[index])]
        if not hidden:
            return line
        for index in hidden:
            parts[index] = " [이름 제거] "
        return f"{position}| " + "|".join(parts).strip() + " |" if line[len(position):].lstrip().startswith("|") else position + "|".join(parts).strip()


def sanitize_external_ai_source_text(value: object, *, max_chars: int | None = None) -> str:
    """Remove direct contact identifiers from text sent to an external model.

    Matching and review code may retain the original document locally.  This
    helper is intentionally applied only at the external-AI boundary so that
    official NCS classification evidence is not weakened by redaction.
    """

    text = str(value or "")
    if not text:
        return ""

    cleaned_lines: list[str] = []
    name_columns = _NameColumns()
    for raw_line in text.splitlines():
        line = name_columns.mask(raw_line)
        label = line.strip()  # 앞뒤 빈칸이 길면 아래 규칙이 그 길이의 제곱만큼 걸림
        position = ""
        # "행정: 부서장 확인: 홍길동 (인)"처럼 이름표가 둘까지 겹침.
        for _ in range(2):
            if any(rule.match(label) for rule in (_CONTACT_LABEL_RE, _SIGNATURE_LABEL_RE, _NAMED_SIGNATURE_RE)):
                break
            prefix = _POSITION_PREFIX_RE.match(label)
            if not prefix:
                break
            position += prefix.group()
            label = label[prefix.end():]
        if _CONTACT_LABEL_RE.match(label) or (
            _CONTACT_MARKER_RE.search(line)
            and (_EMAIL_RE.search(line) or _KOREAN_PHONE_RE.search(line))
        ):
            # "연락처(담당자 홍길동): 055-…"의 앞부분은 분야 이름이 아니므로 남기지 않음.
            position = "" if _CONTACT_MARKER_RE.search(position) else position
            cleaned_lines.append(f"{position}[연락처 정보 제거]")
            continue
        if (
            _SIGNATURE_LABEL_RE.match(label)
            or _SIGNATURE_ONLY_RE.match(label)
            or _NAMED_SIGNATURE_RE.match(label)
        ):
            cleaned_lines.append(f"{position}[서명 정보 제거]")
            continue
        line = _LABELED_PERSON_RE.sub(
            lambda match: f"{match.group('label')}: [이름 제거]",
            line,
        )
        line = _UNDELIMITED_LABELED_PERSON_RE.sub(
            lambda match: f"{match.group('label')}: [이름 제거]",
            line,
        )
        sign_steps = (_SIGN_STEP_COLON_RE, _SIGN_STEPS_RE) if _SEVERAL_SIGN_STEPS_RE.search(line) else (_SIGN_STEP_COLON_RE,)
        for rule in (_ROLE_THEN_PERSON_RE, _ROLE_IS_PERSON_RE, *sign_steps, _ENGLISH_PERSON_RE):
            line = rule.sub(lambda match: f"{match.group('label')}: [이름 제거]", line)
        line = _DEPARTMENT_THEN_PERSON_RE.sub(lambda match: f"{match.group('label')} [이름 제거]", line)
        line = _PERSON_THEN_TITLE_RE.sub("[이름 제거]", line)
        line = _DATED_PERSON_RE.sub(lambda match: f"{match.group('label')}[이름 제거]", line)
        without_contact = _KOREAN_PHONE_RE.sub("[전화번호 제거]", _EMAIL_RE.sub("[이메일 제거]", line))
        if without_contact != line:
            line = _LABELED_PERSON_BESIDE_CONTACT_RE.sub(
                lambda match: f"{match.group('label')}: [이름 제거]",
                without_contact,
            )
            line = _PERSON_BESIDE_CONTACT_RE.sub(" [이름 제거] ", line).strip()
        line = _RESIDENT_ID_RE.sub("[주민등록번호 제거]", line)
        cleaned_lines.append(line)

    cleaned = "\n".join(cleaned_lines)
    if max_chars is not None:
        cleaned = cleaned[: max(0, int(max_chars))]
    return cleaned
