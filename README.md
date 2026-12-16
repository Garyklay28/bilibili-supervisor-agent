# bilibili-supervisor-agent

게임 영상 크리에이터 원스톱 인스피레이션 플랫폼 — **빌리빌리 서브 슈퍼바이저** (Proof of Concept)

- 기획안(Figma): 08장 빌리빌리 모드 *"이벤트 중심 + 커뮤니티 반응"*, 12장 「에이전트 6개 구조도」, 13장 「데이터베이스 설계」
- 담당: 곽우화 (빌리빌리 파트 전체) · 팀 저장소: [game-inspiration-platform](https://github.com/Garyklay28/game-inspiration-platform)
- 언어: Python 3.10+ (3.12 로 확인) / Claude API (Anthropic 공식 Python SDK, tool use 루프 직접 구현, 모델 `claude-sonnet-5-5`) / 5 기획안 구간만 LangGraph

## 구조: 수직(계층형 Supervisor) + 에이전트 6개 + 사람 승인 + 영상 해부 + 장기 기억 + 자동 영상 3

```
팀 총괄 슈퍼바이저 ──BiliTask──▶ 빌리빌리 서브 슈퍼바이저 (Claude)
                  ◀─BiliReport──      │ delegate (에이전트끼리는 직접 대화하지 않음)
                                       ├─▶ 1 수집        collector    Aside CSV 1순위 · 공개 API 대체
                                       ├─▶ 2 정규화      normalizer   별칭 통일(제목+화제 태그) · 별칭 후보 제안
                                       ├─▶ 3 점수화      scorer       Score_bili (코드만, LLM 없음)
                                       ├─▶ 4 분석        analyst      이벤트·핫키워드·반응률·길이·제목·해외 트렌드 카드
                                       ├─▶ 5 기획안      planner      资料(웹 검색·원문 대조) → 작성 ⇄ 硬标准(코드) ⇄ 评审 반복 → 사람 (LangGraph)
                                       ├─▶ 6 성과 기록   performance  업로드 성과 해석 · 가중치 보정안(적용은 사람)
                                       ├─▶ 7 사람 승인   human_review 주제 확인(게임을 안 골랐을 때만) · 기획안 승인, LLM 없음 · n8n
                                       └─▶ 8 영상 해부   dissector    고른 게임의 최근 인기 영상 실시간 수집 → 해부 → 做法手册 (5 앞)
                              공유 작업 공간 ──▶ 팀 공용 DB (13장 테이블, platform='bilibili')
                              장기 기억 data/wiki ◀─ 8 做法 共性 · 5 게임 사실 · 7 打回 의견→编辑规范 · 6 复盘经验 ─▶ 5 기획안
                              자동 영상 (승인된 分镜 → MP4) ─▶ 9 소재 · 10 연출 · 11 녹화 (AI 음성·렌더는 이 컴퓨터, 무료)
웹사이트(Supabase) ──작업──▶ site-worker 가 같은 슈퍼바이저를 실행 · 7 사람 승인은 사이트 화면 (아래 「웹사이트 작업자」)
```

수직 구조를 고른 이유(수평 구조와 비교), 에이전트별 코드·프롬프트·도구·DB 대응표, Aside 데이터 흐름, 가드레일은
**[docs/architecture.md](docs/architecture.md)** 에 있습니다. 시스템 프롬프트: **[bili_agent/prompts/](bili_agent/prompts/)** (20개, 한국어).

| 단계 | 코드 | 프롬프트 |
|---|---|---|
| 슈퍼바이저 | `bili_agent/agents/supervisor.py` | `supervisor.md` |
| 1 수집 | `bili_agent/agents/workers/w1_collector.py` | `w1_collector.md` |
| 2 정규화 | `w2_normalizer.py` | `w2_normalizer.md` |
| 3 점수화 | `w3_scorer.py` | — (코드만) |
| 4 분석 | `w4_analyst.py` | `w4_analyst.md` |
| 5 기획안 | `w5_planner.py`, `w5_researcher.py`, `w5_evaluator.py`, `agents/plan_graph.py`, `tools/plan_standards.py` | `w5_researcher.md`, `w5_researcher_topic.md`(방향이 있을 때), `w5_plan_writer.md`, `w5_plan_evaluator.md`, `w5_storyboard.md` |
| 6 성과 기록 | `w6_performance.py` | `w6_performance.md` |
| 7 사람 승인 | `w7_human_review.py`, `tools/review_client.py`, [`n8n/`](n8n/) | `w7_editorial.md` (승인은 LLM 없음, 판정 뒤 의견 정리만) |
| 8 영상 해부 | `w8_dissector.py`, `tools/aside_live.py`, `tools/live_crawl.py`, `tools/playbook.py` | `w8_dissector.md`, `w8_playbook.md` |
| 장기 기억 | `tools/wiki.py`, `tools/wiki_review.py`, `tools/wiki_lint.py`, [`data/wiki/`](data/wiki/) | — (쌓기·검사는 코드) |
| 9 소재 (자동 영상) | `w9_material.py`, `tools/web_images.py` | `w9_scout.md`, `w9_picker.md` |
| 10 연출 (자동 영상) | `w10_director.py`, `tools/film_page.py`, `tools/film_voice.py`, `film_maker.py` | `w10_director.md` |
| 11 녹화 (자동 영상) | `w11_clips.py`, `tools/clip_source.py` | `w11_scout.md`, `w11_viewer.md`, `w11_finder.md`, `w11_judge.md` |

## 데이터: Aside 브라우저

빌리빌리 랭킹·영상 상세 API 는 일반 요청에 봇 차단(-352/412)이 걸립니다. 그래서 **Aside 브라우저**에서 매일 도는 크롤러의 결과를 수집 에이전트가 1순위로 읽습니다.

**자동 (권장)** — `.env` 의 `BILI_ASIDE_SOURCE_DIR` 에 Aside 크롤러의 output 폴더를 적으면, 실행할 때마다 가장 최근 `bilibili_YYYY-MM-DD.json` 을 그 자리에서 읽습니다. 파일을 옮기지 않아도 됩니다. 깨졌거나 비어 있는 파일은 건너뛰고 전날 파일을 씁니다.

**수동 (CSV)**

1. Aside 에서 빌리빌리를 열고 영상(반응률·제목·길이·태그), 핫키워드, 공식 활동, (업로드 후) 성과를 CSV 로 내보낸다.
2. 파일을 `data/aside/` 에 둔다: `*videos*.csv`, `*hot_keyword*.csv`, `*event*.csv`, `*performance*.csv`
3. 실행하면 48시간 이내 파일은 그대로 쓰고, 없거나 오래됐으면 공개 API(종합 인기·핫서치)로 대체한다.

열 이름은 영어·한국어·중국어 모두 인식하고, 인코딩(UTF-8/GB18030/CP949)도 자동 판별합니다.

## 실행

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env        # ANTHROPIC_API_KEY 입력
```

프로젝트가 iCloud 로 동기화되는 폴더(데스크탑 등)에 있으면 가상환경은 그 밖에 만들고 `.venv` 를 링크로 두세요(`python3.12 -m venv ~/.venvs/bili && ln -s ~/.venvs/bili .venv`). iCloud 가 환경 파일을 옮기거나 비웁니다.

```bash
python main.py --intent trend_scan --dry-run                      # LLM 없이 1~4단계 데이터 파이프라인 (무료)
python main.py --intent game_deep_dive --game 英雄联盟 --db-export  # 6단계 에이전트 실행 + 팀 DB 행 저장
python main.py --intent title_check --title "BLG夺冠了！S16决赛全程回顾"
python main.py --intent event_watch
python main.py register-upload --bvid BV1xx --report outputs/report_x.json   # 올린 영상을 기획안과 연결
python main.py --intent performance_review                        # 6 성과 기록
python -m pytest -q                                               # 오프라인 테스트 (가짜 LLM)
```

### 게임 고르기 → 실시간 수집 → 做法手册

```bash
python main.py live                          # 오늘 나온 게임에서 고르거나 직접 입력 → 최근 인기 영상 수집·거르기 (무료)
python main.py live --list                   # 고를 수 있는 게임 목록 JSON
python main.py live --game 原神 --dissect    # + 영상 8개 해부, outputs/playbook_*.md (Claude 비용 발생)
```

- 사용자에게 보여 줄 것은 `*_summary.md` (한 화면: 숫자 3개 · 做法 최대 4개 · 참고 영상 3개, 코드가 고름). 전체 `playbook_*.md` 는 기획안 작성과 근거 확인용입니다.
- Aside 앱이 켜져 있고 그 안에서 빌리빌리에 로그인돼 있어야 자막을 읽습니다. 같은 게임은 6시간 동안 다시 검색하지 않습니다.
- 영상 페이지를 실제로 여는 것이라 **로그인한 계정의 시청 기록에 남습니다**.
- `.env` 의 `BILI_LIVE_DISSECT=1` 이면 기획안을 쓰기 전에 슈퍼바이저가 이 단계를 자동으로 합니다(기본 꺼짐). 자세한 내용: [docs/architecture.md](docs/architecture.md) 2-2.

### 사람 승인 (n8n)

```bash
bash n8n/setup_local.sh      # 로컬 n8n(~/n8n, Docker)에 워크플로 2개를 넣고 켠다. 비밀값은 .env 에 자동 생성
python main.py --intent trend_scan                                # 주제 확인·기획안 승인 때 콘솔에 양식 주소가 나온다
python main.py resume --checkpoint outputs/pending/<run_id>.json  # 답이 늦어 멈춘 실행을 이어서
```

`.env` 의 `BILI_HUMAN_REVIEW=0` 이면 꺼진다(기존 6개 에이전트 흐름). 자세한 내용: [docs/architecture.md](docs/architecture.md) 2-1.

### 웹사이트 작업자 (B站 사이트)

사이트(`game-inspiration-platform/bilibili/web`)에서 창작자가 만든 작업을 이 컴퓨터가 가져와 실행한다. 승인은 n8n 대신 사이트 화면에서 받는다.

```bash
caffeinate -i python main.py site-worker   # 켜 두는 동안 작업을 받는다 (잠자기 방지). 끝내기 Ctrl+C → 하던 작업은 환불
python main.py site-worker --once          # 지금 있는 작업 하나만
```

- `.env` 에 `BILI_SITE_SUPABASE_URL`, `BILI_SITE_SUPABASE_SECRET_KEY` 필요. secret key 는 이 컴퓨터에만 둔다.
- 사람을 기다리는 동안 다른 작업을 한다. 批准·打回 이 오면 저장해 둔 지점에서 이어 한다.
- 크레딧 차감·환불, 하루 비용 상한($5)은 사이트 DB 함수(`bilibili/web/supabase/002_jobs.sql`)가 맡는다.
- 창작자가 방향을 적으면 그 방향으로만 조사하고 쓴다. 자료가 모자라면 다른 주제로 바꾸지 않고 멈춘 뒤 전액 환불하고, 검색어·읽은 페이지·가까운 방향을 화면에 보여 준다(`003_research.sql` 필요).
- 자료가 엇갈리면 조사 담당이 한쪽으로 판정하고 대사에는 결론만 쓴다(H17). 믿지 않은 쪽과 이유는 작업 기록에만 남는다(사이트의 자료 칸은 2026-12-15 에 없앴다).
- 작업이 없을 때 10분에 한 번 Aside 크롤러 폴더를 보고, 새 파일이 있으면 점수를 계산해 사이트의 「今日趋势」·홈·게임 고르기 순위를 바꾼다(LLM 없음, 무료. `005_trends.sql` 필요). 크롤러는 아침 9시쯤 돌고, 이 컴퓨터가 꺼져 있던 날은 사이트가 마지막 날짜의 데이터를 그대로 보여 준다.
- 사이트 작업은 영상 해부를 하지 않고, 장기 기억을 읽기만 한다(모르는 사람의 의견이 모두의 규칙이 되지 않게).

### 자동 영상 (自动成片)

分镜 까지 끝난 기획안으로 완성본 MP4 를 만든다. 웹에서 찾은 그림과 자유 이용(CC BY) 게임 녹화 몇 초에 카메라 움직임·카드·자막·AI 음성을 얹는다. 사이트에서 누르면 `site-worker` 가 기획안 작업과 **동시에** 한 편씩 만든다.

```
그림 찾기(9 素材, Claude) → AI 음성(이 컴퓨터) → 연출(10 剪辑, Claude 1회) → 녹화 찾기(11 录像, Claude) → 렌더(이 컴퓨터) → 사이트 비공개 저장소
```

```bash
python main.py material outputs/report_x.json               # 镜头 마다 그림 찾기 (약 $0.3~0.4, --scan-only 는 무료)
python main.py film outputs/report_x.json outputs/material/<폴더>   # AI 음성 → 연출(약 $0.1) → film.mp4
python main.py film … --clips                                       # 자유 이용(CC BY) 녹화도 찾아 섞는다 (Claude 비용 + 내려받기, 사이트는 늘 켬)
python main.py film … --submission outputs/film/<폴더>/submission.json   # 받아 둔 연출로 다시 만들기 (무료)
python main.py film … --style clean                                  # 화면 스타일: neon(기본 B站霓虹)·clean(干净资讯)·variety(综艺花字)
```

- 담당이 정하는 것은 "어느 말에 어느 그림·카드를 놓을지"뿐이다. 카메라·전환·자막·효과음·시각은 코드가 만들고, 分镜 에 없는 숫자가 카드에 나오면 돌려보낸다.
- 사이트 작업은 그림과 연출을 `outputs/site_film/<기획안>/` 에 남긴다. 목소리·음악·화면 스타일만 바꿀 때는 Claude 를 부르지 않는다.
- 사이트 DB 에 `bilibili/web/supabase/004_films.sql` 이 필요하다. 파일은 46MB 로 줄여 올리고(무료 플랜은 파일 하나 50MB) 7일 뒤 작업자가 지운다(`app_settings.film_keep_days`). 원본은 이 컴퓨터에 남는다.
- 준비물: ffmpeg, Node(`npx hyperframes@0.10.41`), 음성 환경 `~/.venvs/voxcpm`(VoxCPM2, Apple Silicon), `outputs/film_assets/`(목소리 기준 음성·효과음·음악, 저장소에 올리지 않음). 없으면 작업자가 영상 작업만 받지 않는다.
- 녹화는 올린 사람이 CC BY 로 표시한 것만 쓴다(검색 거름과 영상 정보에서 두 번 확인). 쓸 몇 초만 소리 없이 받고, 로그인·나이 확인 영상은 건너뛰며, 막히면 그날은 멈춘다. 못 찾은 镜头 는 그림으로 만든다.
- 합성 음성이므로 화면에 늘 「AI 配音」, 그림·녹화마다 출처, 끝에 음악 출처를 적는다.

### 장기 기억 (LLM Wiki)

```bash
python main.py wiki --lint                                   # 규칙대로인지 검사 (오류면 종료 코드 1)
python main.py wiki --rebuild                                # json 으로 페이지·목차 다시 만들기 (过期 표시 갱신)
python main.py wiki --ingest outputs/playbook_*.json         # 저장해 둔 手册 을 쌓기
python main.py wiki --alternative genshin_impact c011 c015   # 두 做法 을 二选一 로 표시
python main.py wiki --retire-rule r003                       # 편집 규범 하나 내리기
```

목차: [data/wiki/index.md](data/wiki/index.md). 자세한 내용: [docs/architecture.md](docs/architecture.md) 2-4.
크기·비용·웹사이트 영향(왜 유지하나): [docs/llm_wiki_note.md](docs/llm_wiki_note.md).

### 기획안 루프를 LangGraph Studio 로 보기

```bash
pip install -r requirements-studio.txt   # Studio 를 쓸 때만 (langgraph-cli·langgraph-api)
.venv/bin/langgraph dev                  # 저장소 맨 위에서. http://127.0.0.1:2024
```

브라우저(Chrome 계열)에서 `https://smith.langchain.com/studio/?baseUrl=http://127.0.0.1:2024` 를 연다. 그래프는 두 개(`langgraph.json`):

- `plan_loop`: 실제 기획안 루프(`PlanLoop._graph()`)와 같은 그래프. 구조 보기용
- `plan_loop_run`: `prepare`(초기 상태 채우기) → `plan_loop`. 한 단계씩 실행해 보기용

기본은 **보기 전용**이라 노드가 실행돼도 Claude 를 부르지 않고 바로 멈춘다(비용 0). 실제로 돌리려면 `.env` 에 `BILI_STUDIO_RUN=1` 과 `BILI_STUDIO_GAME=原神`(1~4 단계를 코드로만 준비, 무료) 또는 `BILI_STUDIO_WORKSPACE=outputs/pending/<run_id>.json` 을 넣고 서버를 다시 켠다. 이때는 유료이고 작업당 한도(`PLAN_BUDGET_USD`)는 그대로다. Studio 에서는 n8n 양식을 보내지 않으며, `wait_human` 에서 멈추면 Resume 에 `{"action": "approve" | "rewrite" | "stop", "comment": "..."}` 를 넣는다. LangSmith 추적은 쓰지 않으므로 `LANGSMITH_API_KEY` 경고는 무시해도 된다.

### 에이전트별 데모 (1차 결과물)

```bash
python demo_agents.py --agent collector        # 에이전트 하나: 입력 → 코드가 한 일 → LLM 결과 (실제 실행 기록 재생, 비용 0)
python demo_agents.py --agent analyst --live   # 그 에이전트만 Claude 로 지금 다시 실행 (앞 단계는 코드·기록으로 준비)
python demo_agents.py --all --markdown docs/agent_outputs.md
```

6개 에이전트의 1차 결과물 정리: **[docs/agent_outputs.md](docs/agent_outputs.md)** (6 성과 기록은 아직 업로드가 없어 가상의 예시 데이터)

결과: `outputs/report_*.json`(BiliReport), `*_plan.json`(策划案, 영상 파이프라인 입력), `*_plan.md`(팀 공유 문서), `*_db_rows.json`(팀 DB 행).

## 원칙

- **숫자는 코드가, 해석은 LLM 이** — 점수·배수·중앙값은 결정적 코드. 보고서의 점수도 코드 계산값을 붙인다.
- **점수는 정렬 참고용** — 조회수 예측 표현은 정규식으로 찾아 기획안·최종 요약 모두에서 막는다.
- **순서는 LLM, 안전장치는 코드** — 1→2→3→4→5 순서, 수집 0개 진행, 검증 없는 제출, 가중치 자동 적용을 코드가 막는다.
- **출처 표시** — 모든 데이터에 aside / live / snapshot 출처와 파일 나이를 기록한다.

## 한계

- Aside CSV 의 실제 열 이름은 수업 예시 화면 기준으로 맞췄다. 새 CSV 를 받으면 별칭표(`bili_agent/tools/aside_import.py`)로 조정한다.
- 별칭 사전(15개 게임) 밖의 게임은 정규화 에이전트가 후보로만 제안하고, 사람이 검토해 반영한다.
- 이벤트 날짜(마감일)는 수집하지 않는다.
