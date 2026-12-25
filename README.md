<p align="center"><strong>▶ NCScope 30초 3D 광고</strong></p>
<p align="center">
  <a href="./docs/media/ncscope-3d-ad.mp4">
    <img src="./docs/media/ncscope-3d-ad.gif" alt="NCScope 30초 3D 광고" width="960">
  </a>
</p>
<p align="center">빈 면접 질문서에서 NCS 세분류 확정, KSA 원문, 질문과 평가기준, AI 품질검수까지 · 클릭하면 1080p60 MP4가 열립니다.</p>

<br>

<p align="center"><strong>▶ NCScope 32초 브랜드 홍보 영상</strong></p>
<p align="center">
  <a href="./docs/media/ncscope-promo.mp4">
    <img src="./docs/media/ncscope-promo.gif" alt="NCScope 32초 브랜드 홍보 영상" width="960">
  </a>
</p>
<p align="center">문제 제기, 핵심 가치, 실제 제품 하이라이트, 실행 안내 · 클릭하면 원본 MP4가 열립니다.</p>

<br>

<p align="center"><strong>▶ NCScope 2분 3초 상세 설명 영상</strong></p>
<p align="center">
  <a href="./docs/media/ncscope-explainer.mp4">
    <img src="./docs/media/ncscope-explainer.gif" alt="NCScope 2분 3초 상세 설명 영상" width="960">
  </a>
</p>
<p align="center">문서 파싱부터 NCS 근거 추적 결과까지 실제 조작 전체 · 클릭하면 원본 MP4가 열립니다.</p>

<p align="center"><a href="https://ncscope.vercel.app"><strong>NCScope 실행하기</strong></a></p>

# NCScope v1.4.12

채용공고문과 NCS 직무기술서를 읽어, 공식 NCS의 지식·기술·태도(KSA)를 근거로 구조화 면접 질문 초안을 만드는 비공식 업무 보조도구입니다.

공개 서비스: **https://ncscope.vercel.app**

<p align="center"><img src="docs/images/upload-and-review.jpg" alt="왼쪽은 공고문과 직무기술서를 올린 화면, 오른쪽은 직무기술서에서 읽은 세분류와 능력단위를 검토하는 화면" width="900"></p>

지어낸 예시 문서([공고문](docs/examples/notice.txt), [직무기술서](docs/examples/job_description.txt))를 올린 화면입니다. 왼쪽이 올리는 칸, 오른쪽이 읽은 내용을 사람이 확인하는 칸입니다. NCS_MCP 없이 찍어서 공식 능력단위 목록은 비어 있습니다.

## 업데이트 내역

### 2026-12-25

- 외부 AI로 보내기 전에 가리는 이름의 범위를 넓혔습니다. "담당자는 홍길동입니다", "홍길동 주무관", 결재란, 표의 성명 칸, 영문 이름을 가립니다. 처음 보는 형식에서는 아직 이름의 60%가 남으니 올리기 전에 직접 지우세요.
- 업무 낱말이 이름으로 잘못 지워지던 것과, 검토 화면에 빈 노란 칸이 보이던 것을 고쳤습니다.
- 서버 안내에 나오던 영어와 내부 이름을 한국어로 바꿨습니다.
- 빈 데이터베이스로 서버 여러 개를 함께 켤 때 멈추던 문제를 고쳤습니다.
- 알려진 취약점이 있던 pypdf를 7.2.0으로 올렸습니다.

공개 서비스에 어느 판이 올라가 있는지는 [릴리스](https://github.com/koul777/NCScope/releases)에서 확인하세요. 잰 값은 [잰 성능](#잰-성능)에 있습니다.

## 누가 언제 쓰나

공공기관에서 면접 질문을 준비하는 채용 담당자가 씁니다.

- 직무기술서에 적힌 NCS 세분류와 능력단위를 확인할 때
- 공고의 담당업무와 평가항목에 맞는 질문, 꼬리질문, 평가포인트 초안이 필요할 때
- 질문이 어떤 KSA에서 나왔는지 근거를 남겨야 할 때

결과는 초안입니다. 면접에 쓰기 전에 사람이 검토해야 합니다.

## 3분 안에 켜 보기

설치 없이 쓰려면 [공개 서비스](https://ncscope.vercel.app)를 여세요. 질문을 만들 때는 본인의 OpenAI API 키가 필요하고 사용량만큼 요금이 나옵니다.

내 컴퓨터에서 켜려면 Python 3.11 이상과 Node.js 20 이상이 필요합니다.

```bash
pip install -r requirements.txt
npm ci
python -m uvicorn app.main:app --host 127.0.0.1 --port 8015
```

1. 브라우저에서 `http://127.0.0.1:8015`를 엽니다.
2. `docs/examples`의 공고문과 직무기술서를 올립니다.
3. 읽은 내용을 확인하고 고칩니다.

여기까지는 API 키도 NCS_MCP도 필요 없습니다. 질문까지 만들려면 KSA를 조회하는 별도 서버 NCS_MCP가 있어야 하며, 저장소에는 들어 있지 않습니다. 서버를 켜기 전에 주소를 정합니다.

```powershell
$env:NCS_MCP_URL="http://127.0.0.1:8778/mcp"
```

macOS와 리눅스에서는 `export NCS_MCP_URL=http://127.0.0.1:8778/mcp`를 씁니다. 준비 방법은 [DEPLOYMENT.md](DEPLOYMENT.md)에 있습니다. 윈도우에서는 `START_NCSCOPE.bat`으로도 켤 수 있습니다.

## 할 수 있는 일

1. 공고문과 직무기술서를 올립니다. PDF, HWP, HWPX, DOCX, TXT와 이를 담은 ZIP을 받습니다. ALIO 공고 주소를 넣어 공개 첨부를 가져올 수도 있습니다.
2. 읽은 업무, 자격, 우대, 평가항목을 고치고 세분류 하나를 확정합니다.
3. 면접 형태를 고르면 주질문, 꼬리질문, 평가포인트를 만듭니다.
4. 별도 AI 검수를 통과한 질문만 보여 주고 복사와 내려받기를 엽니다.

예시 문서를 올리면 이렇게 읽습니다.

| 문서에 적힌 것 | 화면에 나오는 것 |
| --- | --- |
| 직무기술서의 `세분류: 01. 인사` | 세분류 후보 `인사` |
| `능력단위: 인사기획, 인력채용, 교육훈련운영` | 능력단위 세 줄 |
| 공고문의 지원자격 `인사 업무 경력 3년 이상` | 지원자격 칸에 같은 글 |
| 공고문의 면접 평가항목 `직무역량 50점, 의사소통 30점, 직업윤리 20점` | 평가항목 칸에 제목과 배점까지 같은 글 |

## 질문을 만드는 규칙

- 생성 방식은 `openai_api` 하나입니다. OpenRouter, 서버 공용키, 구독 로그인으로 우회하지 않습니다.
- 키는 공식 `https://api.openai.com/v1`에만 보내고 브라우저, 파일, DB에 저장하지 않습니다.
- 한 번에 세분류 1개, 면접형태 1개, 주질문 최대 5개를 만들고 285초 안에 끝냅니다.
- 질문은 AI가 쓰고 서버는 틀에 맞춘 문장(`server_ksa_fallback`, `template_fallback`)으로 대신 채우지 않습니다.
- 면접관 가이드를 사람이 검토해 줄인 `app/resources/ncs_interviewer_guide_2020.json`을 작성 지침으로 씁니다.
- 문서는 [Kordoc](https://github.com/chrisryugj/kordoc)으로 서비스 안에서 읽고 외부 변환 API로 보내지 않습니다. 운영 배포에서는 `KORDOC_BRIDGE_ED25519_PRIVATE_KEY`로 만든 120초 유효 요청 서명을 확인합니다.

### 독립 AI 품질검수

초안을 쓴 모델과 다른 모델이 다시 봅니다. KSA 연결·측정성, 직무 근거, 면접기법 적합성, 평가 관찰성은 3점 이상, 한국어 자연스러움·꼬리질문 연계·비기계적 표현은 2점 이상이면 통과합니다. 전체 평균으로 추가 탈락시키지 않으며, 떨어진 문항은 한 번 새로 써서 다시 검수합니다. 그래도 통과하지 못하면 질문을 반환하지 않습니다.

## 잰 성능

지금 소스의 값입니다. 공개 서비스가 쓰는 판은 [릴리스](https://github.com/koul777/NCScope/releases)에서 확인하세요.

**외부 AI로 보내기 전 이름 가리기.** 지어낸 이름 3,854개를 문장 형식마다 넣어 가려지지 않은 수를 셌습니다(2026-12-25, 맥스튜디오, Python 3.12.16). 고치기 전은 커밋 `532715c`입니다.

| 문장 형식 | 고치기 전 | 지금 |
| --- | ---: | ---: |
| 규칙을 고칠 때 본 25가지 | 77,174 / 96,350 (80%) | 15,628 / 96,350 (16%) |
| 처음 재는 10가지 | 38,540 / 38,540 (100%) | 23,180 / 38,540 (60%) |

**처음 보는 형식에서는 이름의 절반 이상이 그대로 남습니다.** 이 기능만 믿지 말고 올리기 전에 이름과 연락처를 직접 지우세요.

```bash
python scripts/benchmark_name_redaction.py
```

아래 값은 저장소에 넣지 않은 문서로 재서 저장소만으로는 다시 잴 수 없습니다.

| 지표 | 값 | 잰 날과 조건 |
| --- | --- | --- |
| 직무기술서 57건의 현행 세분류 이름 F1 | 99.69% | 2026-08, AI 둘이 따로 보고 다른 AI가 정리한 기준. 사람이 만든 정답이 아님 |
| 같은 문서에서 세분류가 모두 맞은 비율 | 98.25% | 위와 같음 |
| 공고 10건과 직무기술서 3건에서 읽어야 할 말 | 61개 중 44에서 61 | 2026-12-24, 이 문서를 보며 고친 값 |
| 같은 문서에서 다른 칸에 잘못 섞인 말 | 84개 중 28에서 0 | 위와 같음 |
| 직무기술서 한 건 분석 시간 | 74.3ms에서 80.3ms | 2026-12-24, 윈도우 PC, 72회 번갈아 잰 가운데 값. 빨라지지 않음 |

평가 방법과 한계는 [평가 절차](docs/EVALUATION.md), 8월 릴리스의 값은 [릴리스 상태](docs/RELEASE_STATUS.md)에 있습니다.

## 자료와 개인정보

- 질문을 만들 때 확정한 글이 OpenAI로 갑니다. 이름, 전화번호, 이메일, 주민등록번호 형식은 지우고 보내지만 위 표처럼 남는 것이 있습니다.
- 담당자 이름, 연락처, 서명, 실제 지원자 사례, 비공개 정보는 올리기 전에 지우세요. 기관이 외부 AI 전송을 금지한 자료에는 생성 기능을 쓰지 마세요.
- OpenAI는 API 자료를 기본적으로 학습에 쓰지 않지만 남용 감시 기록을 최대 30일 보관할 수 있습니다. [API 데이터 제어](https://developers.openai.com/api/docs/guides/your-data#default-usage-policies-by-endpoint)와 [기업 개인정보 안내](https://openai.com/enterprise-privacy/)를 확인하세요.
- 그림 읽기(`ENABLE_VISION_OCR=true`)를 켜면 스캔한 쪽이 가려지지 않고 OpenAI로 갑니다. 기본은 꺼져 있습니다.

운영할 때 지킬 것은 [DEPLOYMENT.md](DEPLOYMENT.md)와 [SECURITY.md](SECURITY.md)에 있습니다.

## 알려진 한계

- NCS_MCP 없이는 공식 능력단위와 KSA를 조회하지 못해 질문을 만들 수 없습니다.
- 글자가 없는 스캔 문서는 기본 설정에서 읽지 못합니다.
- 내 컴퓨터에서 읽히던 복잡한 PDF가 공개 서비스에서 `422`로 실패한 사례가 한 건 있습니다. 이때 추정한 내용을 보여 주지 않고 실패를 알립니다.
- 공고 수집을 이어서 돌리는 `scripts/run_alio_pipeline.py`는 macOS에서 실행 중인지 확인하지 못해 멈춥니다. 윈도우와 리눅스용입니다.
- `evidence_id`는 질문이 어느 KSA에서 나왔는지 알려 줄 뿐, 그 KSA를 잘 측정한다는 증명은 아닙니다.

## 시험 돌리기

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

외부 AI를 부르지 않습니다. Git으로 받은 폴더에서 돌리세요. 릴리스 기록을 확인하는 시험 두 개가 Git 기록을 읽습니다. macOS에서는 위 수집 도구의 시험 하나가 실패합니다.

## 더 볼 것

- [사용 안내와 동작 규칙](docs/GUIDE.md): 영상 설명, 세분류와 KSA 처리, ALIO 수집, API 오류
- [평가 절차와 릴리스 규칙](docs/EVALUATION.md), [평가 원칙](docs/PERFORMANCE_KPI_GUARDRAILS.md)
- [릴리스 상태와 변경 기록](docs/RELEASE_STATUS.md), [v1.4.12 릴리스 노트](docs/releases/v1.4.12.md), [업데이트 알림 받기](docs/RELEASE_STATUS.md#업데이트-내역-구독하기)
- [구조화 면접 안내](STRUCTURED_INTERVIEW_GUIDE.md), [자동 검증 결과](https://github.com/koul777/NCScope/actions)

## 라이선스

이 저장소의 라이선스는 아직 정하지 않았습니다. 사용한 자료와 라이브러리의 표기는 [NOTICE.md](NOTICE.md)와 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)에 있습니다.
