"""전역 설정. 모든 값은 환경 변수(.env)로 덮어쓸 수 있다."""
import os
from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # python-dotenv 없이도 동작
    pass

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
SNAPSHOT_DIR = DATA_DIR / "snapshots"
ASIDE_DIR = DATA_DIR / "aside"            # Aside 브라우저가 내보낸 CSV (1순위 데이터)
# Aside 크롤러가 매일 결과를 쓰는 폴더. 지정하면 파일을 옮기지 않아도 실행할 때마다 가장 최근 결과를 그 자리에서 읽는다.
ASIDE_SOURCE_DIR = os.getenv("BILI_ASIDE_SOURCE_DIR", "").strip()
PERFORMANCE_DIR = DATA_DIR / "performance"  # 업로드 등록·성과 기록
ASIDE_MAX_AGE_H = float(os.getenv("BILI_ASIDE_MAX_AGE_H", "48"))  # 이보다 오래된 Aside 파일은 공개 API 로 대체
# 게시된 지 이 일수보다 오래된 영상은 '지금의 트렌드'가 아니므로 풀에서 뺀다.
# (2026-11-25 Aside 수집에서 '游戏区排行榜' 45개가 모두 2025-04 영상 — 구 카테고리 랭킹이 그때 멈춰 있음)
MAX_VIDEO_AGE_DAYS = float(os.getenv("BILI_MAX_VIDEO_AGE_DAYS", "30"))
MIN_FRESH_VIDEOS = int(os.getenv("BILI_MIN_FRESH_VIDEOS", "30"))  # 신선한 영상이 이보다 적으면 공개 API 로 보충
PROMPT_DIR = Path(__file__).resolve().parent / "prompts"

# ── Claude ──────────────────────────────────────────────
# 모든 에이전트가 같은 모델을 사용한다(팀 결정: Sonnet 5.5).
MODEL = os.getenv("BILI_AGENT_MODEL", "claude-sonnet-5-5")
MAX_TOKENS = int(os.getenv("BILI_AGENT_MAX_TOKENS", "32000"))
# 안전 분류기가 요청을 거절(refusal)하면 서버 측에서 대체 모델로 자동 재시도한다.
ENABLE_REFUSAL_FALLBACK = os.getenv("BILI_AGENT_FALLBACK", "1") == "1"
# 슈퍼바이저 루프 / 워커 루프의 최대 반복 횟수(무한 루프 방지)
SUPERVISOR_MAX_STEPS = int(os.getenv("BILI_SUPERVISOR_MAX_STEPS", "14"))  # 워커 8회(사람 승인 2회 포함) + 검증 루프 1회 + 여유
WORKER_MAX_STEPS = int(os.getenv("BILI_WORKER_MAX_STEPS", "6"))
# 비용 추정용 단가(USD / 100만 토큰, 입력·출력). 2026-11 Anthropic 공시 기준.
PRICE_PER_MTOK = {"claude-sonnet-5-5": (2.0, 10.0), "claude-opus-5-5": (4.0, 20.0), "claude-haiku-5-5": (0.10, 0.50)}
CACHE_WRITE_X = 1.25  # 5분 캐시 쓰기 = 입력 단가의 1.25배
CACHE_READ_X = {"claude-sonnet-5-5": 0.05, "claude-opus-5-5": 0.05}  # 캐시 읽기 배수. 표에 없는 모델은 0.1
# 에이전트별 생각의 깊이(output_config.effort). 여기 없으면 모델 기본값(Sonnet 5.5 는 high).
# 2026-12-03: 비용의 절반이 작성 담당의 출력이라 낮췄다. 품질 변화는 실제 실행으로 확인해야 한다.
EFFORT = {"supervisor": "low", "collector": "low", "normalizer": "low", "analyst": "medium", "plan_writer": "medium", "plan_evaluator": "medium", "storyboard": "medium", "researcher": "medium", "editorial": "low",
          "material_scout": "low", "material_picker": "medium", "film_director": "medium",
          "clip_viewer": "low"}  # clip_scout·clip_judge 를 낮추면 가장 좋은 녹화를 놓치고 다른 결말을 맞다고 한다(2026-12-14 실측)
# 덮어쓰기: BILI_EFFORT="plan_writer=high,analyst=low"
EFFORT.update(dict(kv.strip().split("=", 1) for kv in os.getenv("BILI_EFFORT", "").split(",") if "=" in kv))

# ── 빌리빌리 수집 ────────────────────────────────────────
HTTP_TIMEOUT = float(os.getenv("BILI_HTTP_TIMEOUT", "10"))
# 공개 API 요청 사이 최소 간격(초). 기획안 리스크 매트릭스: "요청 빈도 제한"
REQUEST_INTERVAL = float(os.getenv("BILI_REQUEST_INTERVAL", "1.0"))
POPULAR_PAGES = int(os.getenv("BILI_POPULAR_PAGES", "5"))  # 종합 인기 몇 페이지까지 볼지
OFFLINE = os.getenv("BILI_OFFLINE", "0") == "1"  # 1이면 네트워크 없이 스냅샷만 사용

# ── 8 실시간 수집·영상 해부 ───────────────────────────────
# 켜면 기획안 앞에 '고른 게임의 최근 인기 영상을 Aside 로 수집 → 영상별 구조 해부 → 做法手册' 을 한다(Claude 비용 발생).
LIVE_DISSECT = os.getenv("BILI_LIVE_DISSECT", "0") == "1"
LIVE_DAYS = int(os.getenv("BILI_LIVE_DAYS", "14"))            # 검색 기간
LIVE_WIDE_DAYS = int(os.getenv("BILI_LIVE_WIDE_DAYS", "30"))  # 관련 영상이 LIVE_MIN_VIDEOS 개 미만이면 이만큼 넓힌다
LIVE_CANDIDATES = int(os.getenv("BILI_LIVE_CANDIDATES", "20"))
LIVE_TAKE = int(os.getenv("BILI_LIVE_TAKE", "8"))             # 해부할 영상 수
LIVE_MIN_VIDEOS = int(os.getenv("BILI_LIVE_MIN_VIDEOS", "5"))
LIVE_MAX_DURATION_S = int(os.getenv("BILI_LIVE_MAX_DURATION_S", "3600"))  # 이보다 길면 생방송 다시보기로 보고 뺀다
LIVE_CACHE_H = float(os.getenv("BILI_LIVE_CACHE_H", "6"))
LIVE_INTERVAL_S = float(os.getenv("BILI_LIVE_INTERVAL_S", "2"))
LIVE_TIMEOUT_S = int(os.getenv("BILI_LIVE_TIMEOUT_S", "120"))
LIVE_DIR = ROOT_DIR / "outputs" / "live"
# 영상 하나의 해부 결과를 이 일수 동안 다시 쓴다(같은 영상을 또 해부하지 않는다 → 비용 절약). outputs/ 라 git 에 올라가지 않는다(자막 인용 포함).
DISSECT_CACHE_DAYS = float(os.getenv("BILI_DISSECT_CACHE_DAYS", "30"))

# ── 5 기획안 루프 (LangGraph: 작성 → 硬标准 → 评审 → 사람) ────
PLAN_MAX_DRAFTS = int(os.getenv("BILI_PLAN_MAX_DRAFTS", "3"))          # 첫 단계에서 쓰는 최대 원고 수
PLAN_REWRITE_DRAFTS = int(os.getenv("BILI_PLAN_REWRITE_DRAFTS", "2"))  # 사람이 돌려보낼 때마다 더 쓰는 원고 수
PLAN_MAX_REWRITES = int(os.getenv("BILI_PLAN_MAX_REWRITES", "2"))      # 돌려보내기 최대 횟수
PLAN_BUDGET_USD = float(os.getenv("BILI_PLAN_BUDGET_USD", "2"))        # 작업 하나의 추정 비용이 이만큼이면 더 쓰지 않는다
PLAN_RESEARCH = os.getenv("BILI_PLAN_RESEARCH", "1") == "1"            # 쓰기 전에 게임 사실을 웹에서 찾는다(원문 대조)
RESEARCH_SEARCHES = int(os.getenv("BILI_RESEARCH_SEARCHES", "4"))      # web_search 는 1,000회에 $10 (2026-12 공시)
RESEARCH_FETCHES = int(os.getenv("BILI_RESEARCH_FETCHES", "4"))        # web_fetch 는 읽은 글의 토큰 비용만
RESEARCH_PAGE_TOKENS = int(os.getenv("BILI_RESEARCH_PAGE_TOKENS", "6000"))
RESEARCH_MAX_STEPS = 5  # 위의 횟수 한도는 도구 결과만 주고받는 동안 요청을 넘어 합쳐서 센다(2026-12-13 확인: 두 번째 요청에서 max_uses_exceeded)
WEB_SEARCH_USD = 0.01
# 창작자가 방향을 정한 작업: 그 방향 하나를 끝까지 찾는다. 아래 최소를 채우기 전에는 '자료가 없다' 고 할 수 없다(코드가 돌려보낸다)
TOPIC_SEARCHES = int(os.getenv("BILI_TOPIC_SEARCHES", "8"))    # 조사 한 번(돌려보낸 것까지 합쳐) 전체 횟수
TOPIC_FETCHES = int(os.getenv("BILI_TOPIC_FETCHES", "10"))
TOPIC_BUDGET_USD = float(os.getenv("BILI_TOPIC_BUDGET_USD", "0.6"))  # 조사에 이만큼 썼으면 모자라도 더 시키지 않는다
TOPIC_MIN_SEARCHES = int(os.getenv("BILI_TOPIC_MIN_SEARCHES", "5"))
TOPIC_MIN_PAGES = int(os.getenv("BILI_TOPIC_MIN_PAGES", "4"))
TOPIC_PAGE_TOKENS = int(os.getenv("BILI_TOPIC_PAGE_TOKENS", "9000"))  # 6000 이면 메뉴·그림 주소가 긴 공략 페이지가 본문 중간에서 잘린다(2026-12-13 실측)
TOPIC_MIN_FACTS = int(os.getenv("BILI_TOPIC_MIN_FACTS", "12"))  # 이보다 적으면 한 번 돌려보내 읽은 페이지에서 더 옮기게 한다
TOPIC_MIN_SITES = int(os.getenv("BILI_TOPIC_MIN_SITES", "2"))   # 방향의 핵심 답(Q1)을 받치는 서로 다른 사이트 수. 모자라면 한 번 더 찾게 한다
TOPIC_RETRIES = int(os.getenv("BILI_TOPIC_RETRIES", "3"))       # 모자란 것을 채우라고 돌려보내는 최대 횟수
TOPIC_MAX_STEPS = 8
TOPIC_MIN_USED = int(os.getenv("BILI_TOPIC_MIN_USED", "5"))     # 기획안이 실제로 써야 하는 조사 사실 수(H16, 찾은 것이 더 적으면 그만큼)
PLAN_GRAPH_DB = ROOT_DIR / "outputs" / "plan_graph.sqlite"             # 사람을 기다리는 동안의 루프 상태

# ── 장기 기억 (LLM Wiki, data/wiki/) ─────────────────────
# 켜면 해부한 手册 의 共性·单例 을 게임별 페이지에 쌓고, 다음 기획안이 그것을 읽는다(코드만, 비용 없음).
WIKI = os.getenv("BILI_WIKI", "1") == "1"
# 0 이면 읽기만 한다. 웹사이트 작업은 항상 읽기만: 모르는 사람의 의견이 모두의 기획안 규칙이 되거나 저장소 파일이 바뀌지 않게 한다.
WIKI_WRITE = os.getenv("BILI_WIKI_WRITE", "1") == "1"
WIKI_DIR = Path(os.getenv("BILI_WIKI_DIR", "").strip() or DATA_DIR / "wiki")
WIKI_STALE_DAYS = int(os.getenv("BILI_WIKI_STALE_DAYS", "60"))  # 이 기간 새 영상으로 확인되지 않은 결론은 过期
WIKI_PLANNER_LIMIT = int(os.getenv("BILI_WIKI_PLANNER_LIMIT", "10"))  # 기획안에 넘기는 결론 수
WIKI_FACT_STALE_DAYS = int(os.getenv("BILI_WIKI_FACT_STALE_DAYS", "30"))  # 게임 사실: 버전이 바뀌므로 짧게
WIKI_RESEARCH_LIMIT = int(os.getenv("BILI_WIKI_RESEARCH_LIMIT", "20"))    # 조사 담당에게 주는 이미 아는 사실 수
WIKI_RULES_LIMIT = int(os.getenv("BILI_WIKI_RULES_LIMIT", "15"))  # 기획안에 주는 편집 규범 수 (打回 의견 요약)

# ── 7 사람 승인 (n8n) ─────────────────────────────────────
# 켜면 주제 확인·기획안 최종 승인을 사람이 해야 다음으로 넘어간다. 끄면 기존 6개 에이전트 흐름 그대로.
HUMAN_REVIEW = os.getenv("BILI_HUMAN_REVIEW", "0") == "1"
REVIEW_URL = os.getenv("BILI_REVIEW_URL", "http://localhost:5678").rstrip("/")  # 로컬 → 클라우드 n8n 전환은 이 값만 바꾼다
REVIEW_SECRET = os.getenv("BILI_REVIEW_SECRET", "")
REVIEW_WAIT_MIN = float(os.getenv("BILI_REVIEW_WAIT_MIN", "30"))  # 이만큼 기다려도 답이 없으면 저장하고 멈춘다 (main.py resume)
REVIEW_POLL_S = float(os.getenv("BILI_REVIEW_POLL_S", "5"))
PENDING_DIR = ROOT_DIR / "outputs" / "pending"

# ── B站 웹사이트 작업자 (main.py site-worker) ─────────────
# 사이트 전용 Supabase. 아래 팀 공용 DB 와는 별개라 이름을 따로 쓴다. SECRET_KEY 는 이 컴퓨터의 .env 에만 둔다.
SITE_SUPABASE_URL = os.getenv("BILI_SITE_SUPABASE_URL", "").strip().rstrip("/")
SITE_SUPABASE_SECRET_KEY = os.getenv("BILI_SITE_SUPABASE_SECRET_KEY", "").strip()
SITE_URL = os.getenv("BILI_SITE_URL", "https://cutscene-bilibili.vercel.app").strip().rstrip("/")  # 새 트렌드를 올린 뒤 페이지를 열어 바로 바뀌게 한다
SITE_DIR = ROOT_DIR / "outputs" / "site"  # 작업별 결과 사본
SITE_FILM_DIR = ROOT_DIR / "outputs" / "site_film"  # 작업별 자동 영상: 그림과 연출은 남겨 두고, 목소리만 바꿀 때 다시 쓴다(무료)
SITE_FILM_MB = float(os.getenv("BILI_SITE_FILM_MB", "46"))  # 사이트에 올리는 파일 크기. Supabase 무료 플랜은 파일 하나 50MB 까지

# ── Supabase (선택) ──────────────────────────────────────
# 두 값이 모두 있으면 별칭 사전을 Supabase에서 읽고, 없으면 data/alias_dictionary.json 사용
SUPABASE_URL = os.getenv("SUPABASE_URL", "")
SUPABASE_KEY = os.getenv("SUPABASE_KEY", "")

# ── 9 素材 (自动成片 1단계: 镜头 마다 웹에서 그림 찾기) ───────
WEB_INTERVAL_S = float(os.getenv("BILI_WEB_INTERVAL_S", "2"))          # 같은 사이트에 요청하는 간격(초)
MATERIAL_SEARCHES = int(os.getenv("BILI_MATERIAL_SEARCHES", "8"))      # web_search 횟수 (한 번에 약 1만 토큰)
MATERIAL_BUDGET_USD = float(os.getenv("BILI_MATERIAL_BUDGET_USD", "0.4"))  # 찾기에 이만큼 썼으면 빠진 것이 있어도 더 시키지 않는다
MATERIAL_PAGES = int(os.getenv("BILI_MATERIAL_PAGES", "14"))           # 검색해서 더 여는 페이지 수
MATERIAL_DOWNLOADS = int(os.getenv("BILI_MATERIAL_DOWNLOADS", "110"))  # 글로 추려서 내려받는 그림 수
MATERIAL_LOOK = int(os.getenv("BILI_MATERIAL_LOOK", "80"))             # 담당이 눈으로 보는 그림 수(요청 하나에 최대 100장)
MATERIAL_LOOK_W = int(os.getenv("BILI_MATERIAL_LOOK_W", "768"))        # 보여 줄 때의 너비. 메뉴 글자를 읽을 수 있는 최소
MATERIAL_DIR = ROOT_DIR / "outputs" / "material"
# 게임마다 정해진 wiki (문서 주소의 앞부분, 문서 이름의 언어). 2026-12-14 에 프로그램으로 열리는 것을 확인한 곳만. 없는 게임은 담당이 검색한다
GAME_WIKI = {
    "gta6": ("https://gta.wiki/w/", "en"),
    "genshin_impact": ("https://wiki.biligame.com/ys/", "zh"),
    "honkai_star_rail": ("https://wiki.biligame.com/sr/", "zh"),
    "zenless_zone_zero": ("https://wiki.biligame.com/zzz/", "zh"),
    "wuthering_waves": ("https://wutheringwaves.wiki.gg/wiki/", "en"),
    "arknights": ("https://prts.wiki/w/", "zh"),
    "arknights_endfield": ("https://endfield.wiki.gg/wiki/", "en"),
    "minecraft": ("https://minecraft.wiki/w/", "en"),
    "league_of_legends": ("https://wiki.leagueoflegends.com/en-us/", "en"),
    "valorant": ("https://wiki.playvalorant.com/en-us/", "en"),
}

# ── 11 录像 (자동成片: 자유 이용 녹화에서 镜头 마다 몇 초씩 찾기) ──
CLIPS = os.getenv("BILI_CLIPS", "1") == "1"                  # 0 이면 그림만으로 만든다
CLIP_QUERIES = int(os.getenv("BILI_CLIP_QUERIES", "5"))      # 검색 횟수(무료)
CLIP_LOOK = int(os.getenv("BILI_CLIP_LOOK", "5"))            # 제목이 그럴듯해서 내용까지 훑어보는 녹화 수
CLIP_VIDEOS = int(os.getenv("BILI_CLIP_VIDEOS", "3"))        # 그중 실제로 쓰는 녹화 수
CLIP_SHARE = float(os.getenv("BILI_CLIP_SHARE", "0.75"))     # 녹화를 쓰는 镜头 의 목표 비율(사용자 요구: 65–70% 아래로 내려가지 않게). 맞는 화면이 없으면 모자랄 수 있다
CLIP_MB = float(os.getenv("BILI_CLIP_MB", "250"))            # 한 편에 남기는 조각 파일의 한도

# ── 10 剪辑 (自动成片 2단계: 分镜 + 그림 → 움직이는 화면) ────
FILM_ASSETS = Path(os.getenv("BILI_FILM_ASSETS", "").strip() or ROOT_DIR / "outputs" / "film_assets")  # 목소리 기준 음성·효과음·음악(저장소에 올리지 않는다)
FILM_VOICE_DIR = ROOT_DIR / "outputs" / "film_voice"   # 읽은 말은 다시 쓴다(같은 목소리·같은 말이면 다시 만들지 않는다)
FILM_DIR = ROOT_DIR / "outputs" / "film"
FILM_VOICE = os.getenv("BILI_FILM_VOICE", "m-young")   # 年轻解说 (2026-12-14 사용자가 고름)
FILM_TTS_PYTHON = Path(os.getenv("BILI_FILM_TTS_PYTHON", "").strip() or Path.home() / ".venvs" / "voxcpm" / "bin" / "python")
FILM_LOOK_W = 1024                                     # 연출 담당에게 보여 주는 그림의 너비. 중요한 곳을 픽셀로 짚게 하려면 글자가 읽혀야 한다
FILM_RENDERER = "hyperframes@0.10.41"


def film_env() -> dict:
    """배음·렌더 프로그램에 주는 환경. 키는 넘기지 않고, 사용 통계 전송과 모델 내려받기를 끈다."""
    keep = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "TMPDIR", "SHELL", "USER")}
    return dict(keep, HF_HUB_OFFLINE="1", HYPERFRAMES_TELEMETRY="0", DO_NOT_TRACK="1", LANG=keep.get("LANG") or "en_US.UTF-8")
