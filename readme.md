# 주식 분석 에이전트 (Claude Code)

Claude Code의 서브에이전트로 주식 분석 "팀"을 꾸려 본 개인 프로젝트임.

종목 이름 하나를 넣으면 재무·뉴스·산업·지정학/매크로·차트를 맡은 분석가 다섯 명이 동시에 조사함. 그 결과를 공격적 성향의 전략가 한 명이 모아서 최종 판단을 내림. 판단은 적극 매수부터 매도까지 다섯 단계이고, 목표 수익률·손절 라인·진입 타이밍이 함께 나옴.

판단을 내리고 끝내지 않는 데 신경을 썼음. 모든 판단은 기록으로 남기고, 시간이 지나면 실제 주가와 비교해 채점함. 채점 결과는 다음 판단에 다시 들어감. 모의 투자 계좌도 두 개 만들어서, AI 판단대로 사고판 계좌와 내가 직접 사고판 계좌의 수익률을 비교할 수 있게 했음.

화면 위주의 사용 안내는 [사용 가이드(guide.pdf)](guide.pdf)에 정리해 두었음.

> ⚠️ 분석 결과는 투자 권유가 아님. 실제 투자 판단과 책임은 각자에게 있음.

## 어떻게 동작하나

```
/analyze 삼성전자
   │
   ├─ financial-analyst     재무제표·밸류에이션 → A~D 등급
   ├─ news-analyst          최근 1개월 종목 뉴스 → 긍정/중립/부정
   ├─ industry-researcher   업종 동향·경쟁사·규제 → 업종 전망        (5명 병렬)
   ├─ geopolitical-analyst  전쟁·선거·환율·금리 → 간접 영향
   └─ technical-analyst     실제 일봉/주봉 차트 → 추세 신호
          │
          ▼
   aggressive-strategist   종합 판단 + 실행 계획 (진입가·손절가·목표가)
          │                  ↑ 과거 채점 결과(review/)를 읽고 보정
          ▼
   history-writer          history/종목명(날짜).md 로 기록 → 검증 hook이 형식 검사
          │
          ▼
   (선택) create-report     그날 기록을 모아 PDF 보고서
```

나중에 `/review`를 실행하면 `accuracy-verification`이 기록과 실제 주가를 비교하고, 스크립트가 적중률을 집계함. `/portfolio`는 같은 기록으로 모의 투자 수익률을 계산함.

## 설계하면서 정한 것들

- **분석가끼리 담당 범위가 겹치지 않게 했음.** 뉴스 분석가는 종목명이 직접 나오는 뉴스만, 산업 연구원은 업종에 직결된 정책·경쟁만 봄. 지정학 분석가는 "미국 중간선거"처럼 종목명이 나오지 않는 거시 이슈만 맡음. 같은 사건이 여러 번 반영되거나, 아무도 다루지 않는 빈틈이 생기지 않게 하려는 것.
- **차트는 추측하지 않고 실제 데이터로 봄.** `technical-analyst`는 웹 검색으로 가격을 짐작하지 않음. [naverstock-api-skill](https://github.com/dd3ok/naverstock-api-skill)(MIT)로 네이버증권의 일봉·주봉 데이터를 직접 받음. 판단 기준도 "신고가는 호재" 같은 통념 대신 쌍봉, 이동평균선 속임수, 추세전환 완성 여부 같은 구조로 잡았음. 외부 차트 교육 자료를 참고해 정리했고, 원 자료는 저작권 때문에 저장소에 넣지 않았음.
- **채점은 LLM이 아니라 스크립트가 함.** 적중률은 `review_aggregate.py`가 기록의 frontmatter와 건별 검증 결과를 조인해서 계산함. 숫자를 모델이 세게 두면 그럴듯하게 틀릴 수 있기 때문. 채점 대상이 10건 미만이면 결과에 "표본 부족, 잠정"을 붙이고, 분석한 지 2주가 안 된 기록은 채점에서 뺌.
- **피드백은 보정에만 씀.** 전략가는 과거 채점 결과를 보고 목표·손절·타이밍을 조정하지만, 판정 방향(매수↔매도)을 뒤집는 근거로는 쓰지 않음. 검증 건수가 3건 미만이면 보정 폭도 작게 함.
- **기록 형식은 hook으로 강제함.** 기록이 저장될 때마다 `validate_history.py`가 필수 필드, 허용 값, 숫자 형식, 손절가 < 진입가 < 목표가 관계를 검사함. 틀리면 에이전트에게 오류를 돌려줘서 스스로 고치게 함.
- **모의 투자는 미래 데이터를 쓰지 않음.** 분석일 당일 봉은 쓰지 않고, 같은 봉에서 손절가와 목표가가 모두 닿으면 보수적으로 손절로 처리함.

## 구성

| 에이전트 | 역할 |
|---|---|
| `financial-analyst` | 매출 추이, 영업이익률·순이익률, PER·PBR·ROE, 부채비율·유동비율 → 재무 건전성 A~D |
| `news-analyst` | 최근 1개월 **종목 직접 뉴스**를 호재/악재로 분류 → 시장 심리 |
| `industry-researcher` | **업종에 직결된** 글로벌 동향, 경쟁사 실적, 정책·규제 → 업종 전망 |
| `geopolitical-analyst` | 전쟁, 선거, 환율, 금리, 원자재, 통상 갈등 등 **종목명이 안 나오는 거시 이슈**의 간접 영향 |
| `technical-analyst` | 가격·거래량·이동평균선 구조만 보고 신고가 함정, 쌍봉, 속임수, 추세전환 판정 |
| `aggressive-strategist` | 다섯 분석을 종합해 최종 판단 + 목표 수익률·손절 라인·진입 타이밍 + 구조화 실행 계획 |
| `history-writer` | 전략가의 판단을 내용 그대로 `history/종목명(날짜).md`에 기록 |
| `create-report` | 특정 날짜의 기록을 모아 `report/report(날짜).pdf` 생성 (나눔고딕) |
| `accuracy-verification` | 과거 판단을 실제 가격과 비교해 `review/accuracy/종목명.md`에 저장 |

| 커맨드 | 하는 일 |
|---|---|
| `/analyze 종목명 [기준일]` | 위 파이프라인 전체 실행 (마지막에 PDF 보고서 생성 여부를 Y/N으로 물음) |
| `/review [기간]` | 기록이 있는 전 종목을 병렬 검증하고 판정별·전문가 신호별 적중률 집계 |
| `/portfolio all\|me\|you` | 모의 투자 현황 (AI 계좌 / 내 계좌 / 비교) |
| `/buy`, `/sell` | 내 모의 계좌에 매수·매도 기록 |

```
Stock-Analysis/
├─ .claude/
│  ├─ agents/       # 서브에이전트 9개
│  ├─ commands/     # analyze, review, portfolio, buy, sell
│  ├─ scripts/      # review_aggregate.py(적중률 집계), paper_trade.py(모의 투자 엔진), paper_trade_config.json
│  ├─ hooks/        # validate_history.py (기록 형식 검사)
│  ├─ settings.json # hook 등록
│  └─ skills/naverstock-web-api/  # 네이버증권 읽기 전용 API 스킬
├─ history/         # 판단 기록           ┐
├─ review/          # 채점 결과           │ 실행 결과는 각자 PC에만 쌓이고
├─ portfolio/       # 모의 투자 장부·캐시  │ git에는 올리지 않음
├─ report/          # PDF 보고서          ┘ (report/fonts/ 의 나눔고딕만 포함)
├─ docs/guide.html  # guide.pdf 원본
└─ guide.pdf
```

## 직접 써 보려면

필요한 것은 Claude Code(본인 계정으로 로그인)와 **Python 3.14**뿐임. 스크립트는 표준 라이브러리만 써서 따로 설치할 패키지가 없고, API 키도 필요 없음.

```bash
git clone https://github.com/hyunw0517/Stock-Analysis.git
```

Claude Code에서 이 폴더를 열고 `/analyze 삼성전자`를 실행하면 됨. 사용량은 각자의 Claude 요금제에서 차감되고, Pro 요금제라면 하루 1~3종목 정도가 적당함.

**Python 실행 명령**: Windows에서 써서 모든 스크립트를 `py`(Python Launcher)로 부름. hook은 셸을 거치지 않는 exec 형식(`command` + `args`)으로 등록해 두어서, Windows라면 PowerShell이든 Git Bash든 상관없음. macOS/Linux에는 `py`가 없으니 링크를 하나 만들면 됨.

```bash
mkdir -p ~/.local/bin && ln -s "$(command -v python3)" ~/.local/bin/py   # ~/.local/bin 이 PATH에 있어야 함
py --version   # Python 3.14.x
```

**PDF 보고서**: `create-report`는 pandoc → wkhtmltopdf → Edge/Chrome 헤드리스 → weasyprint 순서로 있는 도구를 씀. Windows는 기본 설치된 Edge로 충분함. 아무 도구도 없으면 HTML만 남김.

## 사용법

### 종목 분석

```
/analyze 삼성전자
/analyze SK하이닉스 2026년 11월 둘째주 기준
```

기준일 확정 → 다섯 분석가 병렬 조사 → 종합 판단 → 기준가 확정 → 기록 → 요약 → PDF 여부(Y/N) 순서로 진행함. 에이전트들이 "최근 1개월" 같은 상대 기준으로 움직여서, 특정 시점의 전망이 필요하면 기준일을 붙이는 편이 정확함.

전문가 한 명만 부를 수도 있음.

```
financial-analyst로 삼성전자 재무 분석해줘
technical-analyst로 LS ELECTRIC 차트 흐름 봐줘
create-report로 2026-11-09 기록 PDF 보고서 만들어줘
```

### 채점 (`/review`)

기록이 한 달쯤 쌓이면 돌림.

```
/review                         # 전체 기간
/review 2026-11                 # 11월 기록만
/review 2026-11-01~2026-11-30   # 구간 지정
```

종목별 검증 결과는 `review/accuracy/종목명.md`에 쌓임. 적중/부분/불일치 건수, 목표·손절이 얼마나 빗나갔는지(`target_bias`, `stop_loss_bias`), "전략가에게 주는 교훈"이 들어감. 전체 평가는 `review/review(날짜).md`에 저장됨. 판정별, 종목별, 전문가 신호별 적중률과 평균 수익률, 목표 도달률, 손절 터치율을 집계함. 전략가는 다음 분석 때 이 두 파일을 읽음. 종목 하나만 볼 때는 `accuracy-verification으로 삼성전자 과거 판단 정확도 검증해줘`처럼 부르면 됨.

### 모의 투자 (`/portfolio`, `/buy`, `/sell`)

계좌가 두 개임. 실제 주문 기능은 없고 시세만 조회함.

| 계좌 | 매매 주체 | 방식 |
|---|---|---|
| **A. 에이전트 (you)** | 전략가의 실행 계획 | `history/`의 실행 계획을 일봉에 대입해 스크립트가 체결·청산. 매번 기록 전체로 다시 계산 |
| **B. 나 (me)** | 나 | `/buy`, `/sell`로 입력한 매매를 현재가로 `portfolio/me/ledger.json`에 기록. 장 마감 중이면 마지막 체결가 |

```
/portfolio all      /portfolio me      /portfolio you
/buy 삼성전자 10주   /buy 고영 100만원   /buy 005930 5   /buy LS ELECTRIC 20주 114,950원
/sell 삼성전자 5주   /sell 고영 전량
```

현황에는 평가금액, 총수익률, 실현손익, 승률, 최대낙폭(MDD), 같은 기간 KOSPI 대비 초과수익, 보유 종목, 거래 내역이 나옴.

<details>
<summary>A 계좌의 체결 규칙과 설정</summary>

- **설정** (`.claude/scripts/paper_trade_config.json`): 초기 자금 각 1,000만 원, 수수료 0.015%, 매도세 0.20%. 비중은 적극 매수 20% 1회, 분할 매수 10%씩 2회(2차는 `entry_price_2`가 있을 때만), 비중 축소 시 보유분 50% 매도. 진입 조건 유효기간은 10거래일
- **진입**: 즉시 = 다음 거래일 시가 / 지정가 = 저가가 닿으면 min(시가, 지정가) / 돌파 = 고가가 닿으면 max(시가, 돌파가). 분석일 당일 봉은 쓰지 않음
- **청산**: 시가가 이미 손절가 아래면 시가에, 저가가 손절가에 닿으면 손절가에 손절. 목표가도 같은 방식. 같은 봉에서 둘 다 닿으면 손절로 처리하고, 매수 당일에는 손절만 판정
- **보유 중 새 기록**: 매수 계열·관망이면 손절가·목표가만 교체(추가 매수 없음), 비중 축소면 다음 거래일 시가에 절반, 매도면 전량. 새 기록은 같은 종목의 미체결 주문을 대체
- **실행 계획이 없는 2026-11-08 이전 기록**은 "다음 거래일 시가 즉시 매수 + 기준가 대비 목표/손절 %"로 추정하고 `[추정 계획]`으로 표시
- **가격 캐시**: 네이버 일봉 API가 약 1개월치만 줘서 `portfolio/prices/`에 누적함. `/analyze`·`/portfolio`·`/buy`·`/sell` 중 하나를 한 달에 한 번 이상 돌려야 빈 구간이 안 생김. 빈 구간은 주봉으로 근사하고 `⚠주봉근사`로 표시함.

</details>

<details>
<summary>기록 파일(frontmatter) 형식</summary>

`history/종목명(YYYY-MM-DD).md` 맨 위에 YAML frontmatter가 들어가고, 채점과 모의 투자가 이 값을 기계적으로 읽음.

| 필드 | 형식 |
|---|---|
| `stock`, `ticker` | 문자열 (종목코드를 모르면 `unknown`) |
| `analysis_date` | `YYYY-MM-DD` |
| `reference_price` | 숫자(원), 분석 시점 기준가 |
| `verdict` | 적극 매수 / 분할 매수 / 관망 / 비중 축소 / 매도 |
| `target_return_pct`, `target_return_pct_max` | 숫자(%). 범위면 하한/상한, 예: "25~30%" → `25`, `30` |
| `stop_loss_pct` | 숫자(%), 예: `-15` |
| `financial_grade` | A / B / C / D / unknown |
| `news_sentiment`, `industry_outlook`, `geopolitical_risk` | 긍정 / 중립 / 부정 / unknown |
| `technical_signal` | 상승추세전환 / 하락추세전환 / 상승추세유지 / 추세전환진행중 / 횡보 / unknown |
| `entry_type`, `entry_price`, `entry_price_2`, `entry_valid_days`, `stop_price`, `target_price` | 구조화 실행 계획 (2026-11-09 이후 기록은 필수) |

숫자 필드에는 따옴표, `%`, `원`, `~`를 넣지 않음. 직접 점검하려면 `py .claude/hooks/validate_history.py history/*.md`를 실행함.

</details>

## 한계

- 주가는 네이버증권의 **비공식** 공개 API로 받음. 사이트가 바뀌면 조회가 안 될 수 있음. 로그인·계좌·주문 관련 엔드포인트는 스킬 코드에서 막혀 있음.
- 재무·뉴스·산업 정보는 웹 검색 시점에 의존함. 그래서 결과마다 데이터 기준일을 함께 적게 했음.
- 전략가는 일부러 "공격적" 성향으로 만들었음. 결론은 그 관점에서 본 하나의 의견임.
- 에이전트나 커맨드 파일을 고쳤다면 Claude Code를 새 세션으로 다시 열어야 반영됨. 같은 세션에서는 "Agent type not found"가 날 수 있음.

## 변경 이력

- **2026-12-21** — 공개 저장소로 정리. MIT 라이선스·폰트 OFL 고지 추가, 설치 안내 정리(Python 3.14, macOS/Linux `py` 링크), 검증 hook을 셸과 무관한 exec 형식으로 변경, 사용 가이드 갱신 및 원본(`docs/guide.html`) 추가
- **2026-11-09** — 모의 투자(`/portfolio`, `/buy`, `/sell`)와 구조화 실행 계획 추가. `/review`와 집계 스크립트 추가, 채점 결과를 `review/`로 분리. 채점 → 전략가 피드백 루프, 기록 검증 hook, `/analyze`의 PDF Y/N 확인, `naverstock-web-api` 스킬 연동, `create-report` 추가
- **2026-11-08** — `/analyze` 커맨드와 `technical-analyst` 추가로 다섯 분석가 체제 완성, 기록 숫자 필드 규칙 정리

## 라이선스

- 이 프로젝트의 코드와 문서: [MIT License](LICENSE)
- `.claude/skills/naverstock-web-api/`: [dd3ok/naverstock-api-skill](https://github.com/dd3ok/naverstock-api-skill), MIT License ([원본 LICENSE](.claude/skills/naverstock-web-api/LICENSE))
- `report/fonts/` 나눔고딕: © NAVER Corporation, SIL Open Font License 1.1 ([OFL.txt](report/fonts/OFL.txt))
