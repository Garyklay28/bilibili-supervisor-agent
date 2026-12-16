# 에이전트 아키텍처 — 빌리빌리 서브 슈퍼바이저 (수직 구조, 에이전트 6개 + 사람 승인 + 영상 해부 + 장기 기억 + 자동 영상 3)

> 기획안(Figma) 12장 「에이전트 6개 구조도」와 13장 「데이터베이스 설계」를 빌리빌리 파트에 맞춰 구현한 Proof of Concept.
> 담당: 곽우화 (빌리빌리 파트 전체)

## 1. 구조 선택: 수직(계층형) vs 수평

**수직(계층형 Supervisor) 구조**를 선택했습니다.

| | 수직 (선택) | 수평 |
|---|---|---|
| 모양 | 슈퍼바이저 1 → 에이전트 6 + 사람 승인. 에이전트끼리 직접 대화하지 않음 | 에이전트끼리 대등하게 메시지를 주고받음 |
| 순서 | 1 수집 → 2 정규화 → 3 점수화 → 4 분석 → 5 기획안 순서가 분명 → 한 곳에서 통제 | 순서를 에이전트끼리 합의해야 해 흔들림 |
| 안전장치 | 슈퍼바이저 단계에서 코드로 강제 (아래 4절) | 지킬 지점이 여러 에이전트에 흩어짐 |
| 데이터 전달 | 공유 작업 공간(Workspace) 하나. 원본 데이터는 대화에 넣지 않고 요약만 전달 | 대화가 에이전트 사이를 오가며 길어짐 |
| 팀 작업 | 플랫폼별 서브 슈퍼바이저가 같은 계약(XxxTask → XxxReport)으로 총괄에 연결 | 경계가 흐려 분담이 어려움 |
| 단점과 완화 | 슈퍼바이저가 병목·단일 실패 지점 → 최대 단계 수 제한, 에이전트 실패 시 경고 후 계속, 결과는 코드가 조립 | — |

```mermaid
flowchart TD
    TOP[팀 총괄 슈퍼바이저] -->|BiliTask| S[빌리빌리 서브 슈퍼바이저<br/>Claude · supervisor.md]
    S -->|delegate| A1[1 수집 collector<br/>LLM]
    S -->|delegate| A2[2 정규화 normalizer<br/>코드 + LLM]
    S -->|delegate| A3[3 점수화 scorer<br/>코드만]
    S -->|delegate| A4[4 분석 analyst<br/>LLM]
    S -->|delegate| A5[5 기획안 planner<br/>资料 LLM → 작성 LLM ⇄ 硬标准 코드 ⇄ 评审 LLM<br/>LangGraph]
    S -->|delegate| A6[6 성과 기록 performance<br/>LLM + 보정 코드]
    S -->|delegate 2회| A7[7 사람 승인 human_review<br/>코드만 · LLM 없음]
    S -->|delegate · 켰을 때| A8[8 영상 해부 dissector<br/>실시간 수집 코드 + 해부·手册 LLM]
    A8 <-->|검색·영상 페이지| ALIVE[Aside 브라우저 실시간]
    A7 <-->|요청 / 사람의 답| N8N[n8n 양식<br/>주제 확인 · 기획안 승인]
    HUMAN((사람)) --> N8N
    A1 & A2 & A3 & A4 & A5 & A6 & A7 & A8 -.읽기/쓰기.-> WS[(공유 작업 공간)]
    ASIDE[Aside 브라우저 CSV] --> A1
    API[빌리빌리 공개 API] -.대체.-> A1
    WS --> DB[(팀 공용 Supabase<br/>13장 테이블)]
    S -->|BiliReport + 策划案 JSON| TOP
```

## 2. 에이전트 6개 (기획안 12장과 1:1)

| 단계 | 코드 | 프롬프트 | LLM 이 하는 일 | 코드가 하는 일 (도구) | DB (13장) |
|---|---|---|---|---|---|
| 1 수집 | `agents/workers/w1_collector.py` | `w1_collector.md` | 출처 선택(Aside / API / 스냅샷), 데이터 품질 보고 | `load_aside`, `collect_popular_games`, `collect_trending`, `load_ranking_snapshot` | raw_snapshots |
| 2 정규화 | `w2_normalizer.py` | `w2_normalizer.md` | 사전에 없는 게임 이름을 별칭 후보로 제안 | (먼저 실행) 중복 제거·제목+화제 태그로 game_id 부여 / `list_unmatched_titles`, `resolve_game` | videos, game_aliases |
| 3 점수화 | `w3_scorer.py` | — (LLM 없음) | — | Score_bili = 수요 + 아웃라이어 + 신선도 − 경쟁도, Aside 공식 활동 가산 | topic_scores |
| 4 분석 | `w4_analyst.py` | `w4_analyst.md` | 08장 기능 해석: 이벤트 레이더·핫키워드 선행 신호·반응률·길이·제목 진단·해외 트렌드 카드, 주장마다 근거 | `get_event_signals`, `get_hot_keyword_signals`, `get_engagement_ranking`, `get_duration_type_distribution`, `get_title_benchmark`, `diagnose_title`, `get_top_titles`, `lookup_evidence` | analyses |
| 5 기획안 | `w5_researcher.py`, `w5_planner.py`, `w5_evaluator.py`, `plan_graph.py` | `w5_plan_writer.md`, `w5_plan_evaluator.md`, `w5_storyboard.md`, `w5_researcher.md` | 작성: plan-v2(내용·사실 출처, 간체 중국어) / 승인 뒤 分镜 / 评审: 7개 항목 1–5점 | `get_plan_context`, `lookup_evidence` / 硬标准(`plan_standards`), 부분 수정 합치기, 반복·한도(2-3) | plans |
| 6 성과 기록 | `w6_performance.py` | `w6_performance.md` | 기획안 대비 성과 해석, 다음 행동 제안 | `list_uploads`, `get_checkpoints`, `propose_weights`(8개 이상, 적용은 사람) | uploads, performance, score_weights |

| 7 사람 승인 | `w7_human_review.py` | — (LLM 없음) | — | n8n 에 승인 요청, 사람의 답 읽기·검증, 의견을 붙여 5 기획안 재작성(최대 2회) | (아직 없음, 2-1 참고) |
| 8 영상 해부 | `w8_dissector.py` | `w8_dissector.md`, `w8_playbook.md` | 영상별 구조 해부, 手册 결론 | Aside 검색·거르기·상세(`aside_live`, `live_crawl`), 자막 원문 대조, 手册 숫자·근거 확인(`playbook`) | (아직 없음, 2-2 참고) |

### 2-1. 7 사람 승인 (human in the loop)

기획안 12장의 6개에 더한 단계입니다. `BILI_HUMAN_REVIEW=1` 일 때만 켜지고, 끄면 기존 6개 흐름 그대로입니다.

```mermaid
flowchart LR
    A4[4 분석] -->|게임을 고르지 않은 작업만| T{주제 확인<br/>사람}
    T -->|게임 선택| A5[5 기획안<br/>资料 → 작성 ⇄ 硬标准 ⇄ 评审]
    T -->|都不选| END1[종료, 기획안 없음]
    A5 --> P{기획안 승인<br/>사람}
    P -->|批准| OK[status = validated]
    P -->|打回 + 의견, 최대 2회| A5
    P -->|放弃 · 시간 초과 72시간| NR[status = needs_review]
```

- **승인은 사람만**: 이 단계에는 LLM 도, LLM 이 쓰는 승인 도구도 없습니다. 슈퍼바이저는 단계를 시작시킬 수만 있습니다.
- **내용에 묶인 승인**: 보여 준 내용의 SHA-256 을 요청과 함께 보내고, 답의 해시와 지금 기획안의 해시가 같을 때만 승인으로 칩니다.
- **사람의 판단이 가장 높다**(2026-12-14 사용자): 기계 검사가 막은 기획안도 사람은 '批准' 할 수 있습니다. 硬标准(코드 검사) 미통과, 评审을 못 받음, 评审이 '점수와 상관없이 발표하면 안 되는 문제'(비방·허위 제목·반응 약속·방향 이탈 등)를 찾은 경우에는 `machine_ok` 가 False 이고, 화면에 이유를 먼저 보여 줍니다. 이 값은 放弃 때 크레딧을 돌려줄지와 기록에만 씁니다. 사람이 통과시키면 `plan_validation.passed` 는 고치지 않고 `human_override` 를 남깁니다. 그전에는 선택지를 주지 않아, 검사가 잘못 걸러도 打回 나 放弃 밖에 할 수 없었습니다.
- **打回 이 빈손으로 끝나면**: 새 원고를 못 썼거나 바뀐 것이 없으면(의견이 "挺好的" 인 경우 등) 돌려보낸 원고를 그대로 다시 보여 줍니다(`kept_previous`). 실패로 끝내고 원고를 버리지 않습니다.
- **기다리는 동안 꺼도 됨**: `BILI_REVIEW_WAIT_MIN`(기본 30분) 안에 답이 없으면 `outputs/pending/<run_id>.json` 에 저장하고 끝냅니다. 답한 뒤 `python main.py resume --checkpoint <파일>` 로 이어 하며, 끝난 단계는 다시 하지 않습니다.
- **로컬 → 온라인**: 지금은 로컬 n8n(`n8n/setup_local.sh`). 온라인 n8n 으로 옮길 때는 `BILI_REVIEW_URL`(https 필수)·`BILI_REVIEW_SECRET` 과 워크플로 가져오기만 바꿉니다. 공개 웹사이트에서는 승인 화면을 웹사이트 안에 두고(사용자가 n8n 화면을 열지 않게) 결과를 팀 Supabase 에 저장하는 것이 다음 단계입니다. 승인 기록 테이블은 팀 스키마(`youtube/db/schema.sql`) 변경이라 협의 전이며, 지금은 보고서의 `human_reviews` 와 n8n Data Table `bili_reviews` 에만 남습니다.

슈퍼바이저 프롬프트는 `prompts/supervisor.md`. 시스템 프롬프트는 모두 한국어, 策划案 본문만 간체 중국어.

### 2-2. 8 영상 해부 (고른 게임 → 做法手册)

`BILI_LIVE_DISSECT=1` 일 때 5 기획안 앞에서 한 번 합니다(기본 꺼짐). `python main.py live --dissect` 로 이 단계만 따로 돌릴 수도 있습니다.

```mermaid
flowchart LR
    G[사람이 고른 게임<br/>사전에 없는 이름도 가능] --> S[Aside 검색<br/>최근 14일, 부족하면 30일]
    S --> F[거르기 · 코드]
    F --> D[영상 상세<br/>자막 · 첫 1·3·5초 화면]
    D --> L[영상별 해부 · LLM]
    L -->|무관한 영상이면 다음 후보| D
    L --> C{자막 원문 대조 · 코드}
    C -->|없는 말 인용| L
    C --> P[手册 작성 · LLM] --> K{근거 영상·숫자 확인 · 코드}
    K --> PB[做法手册 → 5 기획안]
```

| 단계 | 규칙 |
|---|---|
| 검색 | '조회순 + 기간' 을 빌리빌리가 일부 키워드에서 무시하므로(실측) 기본 정렬 결과와 합치고 게시일을 코드가 다시 확인. 페이지 사이 2초 이상, 같은 게임 6시간 캐시 |
| 거르기 | 태그·설명·제목에 게임 없음 / 60분 초과 / 공식·구단 계정 / 제목이 다른 게임 / 태그에 다른 게임이 섞이고 제목에 이 게임 없음 / 같은 UP 주 3번째부터 |
| A 档 | 중국어 자막 있음: 구간마다 자막 원문을 인용해야 하고, 그 시각 자막에 없으면 거부 |
| B 档 | 자막 없음: 제목·표지·화면만. 대사·흐름을 추측하지 못하게 구간을 비우도록 강제 |
| 手册 | 숫자는 코드. 결론은 근거 영상 2개 이상 共性, 1개 单例, 0개 폐기. 자료에 없는 숫자·예측 표현이 있으면 폐기 |
| 한 화면 요약 | `playbook.summary` (LLM 없음, 보고서 `playbook.summary`): 주제마다 근거 영상이 가장 많은 共性 하나씩 최대 4개, 共性 이 3개보다 적을 때만 单例. 사용자 화면에는 이것을, 전체 手册는 「查看依据」에 |
| 실패 | Aside 없음·꺼짐·시간 초과·검증 페이지(우회하지 않음)·결과 없음 → 手册 없이 기획안을 쓰고 경고. 관련 영상 5개 미만은 样本不足 |
| 안전 | 게임 이름은 JSON·URL 인코딩으로만 전달, 가져온 글은 자료로만 취급, 영상 파일은 내려받지 않음 |

읽지 못하는 것: 弹幕 밀도(확인 안 됨), 챕터(있는 영상을 아직 못 봄).

### 2-3. 5 기획안 루프 (LangGraph)

```mermaid
stateDiagram-v2
    [*] --> research
    research --> write: 选题 방향 + 게임 사실
    research --> [*]: 창작자의 방향에 맞는 자료가 없음 (쓰지 않고 멈춤)
    write --> hard_check
    hard_check --> score: 통과
    hard_check --> decide: 실패
    score --> decide
    decide --> write: 다시 쓰기
    decide --> handoff: 통과 또는 한도 (打回 뒤 새 원고가 없으면 지난 원고)
    handoff --> submit_review: 사람 승인 켜짐 (멈춤 1)
    handoff --> storyboard: 꺼짐 + 통과
    handoff --> [*]: 꺼짐 + 불합격
    submit_review --> wait_human
    wait_human --> research: 打回 + 의견 (멈춤 2)
    wait_human --> storyboard: 批准 (검사를 통과하지 못했어도)
    wait_human --> [*]: 放弃
    storyboard --> [*]: 分镜 (못 쓰면 멈춤, resume 으로 다시)
```

| 항목 | 방법 |
|---|---|
| 기획안 규격 plan-v2 | plan-v1 필드 전부 + `audience_promise_zh`, `reference_videos`, `facts`, `interaction_points`. 批准 뒤에 `shots`(分镜表), `assets_needed`, `ai_use` 가 붙는다 |
| 硬标准 (코드) | `tools/plan_standards.py`. 占位话, 手册 길이 구간, 사실 출처, 참고 영상, 제목, 저작권. 하나라도 어기면 评审 로 가지 않고 다시 쓴다 |
| 分镜 (LLM + 코드) | 사람이 내용을 批准 한 뒤에만 `storyboard` 담당(`w5_storyboard.md`)이 쓴다. 내용 필드는 바꿀 수 없고, 승인 해시는 分镜 을 빼고 계산하므로 승인이 그대로 유효하다. 弹幕 흉내(弹幕 는 B站 기능)·타인 영상·AI 声明·占位话·예측 표현은 한 번 돌려보내고, H1–H4(이어짐·길이·글자 수·素材)는 小细节 로만 보여 준다. 사람 승인이 꺼져 있으면 통과한 내용에 바로 붙인다 |
| 评审 (LLM) | 内容企划 관점의 7개 항목(选题价值·内容含量·差异化·内容推进·标题封面·社区感·依据风险) 1–5점. 分镜 은 아직 없다. 모두 4점 이상 + ⑦ 미해결 없음 + 막는 문제 없음이면 통과. 점수마다 기획안 원문 인용이 필요하고 코드가 확인한다(틀리면 무효). 작성 담당의 설명은 보지 않는다. 字号·音效·动效 같은 세부는 `minor` 에만 적고 통과 여부와 다시 쓰기에 영향을 주지 않는다 |
| 资料 (LLM + 코드) | 쓰기 전에 `researcher` 가 选题 방향을 정하고 `web_search`·`web_fetch` 로 게임 사실을 찾는다. 사실마다 원문 인용이 있어야 하고, 읽은 페이지에 그 문장과 숫자가 있는지 코드가 대조한다(없으면 버림). 찾았으면 내용에 2건 이상 써야 하고(H14), 게임 기능을 근거 없이 단정하면 评审 이 막는다. 못 찾으면 경고를 남기고 의견으로만 쓴다. 끄기: `BILI_PLAN_RESEARCH=0` |
| 창작자의 방향 | 방향(`BiliTask.topic`, CLI `--topic`, 사이트 입력)이 있으면 원문 그대로 조사·작성·评审 에 전달한다. 슈퍼바이저의 의견과 유행 데이터는 주제를 바꿀 수 없고 제목·길이·도입부에만 쓴다. 조사는 `w5_researcher_topic.md` 로 방향을 질문으로 나눠 질문마다 답을 찾는다. 작성은 핵심 질문(Q1)의 사실을 포함해 조사 사실을 5건 이상 써야 한다(H16, 찾은 것이 더 적으면 그만큼. 창작형 방향은 제외). 评审 은 방향을 벗어났는지(`follows_direction`)를 판정하고, 벗어나면 다시 쓰게 한다. 그래도 남으면 사람에게 이유를 보여 주고 사람이 정한다 |
| 확정된 결론 (H17) | 시청자는 정해진 답을 보러 온다(2026-12-14 사용자). 자료가 엇갈리면 조사 담당이 원문을 근거로 한쪽을 고르고, 믿지 않는 쪽은 `overruled_zh` 에 이유를 적는다. 그 사실은 작성 담당에게 가지 않고 작업 기록(`review.research`)에만 남는다(2026-12-15 사용자: 사이트의 자료 칸 「资料是怎么查的」 을 없앴다). 고를 수 없으면 양쪽 다 영상에서 뺀다. 훅·대본·제목·封面·질문·分镜 에 "有来源说"·"说法不一"·"尚未证实" 같은 말이 있으면 코드가 돌려보내고(`plan_standards.HEDGE`), 돌려 말한 것은 评审 이 잡는다. 한 사이트에만 있는 사실도 대사는 단정한다. 방향 자체가 논쟁·소문이면 적용하지 않는다 |
| 녹화 없음 (H18) | 창작자가 직접 녹화해 올리는 편집 방식은 없앴다(2026-12-14 사용자). 화면은 모두 웹에서 찾은 그림이므로 分镜 의 `source` 는 `自录` 대신 `游戏画面` 이고, `visual_zh` 에는 녹화 지시가 아니라 화면에 보이는 것을 쓴다. "主播自录"·"录给你看"·"自己录制" 는 코드가 돌려보낸다(`plan_standards.RECORDED`·`RECORDING`). "不使用他人录屏" 처럼 쓰지 않겠다는 말은 걸지 않는다. 예전 기획안의 `自录` 는 그대로 읽는다 |
| 녹화 조각 (H19) | 사용자 요구(2026-12-14): 영상의 65–70% 이상은 움직이는 녹화여야 한다. YouTube 의 **CC BY** 영상만 쓰고(라이선스를 두 번 확인, 쿠키·우회 없음), 쓰는 몇 초만 소리 없이 받는다. 순서: 검색 → 내용 훑기 → 镜头 마다 후보 → 후보를 1초씩 펼쳐 판정(正是这件事·同一场戏·能当背景·矛盾) → 코드가 `CLIP_SHARE`(0.75)까지 채운다. 빼는 것은 대사와 **반대되는** 화면뿐이다(못 찍힌 것은 어긋난 것이 아니다). 다른 녹화가 찍은 같은 컷신은 닮은 정도로 걸러 낸다. 맞는 녹화가 없는 게임은 목표에 못 미칠 수 있고, 그때는 그림으로 만든다. 만든 사람·제목·주소는 화면과 简介 에 적는다 |
| 배경 음악 | 2026-12-15 사용자: 成片 전에 창작자가 8곡 중에서 고른다(기본 Crypto). 모두 Kevin MacLeod(incompetech.com) CC BY 4.0 이라 영상 끝과 简介 에 곡 이름을 적는다. 곡은 `FILM_ASSETS/music/<id>.mp3`(저장소에 올리지 않는다), 사이트의 20초 들어보기는 `public/music/`. 곡마다 소리 크기(LUFS)가 달라서 Crypto 를 0.24 로 틀 때와 같은 크기로 맞춘다(`film_page.music_volume`). 목소리·음악 중 하나만 바꿔 다시 만들어도 3 크레딧이고, 같은 조합은 DB 가 막는다(`007_film_music.sql`) |
| 화면 스타일 | 2026-12-16 사용자: 成片 전에 창작자가 3가지 중에서 고른다. `neon`(B站霓虹, 기본, 지금까지의 모습)·`clean`(干净资讯: 밝은 카드, 반투명 자막 띠)·`variety`(综艺花字: 굵은 테두리 글자, 스티커 카드, 맥의 圆体). 카드의 종류·내용·자리는 같고 겉모습만 다르다: `film/style.css` 뒤에 `film/styles/<id>.css` 를 덧붙인다(`film_page.css`). GSAP 이 움직이는 요소라 스타일 파일에는 `transform` 을 쓰지 않는다(테스트가 확인). 연출을 다시 묻지 않으므로 스타일만 바꿔 다시 만들어도 Claude 비용이 없고 3 크레딧이다. 사이트 목록은 `src/lib/films.ts` 의 STYLES, DB 는 `015_film_style.sql` |
| 자료가 없을 때 | 충분히 찾아도 핵심 질문의 답이 없으면 기획안을 쓰지 않고 멈춘다(`plan_stopped` = `no_material`, 조사 오류는 `research_failed`). 슈퍼바이저가 다른 주제로 다시 시킬 수 없다. 사이트 작업은 전액 환불된다. 사이트는 멈춘 이유 한 줄과 조사 담당이 낸 가까운 방향(`alternatives_zh`)만 보여 준다 |
| 封面 提示词 | 작성 담당이 `thumbnail_brief.image_prompt_zh` 에 생图 모델(即梦·豆包·Midjourney 등)에 그대로 붙여 넣을 중국어 提示词 를 쓴다(2026-12-15 사용자). 사이트 封面 칸에서 복사한다. 그 전 기획안은 사이트가 `style_zh` 에서 출처·截图 같은 사람에게 하는 말을 빼고 만든다(`src/lib/cover.ts`). 사이트의 策划案 화면은 选题依据·要准备的素材·版权检查 을 보여 주지 않는다(데이터와 검사에는 남는다) |
| 관리 페이지 | 2026-12-15 사용자: B站 사이트의 `/manage` 에서 메인 사이트와 B站 홈의 글(중국어·한국어)만 고친다. 고치면 초안 → 미리 보기 → 「发布」, 발표마다 기록이 남고 예전 판으로 되돌린다. 관리 비밀번호 하나로 들어간다(해시만 DB 에, 사이트에는 비밀 키 없음, 15분에 10번 틀리면 잠금). 원래 글은 코드(`src/lib/texts.ts`, 메인은 `web/js/i18n.js` 의 복사본)에 있고 DB 에는 고친 글만 둔다(`008_site_texts.sql`). 메인 사이트는 정적 페이지라 `/api/texts` 에서 발표된 글을 받는다(최대 1.2초 기다림, 안 되면 원래 글). 고친 글은 글자 그대로만 보인다(HTML 로 해석하지 않음, 줄바꿈만) |
| 날짜 | 조사·작성·评审 모두 오늘 날짜(중국 시간)를 받는다. 이미 지난 일을 앞일처럼 쓰면 评审 이 `expired` 로 막고, 그래도 남으면 사람이 이유를 보고 정한다 |
| 选题 제한 | 게임을 하는·보는 사람을 위한 영상이고(UP主 를 가르치는 영상 아님) 线下实拍 없이 만들 수 있어야 한다. 评审 이 `topic_check` 로 판정하고 코드가 막는다(빠지면 통과 아님) |
| 다시 쓰기 | 현재 원고 + 통과하지 못한 항목만 주고 **고친 필드만** 받아 코드가 합친다. 시키지 않은 곳이 바뀌면 경고 |
| 한도 | 첫 단계 3개, 打回 마다 2개, 打回 2회(최대 7개), 작업당 추정 $2(진행 중인 호출은 끝까지 한다), 나아지지 않으면 조기 중단. 가장 좋은 원고를 남긴다 |
| 비용 줄이기 | 프롬프트 캐시(시스템·도구 + 도구 루프의 앞 대화), 에이전트별 effort(`config.EFFORT`, `BILI_EFFORT` 로 덮어쓰기), 부분 수정, 评审 입력 줄이기. 캐시 단가를 반영한 추정 비용과 에이전트별 비용을 `usage.by_agent` 에 남긴다. effort 를 낮춘 뒤의 품질은 아직 실제 실행으로 확인하지 않았다 |
| 멈춤·이어하기 | 상태는 `outputs/plan_graph.sqlite`(600), 작업 공간은 `outputs/pending/`. 양식 보내기와 기다리기를 다른 노드로 나눠 두 번 보내지 않는다. 끝나면 기록을 지운다 |
| Studio 로 보기 | `langgraph.json` → `agents/studio.py`. `plan_loop` 은 실제 루프와 같은 그래프(테스트가 간선을 비교), `plan_loop_run` 은 초기 상태를 채운 뒤 실행. 기본은 보기 전용(Claude 호출 0), `BILI_STUDIO_RUN=1` 일 때만 실제 실행. Studio 에서는 n8n 양식을 보내지 않고 Resume 으로 답한다. 실행법은 README |
| 아직 안 한 것 | 사람 점수와 评审 점수를 맞추는 校准. 그 전에는 '4점' 이 사람의 4점과 같다고 볼 수 없다 |

### 2-4. 장기 기억 (LLM Wiki)

작업 공간은 실행이 끝나면 비워집니다. 실행을 넘어 남겨야 할 지식은 `data/wiki/` 에 게임별 페이지로 쌓습니다(git 으로 관리 → 지식이 바뀐 이력이 남음).
쌓는 일은 **코드**가 합니다. LLM 은 요약하고 기존 번호(`same_as`, `alternative_to`)를 댈 뿐이고, 번호가 있는지·주제가 같은지·근거가 있는지는 코드가 확인합니다. 끄기: `BILI_WIKI=0`.

```mermaid
flowchart LR
    W8[8 영상 해부<br/>做法手册] -->|共性·单例 c001| G
    R5[5 资料 조사<br/>원문 대조한 사실] -->|사실 f001| G
    W6[6 성과 기록<br/>올린 영상의 반응] -->|复盘经验 l001| G
    W7[7 사람 승인<br/>打回·放弃 의견] -->|LLM 요약 1회| E
    G[(games/&lt;game_id&gt;.json<br/>→ .md 페이지)]
    E[(editorial.json<br/>편집 규범 r001)]
    G --> P[5 기획안 작성<br/>引用 做法#c001 · 经验#l001]
    E --> P
    E --> V[5 评审<br/>어기면 막는 문제]
    G --> R5
    P --> H15{H15 · 코드<br/>번호 있음 · 过期 아님 · 二选一}
    L[wiki --lint · 코드] -.검사.-> G
    L -.검사.-> E
```

| 층 | 어디서 | 규칙 |
|---|---|---|
| 做法 共性 (1단계) | 8 영상 해부의 手册 | 근거 영상 2개 이상 共性, 1개 单例. 같은 영상은 두 번 세지 않음. 60일 동안 새 영상으로 확인되지 않으면 过期(기획안에 안 줌), 다시 확인되면 살아남. 근거 영상이 다시 인기 목록에 있으면 '최근 확인' 만 새로. 같은 주제에서 반대인 做法 은 二选一(함께 인용하면 H15) |
| 해부 재사용 | 8 영상 해부 | 해부한 영상은 30일 동안 다시 해부하지 않음(`outputs/live/dissections/`, 저장소 밖). 인기 영상 8개를 모두 해부한 적 있으면 LLM 을 부르지 않고 wiki 의 결론을 씀 |
| 게임 사실 (2단계) | 5 资料 조사 | 읽은 페이지에서 원문 대조를 통과한 것만, 인용 200자까지. 30일 동안 다시 확인하지 않으면 过期 → 조사 담당이 다시 찾음. 가져다 쓴 사실(`wiki_id`)은 wiki 의 글 그대로(AI 가 고치지 못함) |
| 편집 규범 (3단계) | 7 사람 승인 | 판정이 끝난 뒤 의견을 LLM(effort low) 1회로 규범으로 정리. 의견마다 규범이 되었거나 건너뛴 이유가 있는지 코드가 확인. 의견 원문·승인자는 저장하지 않음. 작성·评审 모두 받음. 사람이 내릴 수 있음(`--retire-rule`) |
| 复盘经验 (3단계) | 6 성과 기록 | 제출할 때 함께 냄(추가 호출 없음). 근거는 성과 기록이 있는 등록 업로드만, 한 경험은 한 게임, 숫자는 성과 데이터에 있는 것만, 예측 표현 금지 |
| 검사 (4단계) | `main.py wiki --lint` | 번호 중복·없는 번호·짝이 안 맞는 二选一·근거 없는 결론·긴 인용·저장하면 안 되는 필드(숫자·의견 원문·승인자·자막)·예측 표현·날짜 순서는 오류(종료 코드 1). 过期·쓰이지 않는 영상·json 과 다른 페이지는 경고. 저장소의 `data/wiki` 는 테스트에서도 검사 |

코드: `tools/wiki.py`(做法·사실·페이지), `tools/wiki_review.py`(편집 규범·复盘经验), `tools/wiki_lint.py`(검사). 규칙 원문: [data/wiki/README.md](../data/wiki/README.md).
아직 실제 실행으로 확인하지 않은 것: 2단계(사실 재사용)와 3단계(실제 打回 의견·업로드가 아직 없음). 1단계는 원신·英雄联盟 실제 해부로 쌓았다.

## 3. 데이터 수집 — Aside 브라우저

빌리빌리 랭킹(`ranking/v2`)과 영상 상세(`view`) API 는 일반 HTTP 요청에 봇 차단(-352, 412)이 걸려 Python 에서 자동 수집할 수 없습니다.
그래서 **Aside 의 일일 크롤러(매일 09:00) → JSON → 수집 에이전트가 그 폴더를 바로 읽기**(`BILI_ASIDE_SOURCE_DIR`) 흐름을 1순위로 둡니다. 손으로 내보낸 CSV 는 `data/aside/` 에 둡니다.

```
사용자 ─ Aside 브라우저 ─ bilibili.com (실제 브라우저라 랭킹·화제 태그·공식 활동이 정상 동작)
              │ 매일 bilibili_YYYY-MM-DD.json (자동) · CSV 내보내기 → data/aside/ (수동)
              ▼
   1 수집 에이전트 ── load_aside ─┬─ 신선(≤48시간) → 사용, 출처 'aside'
                                 └─ 없음·오래됨  → 공개 API(종합 인기·핫서치)로 대체
```

| 파일 (data/aside/) | 내용 | 쓰는 에이전트 |
|---|---|---|
| `bilibili_YYYY-MM-DD.json` (**1순위**, Aside 크롤러 출력) | 영상(조회·좋아요·코인·즐겨찾기·공유·댓글·탄막, 공식 활동 mission_id·event_tags, 화제 태그), 핫키워드(is_game) | 1→2→3→4 |
| `*videos*.csv` | bvid, 제목, 파티션, 길이, 게시 시각, 조회·좋아요·코인·즐겨찾기·공유·댓글·탄막, 화제 태그 | 1→2→3→4 |
| `*hot_keyword*.csv` | 순위, 키워드, 열기 | 3, 4 |
| `*event*.csv` | 공식 활동·화제 이름, id, 참여 영상 수, 조회수 합 | 3(이벤트 가산), 4 |
| `*performance*.csv` | bvid, 수집 시각, 조회·좋아요·코인·즐겨찾기·댓글 | 6 |

- 열 이름은 영어·한국어·중국어 모두 인식(`tools/aside_import.py` 별칭표), 인코딩은 UTF-8(BOM) → GB18030 → CP949 자동 판별.
- **신선도**: 게시 30일(`BILI_MAX_VIDEO_AGE_DAYS`)이 넘은 영상은 2 정규화에서 뺍니다. 2026-11-25 Aside 수집에서 '游戏区排行榜' 45개가 모두 2025-03-28~04-02 게시물이었는데, 구 카테고리 랭킹(`ranking/region`)이 2025-04 에 갱신을 멈춘 것과 같은 목록입니다(조회수는 최신, 목록은 고정). 신선한 영상이 30개 미만이면 공개 API 종합 인기로 보충하고, Aside 핫키워드가 20개 미만이면 공개 API 핫서치로 보충합니다(Aside 순위를 앞에 둠).
- Aside 가 계산한 반응률·제목 진단은 쓰지 않고 원본 수치로 다시 계산합니다(Aside 반응률은 댓글을 포함해 공식이 다름).
- 게임 외 파티션(影视·二次元 등)은 버리고, `aid` 는 표 프로그램에서 지수 표기로 깨지기 쉬워 `bvid` 를 키로 씁니다.
- Aside 는 사용자 계정으로 동작하므로 수집 빈도를 낮게 유지하고 빌리빌리 이용 약관을 지킵니다.

## 4. 코드가 막는 것 (수직 구조의 가드레일)

| 상황 | 막는 곳 |
|---|---|
| 앞 단계 없이 뒤 단계 호출 (예: 점수 전 분석) | `supervisor._delegate` — `requires` 체인 1→2→3→4→5 |
| 수집 0개인데 다음 단계 진행 | `_delegate` — 수집 에이전트를 다시 부르도록 오류 반환 |
| 같은 에이전트 중복 실행 | `_delegate` |
| 기획안 규칙 위반(구조·시간·저작권·'仅供排序参考'·데이터 출처·예측 표현) | `tools/plan_rules.check_plan` + 硬标准 `plan_standards.check` (5단계 안에서 자동) |
| 评审 불합격, 인용이 틀린 점수 | `plan_graph.decide` — 한도 안에서 되돌림, 그래도 실패면 `needs_review` |
| 출력이 잘린(max_tokens) 제출 | `loop.run_tool_loop` — 제출로 받지 않음 |
| 최종 요약의 조회수 예측 표현 | `check_report_submission` — 제출 거부 |
| 가중치 자동 적용 | 6단계는 보정안만 저장, 적용은 사람 승인 |
| 영상 해부를 켜고 해부 없이 기획안 작성 / 끈 상태에서 해부(비용) | `supervisor._check_dissect_gate` |
| 자막에 없는 말 인용, 근거 없는 手册 결론 | `w8_dissector.check_dissection`, `playbook.check_conclusions` |
| 사람의 주제 확인 없이 기획안 작성, 승인 요청 없이 보고 | `supervisor._check_human_gate`, `check_report_submission` (사람 승인이 켜졌을 때) |
| 사람이 고른 게임과 다른 게임으로 기획 | `w5_planner.rule_check` — 규칙 검사 실패 |
| 창작자의 방향과 다른 주제, 이미 지난 내용 | `w5_evaluator` 의 `direction`·`expired` — 다시 쓰기. 그래도 남으면 이유를 보여 주고 사람이 정한다(`w7_human_review.machine_ok`) |
| 방향의 자료가 없는데 다른 주제로 대신 씀 | `plan_graph` research 노드가 멈춤 + `supervisor._delegate` 가 다음 호출 거부 |
| n8n 연결 실패·시간 초과·맞지 않는 답을 승인으로 처리 | `w7_human_review._wait` — 모두 '승인 아님'(fail closed) |
| 외부 글자(영상 제목·LLM 출력)가 n8n 식 `{{ }}` 이나 HTML 로 실행됨 | `w7_human_review._esc` — 이스케이프 + 중괄호 무력화 |
| 기획안이 없는·过期 된 做法, 없는 经验 을 인용하거나 二选一 을 함께 씀 | `w5_planner.rule_check` H15 — `wiki.ref_problems` |
| wiki 에 근거 없는 결론·숫자·의견 원문이 들어감 | `wiki.ingest_*` 입력 검사, `wiki_lint.lint`(테스트에서 저장소 wiki 검사) |

## 5. 팀 공용 DB (13장)

`tools/team_db.py` 가 실행 결과를 13장 테이블 행으로 만듭니다(`platform = 'bilibili'`). `python main.py ... --db-export` 로 JSON 저장, `--db-push` 로 Supabase upsert(SUPABASE_URL·SUPABASE_SERVICE_ROLE_KEY 필요). 별칭 사전은 `games`·`game_aliases` 를 읽습니다.

## 6. 남은 과제

- Aside CSV 의 실제 열 이름은 수업 예시 화면 기준으로 맞췄습니다. 새 CSV 를 받으면 `aside_import.COLUMNS` 별칭표로 조정합니다.
- 4 분석 에이전트가 기존 4개 워커(트렌드·반응·제목·현지화)를 합친 것이라 도구가 9개입니다. 품질이 떨어지면 분석 안을 하위 에이전트로 다시 나눌 수 있습니다.
- 6 성과 기록은 업로드·성과 데이터가 쌓여야 보정안이 나옵니다(8개 이상).
- 장기 기억 2·3단계는 실제 실행으로 아직 확인하지 않았습니다(사실 재사용은 유료 실행 필요, 편집 규범·复盘经验 은 실제 打回 의견·업로드가 생긴 뒤).

## 7. 웹사이트와 자동 영상 (2026-12 추가)

창작자가 쓰는 B站 웹사이트(https://cutscene-bilibili.vercel.app)는 팀 저장소의 `bilibili/web/` 에 있다. 이 저장소에서는 작업용 Mac 쪽만 맡는다.

- **사이트 작업자** (`site_worker.py`, `python main.py site-worker`)
  - 사이트가 Supabase 에 적은 작업을 가져가 위의 슈퍼바이저와 에이전트를 그대로 실행한다.
  - 7 사람 승인은 n8n 대신 사이트 화면(`SiteReview`)이 맡는다. 사람을 기다리는 동안 다른 작업을 하고, 批准·打回 가 오면 저장해 둔 지점에서 이어 한다.
  - 크레딧 차감·환불·하루 비용 상한·가상 결제는 DB 함수만 바꿀 수 있다. 작업자는 성공·실패만 알린다.
- **자동 영상** (`site_film.py`, 기획안 작업과 동시에 도는 줄)
  - 승인된 分镜 → 9 소재(그림) → AI 음성(이 컴퓨터) → 10 연출(Claude 1회) → 11 녹화(CC BY) → 렌더(이 컴퓨터) → MP4.
  - 에이전트는 "무엇을 보여 줄지"만 정한다. 카메라·전환·자막·효과음·시각은 `film_page` 코드가 규칙으로 만든다.
- **오늘의 트렌드** (`site_trends.py`): Aside 크롤러의 새 파일로 1~4단계만 돌려 사이트에 올린다. LLM 없음.

그림과 안전장치 표는 팀 저장소 [상세 구조도 3-14 · 3-15](https://github.com/Garyklay28/game-inspiration-platform/blob/main/docs/structure.md#3-14-b站-웹사이트--사이트-작업자)에, 실제 사용자 테스트와 원가는 [수익화 검증 보고서](https://github.com/Garyklay28/game-inspiration-platform/blob/main/docs/monetization_validation_bilibili.md)에 있다.
