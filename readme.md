# 주식 분석 에이전트 (프로젝트 전용)

이 저장소를 연 Claude Code 세션에만 적용되는 서브에이전트 9개를 `.claude/agents/`에, 전체 파이프라인을 한 번에 실행하는 슬래시 커맨드 `/analyze` 등을 `.claude/commands/`에 정의해 두었습니다. 다른 프로젝트에는 영향을 주지 않습니다.

> ⚠️ 이 프로젝트의 분석 결과는 투자 권유가 아니며, 실제 투자 판단과 책임은 사용자 본인에게 있습니다.

## 설치 및 요구 사항

1. **Claude Code** (CLI, 데스크톱 앱 또는 IDE 확장)
2. **Python 3.14** — 가격 조회 스킬, 모의 투자 엔진, 기록 검증 hook이 사용합니다. 포함된 `naverstock-web-api` 스킬이 Python 3.14만 지원·검증합니다. 표준 라이브러리만 쓰므로 추가 패키지 설치는 필요 없습니다.
3. 저장소 받기 — `git clone https://github.com/hyunw0517/Stock-Analysis.git` 또는 GitHub 페이지의 **Code → Download ZIP**
4. Claude Code에서 이 폴더를 열고 `/analyze 삼성전자`처럼 실행합니다.

### Python 실행 명령 (`py`) 관련

에이전트·커맨드·hook(`.claude/settings.json`)은 Python을 **`py`** 명령으로 호출합니다(Windows의 Python Launcher 기준).

- **Windows**: python.org 설치본에 `py`가 포함되어 있어 그대로 동작합니다. 셸(PowerShell / Git Bash)에 관계없이 동작합니다. hook은 셸을 거치지 않는 exec 형식(`command` + `args`)으로 등록되어 있습니다.
- **macOS / Linux**: `py` 명령이 없으므로 PATH에 `py` → `python3` 링크를 만드세요. 파일을 고칠 필요가 없습니다.
  ```bash
  mkdir -p ~/.local/bin && ln -s "$(command -v python3)" ~/.local/bin/py   # ~/.local/bin 이 PATH에 있어야 합니다
  py --version   # Python 3.14.x 확인
  ```

### PDF 보고서 (선택)

`create-report`는 pandoc, wkhtmltopdf, Edge/Chrome 헤드리스, weasyprint 중 시스템에 있는 도구로 PDF를 만듭니다. 아무것도 없으면 HTML만 생성됩니다.

## 폴더 구조

```
stock/
├─ .claude/
│  ├─ agents/        # 서브에이전트 9개 (아래 표 참고)
│  ├─ commands/
│  │  ├─ analyze.md  # /analyze 슬래시 커맨드 (전체 파이프라인)
│  │  ├─ review.md   # /review 슬래시 커맨드 (전 종목 정확도 검증 + 전체 평가)
│  │  ├─ portfolio.md  # /portfolio all|me|you 모의 투자 현황
│  │  ├─ buy.md      # /buy 종목 수량|금액 (내 모의 계좌 매수)
│  │  └─ sell.md     # /sell 종목 수량|전량 (내 모의 계좌 매도)
│  ├─ scripts/
│  │  ├─ review_aggregate.py       # /review의 적중률 집계 스크립트
│  │  ├─ paper_trade.py            # 모의 투자 엔진 (A 자동 시뮬레이션 / B 수동 장부)
│  │  └─ paper_trade_config.json   # 초기 자금·수수료·세율·판정별 비중 설정
│  ├─ hooks/
│  │  └─ validate_history.py  # history 기록 frontmatter 자동 검증 (PostToolUse hook)
│  ├─ settings.json  # hook 등록
│  └─ skills/
│     └─ naverstock-web-api/  # 네이버증권 비공식 공개 API 읽기 전용 스킬 (technical-analyst가 사용)
├─ history/          # 종목명(YYYY-MM-DD).md 판단 기록 (history-writer가 생성)
├─ review/           # 사후 평가 결과 (aggressive-strategist가 판단 전에 읽음)
│  ├─ accuracy/      # 종목명.md 종목별 정확도 검증 (accuracy-verification이 생성)
│  └─ review(YYYY-MM-DD).md  # 전체 평가 (/review가 생성)
├─ portfolio/        # 모의 투자 산출물 (git 제외)
│  ├─ prices/        # 종목·KOSPI 일봉 누적 캐시
│  ├─ me/ledger.json # 내 계좌(B) 매매 장부
│  ├─ agent/trades.json  # 에이전트 계좌(A) 시뮬레이션 거래 내역
│  └─ portfolio(YYYY-MM-DD)-계좌.md  # /portfolio 실행 결과
├─ report/           # report(YYYY-MM-DD).pdf 종합 보고서 (create-report가 생성)
│  └─ fonts/         # NanumGothic.ttf 등 PDF 임베드용 나눔고딕 폰트 파일
├─ guide.pdf         # 사용 가이드 (원본: docs/guide.html)
├─ docs/guide.html   # guide.pdf 원본 — 수정 후 Edge/Chrome 헤드리스 --print-to-pdf 로 다시 생성
├─ LICENSE
└─ readme.md
```

## 에이전트 목록

| 이름 | 파일 | 역할 |
|---|---|---|
| `financial-analyst` | `.claude/agents/financial-analyst.md` | 재무 분석가 — 매출 추이, 영업이익률, 순이익률, PER, PBR, ROE, 부채비율, 유동비율을 조사하고 A~D 등급으로 재무 건전성 평가 |
| `news-analyst` | `.claude/agents/news-analyst.md` | 뉴스 분석가 — 최근 1개월 **종목 직접 뉴스**를 호재/악재로 분류하고 시장 심리(긍정/중립/부정) 판정 |
| `industry-researcher` | `.claude/agents/industry-researcher.md` | 산업 연구원 — **업종에 직결된** 글로벌 동향, 경쟁사 실적, 정책/규제 변화를 조사하고 업종 전망(긍정/중립/부정) 판정 |
| `geopolitical-analyst` | `.claude/agents/geopolitical-analyst.md` | 지정학/매크로 리스크 분석가 — 전쟁·분쟁, 선거/정권교체, 환율, 금리, 원자재 가격, 통상·외교 갈등 등 **종목명이 직접 언급되지 않는 거시 이슈**가 해당 종목에 미치는 간접 영향을 판정 |
| `technical-analyst` | `.claude/agents/technical-analyst.md` | 기술적 분석가 — 가격·거래량·이동평균선 구조만 보고 신고가 함정, 쌍봉, 이동평균선 속임수 패턴, 상승/하락 추세전환 완성 여부를 판정 |
| `aggressive-strategist` | `.claude/agents/aggressive-strategist.md` | 공격적 전략가 — 위 다섯 분석을 종합해 최종 투자 판단(적극 매수/분할 매수/관망/비중 축소/매도) + 목표 수익률/손절 라인/진입 타이밍 제시 |
| `history-writer` | `.claude/agents/history-writer.md` | 결과 기록자 — `aggressive-strategist`가 판단을 낼 때마다 그 결과를 `history/종목명(날짜).md`로 저장 (사후 검증용). PDF 생성 여부는 묻지 않음(`/analyze`가 Y/N으로 확인) |
| `create-report` | `.claude/agents/create-report.md` | 보고서 생성자 — 날짜를 지정하면 `history/`의 해당 날짜 기록들을 모아 `./report/report(날짜).pdf`로 생성(한글 폰트: `./report/fonts/`의 나눔고딕 기본) |
| `accuracy-verification` | `.claude/agents/accuracy-verification.md` | 정확도 검증 — `history/`에 쌓인 과거 판단과 실제 가격 흐름을 비교해 `aggressive-strategist`의 적중률을 측정 (독립 호출) |

> `news-analyst`·`industry-researcher`·`geopolitical-analyst` 세 에이전트는 커버 범위가 서로 겹치지 않도록 역할을 나눠 놓았습니다: 종목 직접 뉴스 / 업종 내부 정책·경쟁 / 종목명이 안 나오는 거시·지정학 이슈. 예를 들어 "미국-이란 전쟁", "미국 중간선거 결과"처럼 종목명이 직접 언급되지 않는 이슈는 `geopolitical-analyst`가 전담합니다.
>
> `technical-analyst`는 위 네 에이전트와 완전히 다른 축입니다 — 재료(뉴스·재무·산업·거시)가 아니라 **차트 구조 자체**(정배열/역배열, 고점·저점 패턴)만 봅니다. "신고가=호재", "눌림목=매수 기회" 같은 통념을 그대로 따르지 않고, 신고가 직후 쌍봉이 형성되는지, 이동평균선 이탈 후 반등이 진짜 반등인지 속임수인지, 고점/저점 구조상 추세가 전환됐는지를 판정합니다. 외부 차트 교육 자료를 참고해 정리한 판단 틀입니다(원 자료는 저작권 문제로 저장소에 포함하지 않습니다).

각 에이전트는 자기 역할에만 집중하도록 설계되어 있어, 다른 영역(예: 재무 분석가가 뉴스나 투자 의견을 언급하는 것)은 다루지 않습니다.

## `naverstock-web-api` 스킬 (가격·차트 데이터 소스)

`technical-analyst`는 WebSearch로 가격/캔들 데이터를 추측하는 대신, `.claude/skills/naverstock-web-api/`에 설치된 [naverstock-api-skill](https://github.com/dd3ok/naverstock-api-skill)(MIT 라이선스) 스킬로 네이버증권의 비공식·읽기 전용 공개 API를 직접 호출합니다.

- **용도**: 종목코드 조회(`search.py`), 현재가·52주 최고/최저가·PER/PBR 스냅샷(`stock_summary.py`), 일봉·주봉 OHLCV(`stock_detail_pages.py chart-prices`)
- **실행 방법**: `py .claude/skills/naverstock-web-api/scripts/<스크립트>.py ...` (macOS/Linux는 위 [Python 실행 명령](#python-실행-명령-py-관련) 참고)
- **안전 설계**: 로그인·계정·주문·보유종목 등 민감 엔드포인트는 코드 레벨에서 차단(allowlist/denylist), 표준 라이브러리만 사용(추가 의존성 없음), 응답 크기·요청량 상한 적용. 자세한 사용 규칙은 `.claude/skills/naverstock-web-api/SKILL.md`와 `references/safety-rules.md` 참고.
- **한계**: 비공식·미문서화 API라 경로나 응답 형식이 예고 없이 바뀔 수 있습니다. 로그인/계좌/매매 관련 기능은 없습니다(읽기 전용).

## 사용법

### 0. `/analyze` 슬래시 커맨드 (가장 권장)

다섯 전문가 병렬 분석 → `aggressive-strategist` 종합 → `history-writer` 기록까지 전체 파이프라인을 한 줄로 실행합니다. 정의 파일은 `.claude/commands/analyze.md`입니다.

```
/analyze 삼성전자
/analyze SK하이닉스 2026년 11월 둘째주 기준
```

커맨드는 기준일 확정 → 다섯 전문가 병렬 호출 → 종합 판단 → 기준가 확정(전문가별 현재가가 다르면 근거와 함께 선택) → 기록 → 요약 보고 → PDF 보고서 생성 확인(Y/N) 순서로 진행합니다. `Y`를 입력하면 `create-report`가 실행되고, `N`을 입력하거나 아무것도 입력하지 않으면 생략됩니다. 아래 1~3번은 커맨드 없이 직접 지시하는 방법입니다.

### 1. 개별 호출

Claude Code 대화창에서 특정 종목을 지정해 역할 하나만 쓸 수 있습니다.

```
financial-analyst로 삼성전자 재무 분석해줘
```

```
news-analyst로 카카오 최근 한 달 뉴스 심리 분석해줘
```

### 2. 전체 파이프라인 직접 호출

다섯 전문가 → 전략가 종합까지 한 번에 요청:

```
삼성전자 분석해줘, financial-analyst, news-analyst, industry-researcher, geopolitical-analyst,
technical-analyst를 각각 호출한 다음 aggressive-strategist로 종합해줘
```

Claude가 다섯 전문가 에이전트를 병렬로 실행하고, 결과가 모두 모이면 `aggressive-strategist`에게 다섯 결과를 입력으로 넘겨 최종 판단(5단계 판정 + 목표 수익률 + 손절 라인 + 진입 타이밍)을 받습니다.

### 3. 결과 기록 (`history-writer`)

`aggressive-strategist`가 최종 판단을 낼 때마다, 그 결과를 `history-writer`에게 넘겨 `history/종목명(날짜).md` 파일로 저장합니다. 파이프라인 전체를 요청하면 자연스럽게 마지막 단계로 이어집니다.

```
삼성전자 분석해줘. financial-analyst, news-analyst, industry-researcher, geopolitical-analyst,
technical-analyst 결과를 모아서 aggressive-strategist로 종합하고, 그 결과를 history-writer로 기록까지 남겨줘
```

기록 파일은 맨 위에 YAML frontmatter를 포함하며, 이후 `accuracy-verification`이 이 값을 기계적으로 읽어 검증에 사용합니다.

| 필드 | 형식 | 비고 |
|---|---|---|
| `stock`, `ticker` | 문자열 | 종목코드 확인 불가 시 `unknown` |
| `analysis_date` | `YYYY-MM-DD` | 분석 기준일 |
| `reference_price` | 숫자(원) | 분석 시점 기준가 |
| `verdict` | 적극 매수 / 분할 매수 / 관망 / 비중 축소 / 매도 | |
| `target_return_pct` | 숫자(%) | 범위로 제시되면 하한값 |
| `target_return_pct_max` | 숫자(%) | 범위일 때만 기록(상한값) |
| `stop_loss_pct` | 숫자(%) | 예: `-15` |
| `financial_grade` | A / B / C / D / unknown | |
| `news_sentiment`, `industry_outlook`, `geopolitical_risk` | 긍정 / 중립 / 부정 / unknown | |
| `technical_signal` | 상승추세전환 / 하락추세전환 / 상승추세유지 / 추세전환진행중 / 횡보 / unknown | |

숫자 필드에는 따옴표·`%`·`원`·`~`를 넣지 않습니다. 예: 목표 수익률 "25~30%" → `target_return_pct: 25`, `target_return_pct_max: 30`.

**자동 검증 hook**: `history/종목명(날짜).md`가 Write/Edit로 저장될 때마다 `.claude/hooks/validate_history.py`가 실행되어 필수 필드 누락, 허용되지 않은 값, 숫자 필드 형식, 손절값 부호(0 이하), 파일명과 `stock`·`analysis_date` 일치 여부를 검사합니다. 실패하면 exit 2로 오류를 돌려줘, 기록한 에이전트가 그 메시지를 보고 스스로 고칩니다. 수동 점검: `py .claude/hooks/validate_history.py history/*.md`

PDF 보고서 생성 여부는 `history-writer`가 아니라 `/analyze` 커맨드가 마지막에 **Y/N**으로 묻습니다. `Y`를 입력하면 `create-report`가 실행되고, `N`이나 빈 입력이면 생략됩니다. `history-writer`를 직접 호출한 경우에는 묻지 않으므로, 필요하면 아래처럼 `create-report`를 따로 호출하십시오.

### 3-1. PDF 보고서 생성 (`create-report`)

날짜 하나를 지정하면 `history/`에서 그 날짜의 기록(`종목명(YYYY-MM-DD).md`) 파일을 모두 찾아 한 개의 PDF로 합칩니다. 표지 + 종목별 요약 표 + 종목별 상세 섹션으로 구성되며, **한글 기본 폰트는 `./report/fonts/`에 있는 나눔고딕(NanumGothic)**입니다.

```
create-report로 2026-11-09 기록 PDF 보고서 만들어줘
```

- 해당 날짜의 기록이 `history/`에 없으면 "해당 날짜의 기록이 없습니다"라고 보고하고 종료합니다.
- `./report/fonts/NanumGothic.ttf`(및 Bold/ExtraBold)를 `@font-face`로 PDF에 직접 임베드합니다. 혹시 이 폴더가 비어 있으면 `reference/fonts/` → 시스템 폰트 순으로 찾고, 그래도 없으면 대체 폰트(맑은 고딕)로 렌더링되었다고 완료 보고 시 명시합니다.
- PDF 변환은 `pandoc` → `wkhtmltopdf` → Edge/Chrome 헤드리스 → Python `weasyprint` 순서로 사용 가능한 도구를 찾아 시도하며, 모두 실패하면 HTML 파일만 남기고 실패 사실을 보고합니다.
- 변환용 중간 HTML(폰트 임베드로 10MB 이상)은 PDF 생성이 확인되면 자동 삭제되고, 변환에 실패했을 때만 남습니다.
- 결과물은 `./report/report(YYYY-MM-DD).pdf`에 저장됩니다. 같은 이름의 파일이 이미 있으면 덮어쓰지 않고 먼저 확인을 요청합니다.

### 4. 정확도 검증 (`accuracy-verification`, 독립 호출)

다른 에이전트들과 달리 파이프라인에 자동으로 끼지 않고, **필요할 때 따로** 호출합니다. `history/`에 쌓인 과거 `aggressive-strategist` 판단을 실제 가격 흐름과 비교해 적중률을 계산합니다.

```
accuracy-verification으로 삼성전자 과거 판단 정확도 검증해줘
```

해당 종목에 대한 기록이 `history/`에 없으면 "검증할 과거 기록이 없습니다"라고 보고합니다. 검증 결과는 `review/accuracy/종목명.md`에 저장됩니다(적중/부분/불일치 건수, `target_bias`, `stop_loss_bias`, "전략가에게 주는 교훈").

**피드백 루프**: `aggressive-strategist`는 판단 전에 `review/accuracy/종목명.md`와 다른 종목의 검증 결과를 읽고, 출력의 "과거 판단 피드백 반영" 섹션에 무엇을 보정했는지 적습니다. 피드백은 목표·손절·타이밍을 보정하는 데만 쓰고 판정 방향을 뒤집는 근거로는 쓰지 않으며, 검증 건수가 3건 미만이면 보정 폭을 작게 합니다. `target_return_pct_max`가 있는 기록은 하한 도달("목표 도달")과 상한 도달("목표 상단 도달")을 구분해 보고하고, frontmatter에 없는 필드는 `unknown`으로 간주합니다.

### 4-1. 전체 평가 (`/review`)

기록이 한 달쯤 쌓이면 실행합니다. 기록이 있는 모든 종목을 `accuracy-verification`으로 **병렬** 검증한 뒤, 판정별·전문가 신호별 적중률을 집계합니다.

```
/review                         → 전체 기간
/review 2026-11                 → 2026년 11월 기록만 집계
/review 2026-11-01~2026-11-30   → 구간 지정
```

- 종목별 검증 결과는 범위와 상관없이 **전체 이력**으로 `review/accuracy/종목명.md`에 갱신됩니다(전략가 피드백용).
- 적중률은 LLM이 세지 않고 `.claude/scripts/review_aggregate.py`가 `history/` frontmatter와 `review/accuracy/`의 건별 결과 표를 조인해 계산합니다. 집계 항목: 판정별, 종목별, 다섯 전문가 신호별 적중률과 평균 수익률, 목표 도달률, 목표 대비 실제 최대수익 차이, 손절 터치율.
- 결과는 `review/review(검증일).md`에 저장되며 "전략가에게 주는 전체 교훈"이 포함됩니다. `aggressive-strategist`는 판단 전에 가장 최근 파일을 읽습니다.
- 채점 대상이 10건 미만이면 모든 해석에 "표본 부족, 잠정"이 붙습니다. 분석일로부터 2주가 안 된 기록은 "검증 보류"로 집계에서 빠집니다.
- 가격 데이터는 `accuracy-verification`이 `naverstock-web-api` 스킬로 일봉을 직접 받아 계산합니다(실패 시에만 웹 검색).

### 4-2. 모의 투자 (`/portfolio`, `/buy`, `/sell`)

계좌가 두 개 있습니다. 실제 주문 기능은 없고, 시세 조회(읽기 전용)만 합니다.

| 계좌 | 누가 매매하나 | 방식 |
|---|---|---|
| **A. 에이전트(you)** | `aggressive-strategist`의 실행 계획 | `history/` 기록의 구조화 실행 계획을 일봉에 대입해 스크립트가 규칙대로 체결·청산. 매번 기록 전체로부터 재계산 |
| **B. 나(me)** | 사용자 | `/buy`, `/sell`로 입력한 매매를 현재가(KRX `nowPrice`)로 `portfolio/me/ledger.json`에 기록 |

```
/portfolio all        → A + B + 비교
/portfolio me         → 내 계좌만
/portfolio you        → 에이전트 계좌만
/buy 삼성전자 10주     /buy 고영 100만원     /buy 005930 5
/sell 삼성전자 5주     /sell 고영 전량
```

- **보고 항목**: 평가금액, 총수익률, 실현손익, 승률, 최대낙폭(MDD), 같은 기간 KOSPI 수익률과 초과수익, 보유 종목, 거래 내역
- **설정** (`.claude/scripts/paper_trade_config.json`): 초기 자금 각 1,000만 원, 매수·매도 수수료 0.015%, 매도 세금 0.20%(실제 세율에 맞게 조정), 에이전트 비중은 적극 매수 20% 1회, 분할 매수 10%씩 2회(2차는 `entry_price_2`가 있을 때만), 비중 축소 시 보유분 50% 매도, 진입 조건 유효기간 10거래일
- **A의 체결 규칙**
  - 진입: 즉시=다음 거래일 시가 / 지정가=저가가 닿으면 min(시가, 지정가) / 돌파=고가가 닿으면 max(시가, 돌파가). 분석일 당일 봉은 쓰지 않습니다(미래 데이터 방지).
  - 청산: 시가가 이미 손절가 아래면 시가에 손절, 저가가 손절가에 닿으면 손절가에 손절, 목표가도 같은 방식. **같은 봉에서 손절·목표가 모두 닿으면 손절**로 처리하고, 매수 당일에는 손절만 판정합니다.
  - 보유 중 새 기록: 매수 계열·관망이면 손절가·목표가를 새 값으로 교체(추가 매수 없음), 비중 축소면 다음 거래일 시가에 절반 매도, 매도면 전량 매도. 새 기록은 같은 종목의 미체결 주문을 대체합니다.
  - 구조화 실행 계획이 없는 2026-11-08 이전 기록은 "다음 거래일 시가 즉시 매수 + 기준가 대비 목표/손절 %"로 추정하고 `[추정 계획]`으로 표시합니다.
- **구조화 실행 계획**: `aggressive-strategist`가 출력 끝에 `entry_type`(즉시/지정가/돌파/없음), `entry_price`, `entry_price_2`, `entry_valid_days`, `stop_price`, `target_price` 블록을 내고, `history-writer`가 frontmatter에 옮깁니다. 2026-11-09 이후 기록은 검증 hook이 이 필드들을 필수로 검사합니다(매수 판정이면 손절가·목표가 숫자 필수, 손절가 < 진입가 < 목표가).
- **가격 캐시 주의**: 네이버 일봉 API는 약 1개월치만 주므로 `portfolio/prices/`에 누적합니다. `/analyze`·`/portfolio`·`/buy`·`/sell` 중 하나를 **한 달에 한 번 이상** 실행해야 공백이 생기지 않습니다. 공백 구간은 주봉으로 근사하고 거래 내역에 `⚠주봉근사`로 표시합니다. KOSPI는 최근 약 120거래일까지 조회됩니다.
- B의 체결가는 조회 시점의 현재가입니다. 장 마감 중이면 마지막 체결가로 기록하고 그 사실을 알려 줍니다.

### 5. 특정 시점/기간을 지정하고 싶을 때

각 에이전트는 "최근 3년", "최근 1개월" 같은 상대 기준으로 동작하므로, 특정 주차 전망이 필요하면 기준일을 명시하면 더 정확합니다.

```
2026년 11월 둘째주 SK하이닉스 전망 분석해줘
```

## 참고 / 주의사항

- **새 세션에서만 이름으로 직접 호출 가능(커맨드 포함)**: `.claude/agents/*.md`와 `.claude/commands/*.md` 파일은 세션 시작 시점에 로드됩니다. 에이전트를 추가/수정한 **같은 세션 안**에서는 `financial-analyst` 같은 이름으로 바로 호출하면 "Agent type not found" 오류가 날 수 있습니다. 이 경우 Claude Code를 재시작(새 세션 시작)하면 정상적으로 이름 호출이 됩니다.
- 모든 에이전트는 **투자 책임을 대신하지 않습니다.** `aggressive-strategist`의 결론은 공격적 성향을 가정한 하나의 관점일 뿐이며, 실제 투자 판단과 책임은 사용자 본인에게 있습니다.
- 재무/뉴스/산업 데이터는 웹 검색 시점의 정보에 의존하므로, 분석 결과에는 데이터 기준일(언제 기준 수치인지)이 함께 표시됩니다.
- `history-writer`는 `aggressive-strategist`의 출력을 그대로 보존해서 기록할 뿐, 내용을 평가하거나 수정하지 않습니다. 같은 종목·같은 날짜 기록이 이미 있으면 덮어쓰지 않고 먼저 확인을 요청합니다.
- `create-report`는 PDF 변환 도구(pandoc, wkhtmltopdf, Edge/Chrome, weasyprint 중 하나)가 시스템에 있어야 실제 PDF를 만들 수 있습니다. 아무것도 없으면 HTML 파일만 생성되고 PDF 변환은 실패로 보고됩니다.
  - Windows에서는 기본 설치된 **Microsoft Edge** 헤드리스 모드(`--headless --print-to-pdf`)로 별도 설치 없이 변환할 수 있습니다. Git Bash의 유닉스 스타일 경로(`/c/...`)를 그대로 `file://` URL에 넣으면 `ERR_FILE_NOT_FOUND`로 실패하므로 `cygpath -w`로 Windows 경로로 바꿔 넘겨야 합니다.
  - 나눔고딕 폰트(`NanumGothic.ttf`, `NanumGothicBold.ttf`, `NanumGothicExtraBold.ttf`)는 `./report/fonts/`에 포함되어 있어 정상적으로 임베드됩니다.
- `accuracy-verification`은 과거 기록과 실제 가격을 비교하는 **사후 검증**만 수행하며, 새로운 매수/매도 의견을 내지 않습니다.

## 변경 이력

- **2026-11-09 (8)**
  - 모의 투자 추가: `/portfolio all|me|you`, `/buy`, `/sell` 커맨드, `.claude/scripts/paper_trade.py` 엔진, `paper_trade_config.json` 설정
  - `aggressive-strategist`: 출력 끝에 "구조화 실행 계획" 블록(진입 방식·진입가·손절가·목표가) 추가. `history-writer`가 frontmatter에 옮기고, 검증 hook이 2026-11-09 이후 기록에 필수로 검사
  - `/analyze`: 전략가에게 기준가 후보를 함께 넘기고, 기록 후 가격 캐시 갱신 단계(5-1) 추가
  - `.gitignore`에 `portfolio/` 추가

- **2026-11-09 (7)**
  - `/review` 커맨드 추가(`.claude/commands/review.md`) + 집계 스크립트(`.claude/scripts/review_aggregate.py`)
  - 정확도 검증 결과 경로를 `history/accuracy/` → **`review/accuracy/`**로 변경(평가 산출물은 `review/`에 모음). `accuracy-verification`·`aggressive-strategist`·`/analyze` 경로 갱신
  - `accuracy-verification`: 건별 결과를 고정 열 표로 출력, Bash 권한 추가 후 `naverstock-web-api` 일봉으로 최고/최저/최종 수익률 계산
  - `aggressive-strategist`: 가장 최근 `review/review(*).md`의 전체 교훈도 판단 전에 읽도록 추가

- **2026-11-09 (6)**
  - PDF 보고서 생성 확인을 `history-writer`에서 `/analyze`로 이동. 마지막에 Y/N으로 묻고, `Y`면 `create-report`를 실행하며 `N`·빈 입력이면 생략

- **2026-11-09 (5)**
  - frontmatter 자동 검증 PostToolUse hook 추가(`.claude/settings.json`, `.claude/hooks/validate_history.py`). `history-writer`에 검증 실패 시 재저장 지침 추가
  - 피드백 루프: `accuracy-verification`에 Write 권한을 주고 결과를 `review/accuracy/종목명.md`에 저장하게 함. `aggressive-strategist`가 판단 전에 이를 읽고 "과거 판단 피드백 반영" 섹션을 출력하도록 수정. `/analyze`에 전달 지침과 검증 실행 제안을 추가
  - 기존 기록 3건에 `technical_signal: unknown` 추가(technical-analyst 도입 전 기록)

- **2026-11-09 (4)**
  - `naverstock-web-api` 스킬 설치(`.claude/skills/naverstock-web-api/`, MIT 라이선스, dd3ok/naverstock-api-skill) — `technical-analyst`가 WebSearch 추측 대신 실제 네이버증권 일봉/주봉 OHLCV·52주 고저가·PER/PBR 데이터를 직접 조회하도록 연결. 설치 전 실제 라이브 호출(삼성전자 005930)로 데이터 정합성과 `py`(Python 3.14) 실행 경로를 검증함
  - `technical-analyst`: tools에 `Bash` 추가, 데이터 소스 섹션 신설(종목코드 조회 → 스냅샷 → 월봉/연봉 OHLCV 순서로 스킬 사용)
- **2026-11-09 (3)**
  - PDF 보고서 저장 경로를 `history/reports/` → **`./report/`**로 변경
  - 나눔고딕 폰트 파일(`NanumGothic.ttf`, `NanumGothicBold.ttf`, `NanumGothicExtraBold.ttf`)이 `./report/fonts/`에 준비됨을 확인 — `create-report`가 이 경로를 1순위로 탐색하도록 수정
- **2026-11-09 (2)**
  - 환경 점검: Edge 헤드리스 PDF 변환 실제 테스트로 동작 확인(`C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe`, 버전 157.x). `pandoc`·`wkhtmltopdf`·`python`은 미설치, 나눔고딕 폰트도 시스템/`reference/fonts/` 어디에도 없음(현재는 맑은 고딕으로 대체됨)을 확인하고 `create-report.md`에 Edge 경로·`file://` 경로 변환 함정(유닉스 경로 그대로 넣으면 `ERR_FILE_NOT_FOUND`)을 구체적으로 반영
- **2026-11-09 (1)**
  - `create-report` 신규 추가 — 날짜를 지정하면 `history/`의 해당 날짜 기록들을 모아 `history/reports/report(날짜).pdf`로 생성. 한글 기본 폰트는 나눔고딕(NanumGothic), PDF 변환은 pandoc/wkhtmltopdf/Edge·Chrome 헤드리스/weasyprint 순으로 가용 도구 탐색
  - `history-writer`: 기록 저장 후 매번 "PDF 보고서를 생성할까요?"라고 묻고 `create-report` 호출을 유도하도록 수정 (직접 PDF를 생성하지는 않음)
- **2026-11-08 (2)**
  - `technical-analyst` 신규 추가 — `reference/`의 차트 패턴 교육 자료(신고가 함정, 쌍봉, 이동평균선 속임수, 상승/하락 추세전환) 검토 후 판단 틀로 반영
  - `aggressive-strategist`: 입력을 "네 전문가"→"다섯 전문가"로 확장, 기술적 분석가의 하락추세전환/속임수 신호는 진입 타이밍을 늦추는 근거로, 상승추세전환(양봉 확인) 신호는 매수를 뒷받침하는 근거로 취급하도록 지침 추가
  - `history-writer`·`/analyze`: 다섯 전문가 체제로 갱신, frontmatter에 `technical_signal` 필드 추가
- **2026-11-08 (1)**
  - `/analyze` 슬래시 커맨드 추가 (`.claude/commands/analyze.md`)
  - `history-writer`: 숫자 필드 규칙 명시, 목표 수익률 범위용 `target_return_pct_max` 필드 추가, `geopolitical_risk` 필수 기록
  - `accuracy-verification`: 누락 필드는 `unknown` 처리, 범위 목표 수익률(예전 `"25~30"` 문자열 포함) 해석 규칙 추가
  - 기존 `history/` 기록 3건 보정: 지정학 분석가 도입 전 기록이라 `geopolitical_risk: unknown` 추가, 삼성전자 목표 수익률 `"25~30"` → `target_return_pct: 25` / `target_return_pct_max: 30`

## 라이선스

- 이 프로젝트의 코드와 문서: [MIT License](LICENSE)
- `.claude/skills/naverstock-web-api/`: [dd3ok/naverstock-api-skill](https://github.com/dd3ok/naverstock-api-skill), MIT License ([원본 LICENSE](.claude/skills/naverstock-web-api/LICENSE))
- `report/fonts/` 나눔고딕: © NAVER Corporation, SIL Open Font License 1.1 ([OFL.txt](report/fonts/OFL.txt))
