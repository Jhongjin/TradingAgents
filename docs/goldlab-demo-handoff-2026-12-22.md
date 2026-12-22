# 골드랩 AI 모의투자 — 인수인계 (2026-12-22, Opus 5.5 세션 → Opus 5.6 세션)

이 문서 하나로 이어받을 수 있게 썼다. 먼저 이것을 읽고, 이어서 아래 "먼저 읽을 것"을 읽는다.

## 먼저 읽을 것
- `D:\Codex\TradingAgents\.claude\skills\goldlab-demo-knowledge\SKILL.md` — 엔진·위키·연구·게이트 구조
- `D:\Codex\TradingAgents\logs\demo-trader\wiki\stats\experiments.md` — 이미 시험하고 기각한 것(같은 실험 반복 금지)
- 메모리: `goldlab-ai-demo-trader-laya`, `goldlab-triage-user-materials`, `goldlab-live-and-opinion`

## 지금 상태 (12-22 13:10 KST)
- 저장소 `D:\Codex\TradingAgents`, 브랜치 `codex/kr-market`. 커밋마다 `git push origin codex/kr-market` 와 `git push origin codex/kr-market:main` 둘 다. 최신 c9f29f3.
- 엔진 2개 실행 중(감시 루프 `automation\goldlab_demo_trader_loop.py`가 띄움, 심볼당 pythonw 2개가 정상):
  - XAUUSD 0.01랏(1R ≈ $5~12), 데이터 `logs\demo-trader`, 로그 `logs\goldlab-demo-trader.log`
  - NAS100 0.10랏(12-22 사용자 요청으로 금과 같은 위험 수준, 전용 상한 max_lots 0.10), 데이터 `logs\demo-trader-nas100`, 로그 `logs\goldlab-demo-trader-nas100.log`
- 판단 Gemini(google:gemini-4-hydrogen, 모든 심볼 합쳐 하루 $2). 복기·위키 정리 claude-opus-5-6(12-22부터, 프로모션 크레딧, 하루 $8). 비용 장부는 하나: `logs\demo-trader\costs.jsonl`.
- Opus 5.6 가격은 아직 미확인 → `goldlab\opinion.py` 표에 (5, 25)$/M로 높게 추정해 둠. 공식 가격 확인되면 고친다.
- 잔고 1,045.14(12-22 12:17 기준). 금: 「하락 추세 EMA20 반등 숏」 7건 중 5승 2패(전부 이 셋업 — 하락장 편향, 연구상 아직 우연 가능). 나스닥: 2건 모두 −1R(0.01랏 시절).
- 리스크 규칙은 사용자 결정으로 **그대로**: 하루 손실 6번 상한, 거래 12번 상한. 하루 2% 정지·거래당 0.25%는 실계좌 전환 조건 후보로만 기록(experiments.md).

## 엔진 재시작 방법
- 새 코드를 올리려면 자식만 죽인다: `d.main\(\['run'` 이 들어간 pythonw를 `taskkill /F /PID`. 루프가 약 45초 안에 다시 띄운다. 루프만 죽이면 자식이 살아남는다.
- 죽인 뒤 반드시 프로세스를 다시 나열해 심볼당 엔진 1개(pythonw 2개)인지 확인. 포트 가드(심볼별 47830+crc32%150)가 쌍둥이를 막지만 확인은 한다.
- 시작 로그 줄 「엔진 시작 … 복기 … · N랏」으로 새 설정 확인.
- 테스트: `D:\Codex\TradingAgents\.codex-test-venv\Scripts\python.exe -m pytest -q -p no:cacheprovider`

## 지켜야 할 것 (사용자 규칙)
- 사용자에게는 **한국어로만**. 파일은 드라이브부터 전체 경로, 한 줄에 하나, 인라인 코드, 표 칸 안 금지.
- 주문 코드는 `goldlab\demo_trader.py`에만, 모의 계좌일 때만. 패널 EA에 주문 코드 금지. 실계좌(XM 경로) 주문 금지. 비밀번호 입력 금지(MT5 로그인은 사용자).
- 엔진 venv(`.codex-test-venv`, `.venv`)에 설치 금지. 실험은 `uv run --no-project --python 3.12 --with …` (UV_LINK_MODE=copy).
- GOLDLAB_CACHE_DIR를 빈 문자열로 두지 말 것. 외부 모델엔 집계만(계좌번호·로그인·서버명 금지), 계좌번호는 가려서 출력.
- 표시 규칙: 초록/「안전」 표시 금지(✕/△/–만), 사용자에게 매수·매도 지시 금지, 승률·누적 손익을 제목으로 내세우지 말고 거래별 R로.
- 회사망의 크립토 사이트 차단 우회 금지(브로커 MT5 데이터는 OK). MT5 강제 종료·재시작은 허용.
- 커밋 메시지 끝: `Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>` (본인 모델명으로)

## 사용자가 주는 자료 처리 (상설 위임)
- 도구·링크·전략 글을 받으면 묻지 않고: 검토 → 시험 가능한 것은 오프라인 시험(무작위/동전 기준선 대비, Welch + BH q, 앞/뒤 절반) → 반영 또는 폐기 → 한국어로 수치와 판정 보고 → experiments.md에 기록.
- 지금까지 기각: CatBoost, Kronos, 파비오 거래량 분포 3전략(위치만 시험 가능, 주문 흐름 데이터 없음), loupist, free-trading-apis(BTC 추가 때 Fear & Greed만 재검토), 0xNevsky Grok 봇, 0xKorens Polymarket, X 「GPT-6.3 Astra 트레이딩 에이전트 팀」(우리 구조와 중복).
- 미처리: kocer_eth X 글은 이미지뿐이라 못 읽음 — 사용자 스크린샷 오면 평가.

## 남은 일
1. 나스닥 0.1랏 첫 거래들과 Opus 5.6 첫 복기·위키 정리가 정상인지 확인(로그 `복기:`, `지식: 위키 갱신`, costs.jsonl의 model 칸).
2. 나스닥 일주일 관찰 — 같은 실수 반복 여부(복기 규칙이 실제로 판단에 반영되는지).
3. BTCUSD는 나스닥 결과를 보고 1~2주 뒤 추가 제안(GOLDLAB_DEMO_SYMBOLS에 추가, spread/ATR 9%, 주말 거래). 그때 Fear & Greed 재검토.
4. 사람용 웹페이지는 사용자가 요청할 때만.
5. 다음 실험 후보는 "새 모델"이 아니라 "새 정보": 경제 지표 일정, 금·나스닥 동조 여부 등.

## 추가 (12-22 13:40, Opus 5.6 세션)
- 바로잡음: 나스닥은 12-22 12:43까지 5건(4패 1승, 모두 0.01랏)이었다. 금 7건은 모두 숏이지만 「하락 추세 EMA20 반등 숏」은 5건(3승 2패)이다.
- 두 MT5 모두 접속 서버를 탐색할 때(약 6시간마다) 죽는다(0xc0000409, 12-02 이후 탐색 148회·크래시 151회, 근본 원인 미확인). 죽은 프로세스가 몇 시간 남아 있어 엔진은 새 봉과 청산을 못 보고, 실계좌 쪽 실시간 시세도 멈춘다(12-21 11:01~12-22 13:32).
- 대책: `automation\goldlab_mt5_watchdog.py`(포트 47818, 시작프로그램 "AgentTrust goldlab mt5 watchdog.lnk"). 크래시 기록이 있고 외부 연결이 0인 터미널만 끈다. 다시 켜는 것은 기존 루프가 한다. 로그 `logs\goldlab-mt5-watchdog.log`, 상태만 보기 `--check`.
