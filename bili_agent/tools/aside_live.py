"""사용자가 고른 게임을 Aside 브라우저로 지금 검색한다 (실시간 수집, LLM 없음).

매일 수집(aside_import)은 '오늘 전체 인기'라 특정 게임 영상이 몇 개 없다. 기획할 게임이 정해지면 그 게임만 따로 본다.

  search()  빌리빌리 검색 페이지(최근 N일, 조회순)가 이미 그려 놓은 결과를 읽는다
  detail()  영상 페이지에서 설명·통계·AI 자막·시작 화면을 읽는다

지키는 것
- 사람이 쓰는 브라우저에서 페이지가 스스로 불러온 것만 읽는다. 쿠키·서명을 만들지 않고, 검증(캡차) 페이지가 나오면 멈춘다.
- 영상 파일은 내려받지 않는다. 화면은 작은 정지 이미지 몇 장만 분석에 쓴다.
- 페이지를 열 때마다 최소 LIVE_INTERVAL_S 초 쉰다. 같은 게임은 LIVE_CACHE_H 시간 동안 다시 열지 않는다(live_crawl).
- 게임 이름은 JSON 문자열로만 스크립트에 들어간다(셸·코드로 해석되지 않음).
"""
import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote, urlparse

from .. import config
from .aside_import import _duration

MARK = "BILI_LIVE_JSON>>"
BVID = re.compile(r"^BV[0-9A-Za-z]{10}$")
FRAME_AT = (1, 3, 5)  # 첫 5초 화면 (초)


class LiveError(RuntimeError):
    """kind: not_installed | not_running | timeout | risk | empty | bad_output"""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind = kind


_HEAD = """
const P = %s;
const isRisk = t => /验证码|安全验证|访问频繁|请求被拦截|出错啦/.test(t);
"""

SEARCH_JS = """
await (async () => {
  let t; const out = {};
  try {
    t = await openTab(P.url);
    for (let i = 0; i < 12; i++) {
      await sleep(700);
      const r = await t.evaluate(() => {
        const s = window.__pinia && (window.__pinia.state ? (window.__pinia.state.value || window.__pinia.state) : window.__pinia);
        const a = s && s.searchResponse && s.searchResponse.searchAllResponse;
        const b = s && s.searchTypeResponse && s.searchTypeResponse.searchTypeResponse;
        let list = (b && b.result && b.result.length ? b.result : (a && a.result)) || null;
        if (list && list.some(x => x.result_type)) list = (list.find(x => x.result_type === 'video') || {}).data || [];
        const body = document.body ? document.body.innerText.slice(0, 3000) : '';
        return {ready: Array.isArray(list), list: (list || []).filter(x => x.bvid).map(x => ({bvid: x.bvid, title: x.title,
          description: x.description, tag: x.tag, play: x.play, like: x.like, favorites: x.favorites, review: x.review,
          danmaku: x.danmaku, duration: x.duration, pubdate: x.pubdate, author: x.author, mid: x.mid, typename: x.typename, pic: x.pic})),
          title: document.title, body, cards: document.querySelectorAll('.bili-video-card__wrap').length};
      });
      out.r = r;
      if (r.ready && (r.list.length || i > 5)) break;
      if (isRisk(r.title + r.body) && !r.cards) { out.risk = true; break; }
    }
    out.r.body = undefined;
  } catch (e) { out.error = String(e).slice(0, 300); }
  finally { if (t) { try { await closeTab(t); } catch (e) {} } }
  console.log('%s' + JSON.stringify(out));
})();
""" % MARK

DETAIL_JS = """
await (async () => {
  let t; const out = {};
  try {
    t = await openTab(P.url);
    await sleep(2500);
    out.r = await t.evaluate(async (P) => {
      const wait = ms => new Promise(r => setTimeout(r, ms));
      for (let i = 0; i < 10 && !(window.__INITIAL_STATE__ && window.__INITIAL_STATE__.videoData && window.__INITIAL_STATE__.videoData.bvid); i++) await wait(500);
      const s = window.__INITIAL_STATE__ || {}, d = s.videoData || {};
      if (!d.bvid) return {none: true, title: document.title, body: document.body.innerText.slice(0, 500)};
      const o = {bvid: d.bvid, title: d.title, desc: d.desc, duration: d.duration, pubdate: d.pubdate, pic: d.pic, stat: d.stat,
        author: d.owner && d.owner.name, mission_id: d.mission_id || null, pages: (d.pages || []).length,
        tags: (s.tags || []).map(x => x.tag_name), login: !!(s.user && s.user.isLogin)};
      for (let i = 0; i < 12 && !document.querySelector('.bpx-player-container video, .bpx-player-video-wrap video'); i++) await wait(500);
      const items = () => [...document.querySelectorAll('.bpx-player-ctrl-subtitle-language-item')];
      for (let i = 0; i < 4 && !items().length; i++) await wait(500);
      o.subtitle_langs = [...new Set(items().map(e => e.dataset.lan))];
      const urls = () => performance.getEntriesByType('resource').map(e => e.name).filter(n => /(aisubtitle\\.hdslb\\.com|\\/bfs\\/subtitle\\/)/.test(n));
      const zh = items().find(e => /^(ai-)?zh/.test(e.dataset.lan || ''));
      if (zh) {
        const before = urls().length, on = document.querySelector('.bpx-player-ctrl-subtitle-language-item.bpx-state-active');
        if (!before) zh.click();
        for (let i = 0; i < 16 && urls().length === 0; i++) await wait(500);
        const u = urls().pop();
        if (!u) o.subtitle_error = '字幕没有加载出来';
        if (u) { try { const j = await (await fetch(u)).json();
          o.subtitle_lang = zh.dataset.lan;
          o.subtitle = (j.body || []).map(x => ({from: x.from, to: x.to, text: x.content, music: x.music})); } catch (e) { o.subtitle_error = String(e).slice(0, 120); } }
        if (!before && !on) { const off = document.querySelector('.bpx-player-ctrl-subtitle-close-switch'); if (off) off.click(); }
      }
      o.chapters = [...new Set([...document.querySelectorAll('.bpx-player-ctrl-viewpoint-menu-item')].map(e => e.innerText.replace(/\\s+/g, ' ').trim()))].slice(0, 30);
      const v = document.querySelector('.bpx-player-container video, .bpx-player-video-wrap video');
      o.frames = [];
      if (v) {
        v.muted = true;
        for (const at of P.frames) {
          if (d.duration && at >= d.duration) break;
          try {
            await new Promise((res, rej) => { const k = setTimeout(() => rej(new Error('seek timeout')), 5000);
              v.addEventListener('seeked', () => { clearTimeout(k); res(); }, {once: true}); v.pause(); v.currentTime = at; });
            for (let i = 0; i < 6 && v.readyState < 2; i++) await wait(250);
            const c = document.createElement('canvas'); c.width = 480; c.height = Math.round(480 * (v.videoHeight || 9) / (v.videoWidth || 16));
            c.getContext('2d').drawImage(v, 0, 0, c.width, c.height);
            o.frames.push({at, jpeg_b64: c.toDataURL('image/jpeg', 0.6).split(',')[1]});
          } catch (e) { o.frame_error = String(e).slice(0, 120); break; }
        }
      }
      return o;
    }, P);
    if (out.r && out.r.none && isRisk(out.r.title + out.r.body)) out.risk = true;
  } catch (e) { out.error = String(e).slice(0, 300); }
  finally { if (t) { try { await closeTab(t); } catch (e) {} } }
  console.log('%s' + JSON.stringify(out));
})();
""" % MARK

_last_open = [0.0]


def _run(js: str, params: Dict) -> Dict:
    """Aside CLI 로 스크립트 하나를 실행하고 결과 JSON 을 돌려준다."""
    exe = shutil.which("aside")
    if not exe:
        raise LiveError("not_installed", "Aside CLI 를 찾을 수 없습니다. 이 기능은 Aside 가 설치된 컴퓨터에서만 됩니다.")
    gap = config.LIVE_INTERVAL_S - (time.time() - _last_open[0])
    if gap > 0:
        time.sleep(gap)
    fd, path = tempfile.mkstemp(suffix=".js")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(_HEAD % json.dumps(params) + js)
        try:
            p = subprocess.run([exe, "repl", "--file", path], capture_output=True, text=True, timeout=config.LIVE_TIMEOUT_S,
                               stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace")
        except subprocess.TimeoutExpired:
            raise LiveError("timeout", "Aside 가 %d초 안에 답하지 않았습니다. Aside 가 켜져 있는지 확인하세요." % config.LIVE_TIMEOUT_S)
    finally:
        _last_open[0] = time.time()
        Path(path).unlink()
    line = next((x for x in p.stdout.splitlines() if x.startswith(MARK)), None)
    if line is None:
        tail = (p.stderr.strip() or p.stdout.strip())[-300:]
        raise LiveError("not_running", "Aside 에서 결과를 받지 못했습니다. Aside 앱이 켜져 있는지 확인하세요. (%s)" % tail)
    try:
        out = json.loads(line[len(MARK):])
    except ValueError:
        raise LiveError("bad_output", "Aside 결과를 읽을 수 없습니다(잘렸거나 깨짐).")
    if out.get("risk"):
        raise LiveError("risk", "빌리빌리 검증(캡차) 페이지가 나왔습니다. 우회하지 않고 멈춥니다. 브라우저에서 직접 확인한 뒤 다시 실행하세요.")
    if out.get("error") or not out.get("r"):
        raise LiveError("bad_output", "페이지를 읽지 못했습니다: %s" % (out.get("error") or "빈 결과"))
    return out["r"]


def search(keyword: str, days: int) -> List[Dict]:
    """최근 days 일 안에 올라온 검색 결과(조회순으로 정렬).

    빌리빌리는 일부 키워드에서 '조회순 + 기간' 을 함께 주면 기간을 무시한다(2026-12-02 실측: 英雄联盟 42개 중 10~14개,
    三角洲行动 6개만 14일 안. 原神 은 정상). 기본 정렬 + 기간은 지켜지므로 두 결과를 합치고, 게시일은 코드가 다시 확인한다.
    """
    now = int(time.time())
    begin = now - days * 86400
    found: Dict[str, Dict] = {}
    for order in ("&order=click", ""):
        url = "https://search.bilibili.com/video?keyword=%s%s&pubtime_begin_s=%d&pubtime_end_s=%d" % (
            quote(keyword, safe=""), order, begin, now)
        r = _run(SEARCH_JS, {"url": url})
        if not r.get("ready"):
            raise LiveError("bad_output", "검색 결과를 읽지 못했습니다(페이지 구조가 바뀌었거나 네트워크 문제).")
        for x in r["list"]:
            if BVID.match(str(x.get("bvid") or "")) and _int(x.get("pubdate")) >= begin:
                found.setdefault(x["bvid"], _search_row(x))
    if not found:
        raise LiveError("empty", "'%s' 검색 결과가 없습니다(최근 %d일)." % (keyword, days))
    return sorted(found.values(), key=lambda v: -v["view"])


def _int(v: Any) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def _search_row(x: Dict) -> Dict:
    pic = str(x.get("pic") or "")
    return {"bvid": x["bvid"], "title": re.sub(r"<[^>]+>", "", str(x.get("title") or "")), "description": str(x.get("description") or ""),
            "tags": [t.strip() for t in str(x.get("tag") or "").split(",") if t.strip()],
            "view": _int(x.get("play")), "like": _int(x.get("like")), "favorite": _int(x.get("favorites")),
            "reply": _int(x.get("review")), "danmaku": _int(x.get("danmaku")), "duration_sec": _duration(str(x.get("duration") or "")),
            "pubdate": _int(x.get("pubdate")) or None, "author": x.get("author"), "tname": x.get("typename"),
            "cover": ("https:" + pic) if pic.startswith("//") else pic}


def detail(bvid: str) -> Dict:
    """영상 페이지 하나. 자막이 없으면 subtitle 이 빈 목록."""
    if not BVID.match(bvid):
        raise ValueError("bvid 형식이 아닙니다: %r" % bvid)
    r = _run(DETAIL_JS, {"url": "https://www.bilibili.com/video/%s/" % bvid, "frames": list(FRAME_AT)})
    if r.get("none"):
        raise LiveError("bad_output", "%s: 영상 정보를 읽지 못했습니다(삭제·비공개일 수 있음)." % bvid)
    if r.get("bvid") != bvid:
        raise LiveError("bad_output", "%s: 다른 영상이 열렸습니다(%s)." % (bvid, r.get("bvid")))
    st = r.get("stat") or {}
    return {"bvid": bvid, "title": r.get("title") or "", "description": r.get("desc") or "", "tags": r.get("tags") or [],
            "duration_sec": _int(r.get("duration")), "pubdate": _int(r.get("pubdate")) or None, "author": r.get("author"),
            "mission_id": r.get("mission_id"), "cover": r.get("pic") or "", "pages": r.get("pages") or 1,
            **{k: _int(st.get(k)) for k in ("view", "like", "coin", "favorite", "share", "reply", "danmaku")},
            "login": bool(r.get("login")), "subtitle_langs": r.get("subtitle_langs") or [],
            "subtitle_lang": r.get("subtitle_lang"), "subtitle": r.get("subtitle") or [],
            "chapters": [c for c in r.get("chapters") or [] if c], "frames": r.get("frames") or [],
            "notes": [x for x in (r.get("subtitle_error"), r.get("frame_error")) if x]}


def cover_image(url: str) -> Optional[str]:
    """표지 축소판(jpeg, base64). 빌리빌리 이미지 서버만 열고 파일로 저장하지 않는다. 못 읽으면 None."""
    u = urlparse(url.replace("http://", "https://", 1))
    if u.scheme != "https" or not (u.hostname or "").endswith(".hdslb.com"):
        return None
    path = u.path.split("@")[0]
    try:
        req = urllib.request.Request("https://%s%s@480w_270h_1c.jpg" % (u.hostname, path), headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=config.HTTP_TIMEOUT) as resp:
            raw = resp.read(500_000)
    except OSError:
        return None
    return base64.b64encode(raw).decode("ascii") if raw[:2] == b"\xff\xd8" else None
