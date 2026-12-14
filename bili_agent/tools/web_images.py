"""웹 페이지에서 게임 화면을 찾아 내려받는 코드 (LLM 없음).

  페이지 → 그림 주소 + 설명(alt·캡션·바로 앞 제목과 문단·파일 이름) → 가장 큰 원본 → 열어서 크기 확인 → 같은 그림 합치기

지키는 것:
- 사이트마다 한 번에 하나씩 WEB_INTERVAL_S 초 간격. robots.txt 가 막은 곳은 열지 않고, REFUSALS 가 오면 그 사이트는 그만둔다.
- 요청에는 일반적인 프로그램 이름만 넣는다(쿠키·사용자 정보 없음).
- 주소는 웹에서 온 값이라 믿지 않는다: http(s) 만, 이 컴퓨터·집 안 네트워크 주소는 거절(넘겨진 주소도 다시 확인), 크기 한도.
- 받은 그림은 열어 본 뒤 JPEG 로 다시 저장한다. 받은 파일을 그대로 편집 프로그램에 넘기지 않는다.
"""
import html
import io
import ipaddress
import re
import socket
import threading
import time
import urllib.error
import urllib.request
import urllib.robotparser
import warnings
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import parse_qs, quote, unquote, urljoin, urlsplit

from PIL import Image

from .. import config

UA = "storyboard-image-finder/0.1 (finds game screenshots for one video script; slow, one request at a time)"
PAGE_BYTES, IMAGE_BYTES = 6_000_000, 40_000_000
MIN_W, MIN_H, RATIO = 900, 500, (0.8, 2.6)  # 1920×1080 화면에 크게 쓸 수 있는 것만
SAVE_W = 2560
REFUSALS = (401, 403, 412, 429, 567)  # 412·567 은 B站 계열이 자동 접속을 막을 때 쓰는 번호
DEADLINE_S, HOST_S = 120, 300  # 요청 하나의 전체 시간 / 한 사이트에서 받는 데 쓰는 시간(넘으면 그 사이트는 그만)
SAME = 4  # dHash 가 이만큼까지 다르면 같은 그림
_PROXY_NET = ipaddress.ip_network("198.18.0.0/15")  # 일부 프록시 프로그램이 모든 사이트에 붙이는 가짜 주소
_JUNK = re.compile(r"(?:^|[/_.-])(logo|avatar|gravatar|favicon|sprite|badge|emoji|loading|placeholder|pixel|icons?)(?:[/_.\d-]|$)|playwire|doubleclick", re.I)
_PIC = re.compile(r"\.(?:jpe?g|png|webp|avif)(?:$|[?#])", re.I)
_SIDE = {"nav", "footer", "aside"}
_HEAD = {"h1", "h2", "h3", "h4"}


class Blocked(Exception):
    """열지 않기로 한 주소 (robots, 거절한 사이트, 안전하지 않은 주소)."""


def check_public(url: str) -> None:
    p = urlsplit(url)
    if p.scheme not in ("http", "https") or not p.hostname or p.port not in (None, 80, 443):
        raise Blocked("주소 형식")
    for row in socket.getaddrinfo(p.hostname, 443, type=socket.SOCK_STREAM):
        ip = ipaddress.ip_address(row[4][0].split("%")[0])
        if not ip.is_global and not (ip.version == 4 and ip in _PROXY_NET):
            raise Blocked("내부 주소")


class _Redirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_public(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def ascii_url(url: str) -> str:
    """한자·공백이 든 주소를 요청할 수 있는 모양으로 (이미 %xx 인 것은 그대로)."""
    return quote(url, safe="%/:=&?~#+!$,;'@()*[]")


class Fetcher:
    """사이트마다 줄을 세워 천천히 받는다. 여러 스레드가 함께 써도 된다."""

    def __init__(self):
        self.opener = urllib.request.build_opener(_Redirect)
        self.locks: Dict[str, threading.Lock] = {}
        self.last: Dict[str, float] = {}
        self.robots: Dict[str, Any] = {}
        self.refused: Dict[str, str] = {}
        self.spent: Dict[str, float] = {}
        self.ok: set = set()  # 그림을 한 번이라도 제대로 준 사이트
        self.guard = threading.Lock()

    def _open(self, url: str, limit: int) -> Tuple[str, str, bytes]:
        host = urlsplit(url).netloc
        wait = self.last.get(host, 0) + config.WEB_INTERVAL_S - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        began = time.monotonic()
        try:
            check_public(url)
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,image/*;q=0.9,*/*;q=0.5"})
            end = began + min(DEADLINE_S, max(HOST_S - self.spent.get(host, 0), 1))
            with self.opener.open(req, timeout=20) as r:
                data = bytearray()
                # 한 번에 조금씩만 주는 사이트가 있다(2026-12-14 실측: 6분 넘게 안 끝남). timeout 은 '조용한 시간' 만 재므로 전체 시간을 따로 잰다
                while True:
                    part = r.read1(65536)
                    if not part:
                        break
                    data += part
                    if len(data) > limit:
                        raise Blocked("너무 큰 파일")
                    if time.monotonic() > end:
                        raise TimeoutError("너무 느림")
                return r.geturl(), r.headers.get("content-type") or "", bytes(data)
        finally:
            self.last[host] = time.monotonic()
            self.spent[host] = self.spent.get(host, 0) + self.last[host] - began
            if self.spent[host] >= HOST_S:
                self.refused.setdefault(host, "너무 느림")

    def _allowed(self, url: str) -> bool:
        p = urlsplit(url)
        base = "%s://%s" % (p.scheme, p.netloc)
        if base not in self.robots:
            rules: Optional[urllib.robotparser.RobotFileParser] = urllib.robotparser.RobotFileParser()
            try:
                rules.parse(self._open(base + "/robots.txt", 1_000_000)[2].decode("utf-8", "replace").splitlines())
            except urllib.error.HTTPError as exc:
                if exc.code in REFUSALS:
                    raise
                rules = None  # 규칙 파일이 없는 사이트
            self.robots[base] = rules
        rules = self.robots[base]
        return rules is None or rules.can_fetch(UA, url)

    def get(self, url: str, limit: int) -> Tuple[str, str, bytes]:
        url = ascii_url(url.split("#")[0])
        host = urlsplit(url).netloc
        with self.guard:
            lock = self.locks.setdefault(host, threading.Lock())
        with lock:
            if host in self.refused:
                raise Blocked(self.refused[host])
            try:
                if not self._allowed(url):
                    raise Blocked("robots.txt")
                got = self._open(url, limit)
                if got[1].startswith("image/"):
                    self.ok.add(host)
                return got
            except urllib.error.HTTPError as exc:
                if exc.code in REFUSALS:  # 들어오지 말라는 뜻 → 다른 방법으로 뚫지 않는다
                    self.refused[host] = "HTTP %d" % exc.code
                raise


# ── 페이지에서 그림 찾기 ─────────────────────────────────

def _srcset(value: str) -> List[Tuple[int, str]]:
    """(너비, 주소) 큰 것부터. '2x' 처럼 배율로 적힌 것은 너비를 모르므로 배율(1–4)이 그대로 들어간다."""
    out = [(int(float(m.group(2))), m.group(1).lstrip(",")) for m in re.finditer(r"(\S+)\s+(\d+(?:\.\d+)?)[wx](?:,|$)", value or "")]
    return sorted(out, reverse=True)


def bigger(url: str) -> List[str]:
    """작은 그림 주소 → 같은 그림의 더 큰 주소들(큰 것부터). 모르는 모양이면 빈 목록."""
    u = url.split("#")[0]
    if "/_next/image" in u:
        inner = parse_qs(urlsplit(u).query).get("url")
        return [urljoin(u, inner[0])] if inner else []
    bare = u.split("?")[0]
    m = re.match(r"(.*/thumb/.+)/(\d+)px-([^/]+)$", bare)  # 미디어위키: 원본이 그보다 작으면 404 가 오므로 차례로
    if m:
        return ["%s/%dpx-%s" % (m.group(1), w, m.group(3)) for w in (2560, 1920, 1280) if w > int(m.group(2))]
    if "/scale-to-width-down/" in u:
        return [re.sub(r"/scale-to-width-down/\d+", "", u)]
    if re.search(r"-\d{2,4}x\d{2,4}\.\w+$", bare):  # 워드프레스
        return [re.sub(r"-\d{2,4}x\d{2,4}(\.\w+)$", r"\1", bare)]
    if ".gamersky.com/" in u and re.search(r"_S\.\w+$", bare):
        return [re.sub(r"_S(\.\w+)$", r"\1", bare)]
    return []


def image_key(url: str) -> str:
    """크기만 다른 같은 그림은 같은 값."""
    big = bigger(url)
    u = unquote((big[0] if big else url).split("?")[0])
    m = re.match(r"(.*)/thumb/(.+)/\d+px-[^/]+$", u)
    return re.sub(r"^https?://", "", "%s/%s" % m.groups() if m else u).lower()


class _Images(HTMLParser):
    def __init__(self, base: str):
        super().__init__(convert_charrefs=True)
        self.base, self.title, self.heading, self.near = base, "", "", ""
        self.images: List[Dict] = []
        self.side, self.mute = 0, 0
        self.take: Optional[List] = None        # [무엇, 태그, 같은 태그 겹침 수, 글자들]
        self.link, self.anchor = "", []
        self.links: List[Tuple[str, str]] = []  # (주소, 보이는 글)
        self.wiki = False
        self.sources: List[Tuple[int, str]] = []
        self.figure: Optional[int] = None

    def handle_starttag(self, tag, attrs):
        a = {k: v or "" for k, v in attrs}
        cls = a.get("class", "")
        if tag in ("script", "style", "template"):
            self.mute += 1
        elif tag in _SIDE:
            self.side += 1
        elif tag == "a":
            self.link, self.anchor = a.get("href", ""), []
        elif tag == "figure":
            self.figure = len(self.images)
        elif tag == "picture":
            self.sources = []
        elif tag == "source":
            self.sources += _srcset(a.get("srcset") or a.get("data-srcset", ""))
        elif tag == "img":
            self._image(a)
        elif tag == "meta" and a.get("name") == "generator" and a.get("content", "").startswith("MediaWiki"):
            self.wiki = True
        elif tag == "meta" and a.get("property") == "og:image" and a.get("content"):
            self.images.append(self._row([a["content"]], 0, 0, "", lead=True))
        if self.take and self.take[1] == tag:
            self.take[2] += 1
        elif not self.take or self.take[0] == "near":  # 닫히지 않은 <p> 가 그 뒤의 캡션·제목을 삼키지 않게
            what = ("title" if tag == "title" else "heading" if tag in _HEAD else "caption"
                    if tag == "figcaption" or re.search(r"gallerytext|thumbcaption|wp-caption-text", cls) else "near" if tag == "p" else "")
            if what and not (what == "title" and self.title):
                self.take = [what, tag, 1, []]

    def handle_endtag(self, tag):
        if tag in ("script", "style", "template"):
            self.mute = max(0, self.mute - 1)
        elif tag in _SIDE:
            self.side = max(0, self.side - 1)
        elif tag == "a":
            text = re.sub(r"\s+", " ", "".join(self.anchor)).strip()
            if text and self.link and not self.side:
                self.links.append((urljoin(self.base, self.link).split("#")[0], text[:120]))
            self.link, self.anchor = "", []
        elif tag == "picture":
            self.sources = []
        if self.take and self.take[1] == tag:
            self.take[2] -= 1
            if self.take[2] == 0:
                what, text = self.take[0], re.sub(r"\s+", " ", "".join(self.take[3])).strip()[:300]
                self.take = None
                if what == "caption":
                    for im in self.images[self.figure if self.figure is not None else -1:]:
                        im["caption"] = im["caption"] or text
                elif text:
                    setattr(self, what, text)
        if tag == "figure":
            self.figure = None

    def handle_data(self, data):
        if self.link and not self.mute:
            self.anchor.append(data)
        if self.take and not self.mute:
            self.take[3].append(data)

    def _row(self, urls: List[str], w: int, h: int, alt: str, lead: bool = False) -> Dict:
        return {"urls": [urljoin(self.base, html.unescape(u.strip())) for u in urls if u.strip() and not u.strip().startswith("data:")],
                "w": w, "h": h, "alt": alt.strip()[:300], "caption": "", "heading": self.heading, "near": self.near, "side": bool(self.side), "lead": lead}

    def _image(self, a: Dict[str, str]) -> None:
        sets = sorted(_srcset(a.get("data-srcset") or a.get("data-lazy-srcset") or a.get("srcset", "")) + self.sources, reverse=True)
        plain = [a.get(k, "") for k in ("data-src", "data-lazy-src", "data-original", "src") if a.get(k)]
        num = lambda v: int(v) if str(v).isdigit() else 0  # noqa: E731
        direct = re.search(r"https?://[^?\s]+\.(?:jpe?g|png|webp|avif)$", self.link.split("?", 1)[-1] if "?http" in self.link else self.link)
        urls = [u for _, u in sets[:1]] + plain[:1] + ([direct.group(0)] if direct else [])
        if urls:
            row = self._row(urls, num(a.get("width")), num(a.get("height")), a.get("alt", ""))
            self.images.append(dict(row, max_w=max([w for w, _ in sets[:1]] + [row["w"]])))


def images_in(page_url: str, text: str) -> Tuple[str, List[Dict], Dict]:
    """(페이지 제목, 그림들, {links: 같은 사이트로 가는 링크, wiki: 미디어위키면 문서 주소의 앞부분}). 로고·머리 사진처럼 장면으로 쓸 수 없는 것은 뺀다."""
    p = _Images(page_url)
    try:
        p.feed(text)
    except Exception:  # 깨진 HTML 이면 거기까지 찾은 것만
        pass
    out: Dict[str, Dict] = {}
    for im in p.images:
        urls = [u for u in im.pop("urls") if u.startswith("http")]
        urls = list(dict.fromkeys([b for u in urls for b in bigger(u)] + urls))
        if not urls or re.search(r"\.(?:svg|gif)(?:$|\?)", urls[-1], re.I) or any(_JUNK.search(unquote(urlsplit(u).path)) for u in urls[-1:]):
            continue
        if 0 < im["w"] < 120:  # 글줄에 끼는 작은 표시
            continue
        small = not bigger(urls[-1]) and len(urls) == 1 and 0 < im.get("max_w", 0) < MIN_W * 0.6
        banner = im["w"] > 0 and im["h"] and not RATIO[0] <= im["w"] / im["h"] <= RATIO[1]
        if small or banner:
            continue
        if im["lead"] and not im["alt"]:
            im["alt"] = p.title
        im.update(urls=urls, page_url=page_url, page_title=p.title, name=unquote(urlsplit(urls[0]).path.rsplit("/", 1)[-1]))
        old = out.get(image_key(urls[0]))
        if old is None:
            out[image_key(urls[0])] = im
        else:  # 본문과 '관련 글' 에 같은 그림이 있으면 설명은 합치고 본문에 있던 것으로 본다
            for k in ("alt", "caption"):
                old[k] = old[k] or im[k]
            if old["lead"] or (old["side"] and not im["side"]):
                old.update({k: im[k] for k in ("heading", "near", "side", "lead")})
            old["urls"] = list(dict.fromkeys(old["urls"] + urls))
    host = urlsplit(page_url).netloc
    links = {u: t for u, t in p.links if urlsplit(u).netloc == host and "?" not in u and ":" not in urlsplit(u).path and u != page_url}
    return p.title, list(out.values()), {"links": list(links.items()), "wiki": page_url.split("?")[0].rsplit("/", 1)[0] + "/" if p.wiki else ""}


def read_pages(urls: Iterable[str], fetcher: Fetcher) -> List[Dict]:
    """페이지를 열어 그림 목록을 만든다. 못 연 페이지는 error 에 이유를 남긴다."""
    def one(url: str) -> Dict:
        try:
            final, kind, data = fetcher.get(url, PAGE_BYTES)
            if "html" not in kind:
                raise Blocked("웹 페이지가 아님")
            m = re.search(rb"charset=[\"']?([\w-]+)", data[:3000])
            try:
                text = data.decode(m.group(1).decode() if m else "utf-8", "replace")
            except LookupError:
                text = data.decode("utf-8", "replace")
            title, images, more = images_in(final, text)
            return dict(more, url=url, title=title, images=images, error="")
        except Exception as exc:
            return {"url": url, "title": "", "images": [], "links": [], "wiki": "", "error": "HTTP %s" % exc.code if isinstance(exc, urllib.error.HTTPError) else str(exc)[:80] or type(exc).__name__}
    urls = list(dict.fromkeys(urls))
    with ThreadPoolExecutor(8) as pool:
        return list(pool.map(one, urls))


def drop_refused(pages: List[Dict], fetcher: Fetcher) -> None:
    """글은 보여 주지만 그림은 내려받지 못하게 한 사이트가 있다(2026-12-14 실측). 그림 서버마다 한 장씩 받아 보고, 거절하면 그 그림들을 뺀다."""
    first: Dict[str, str] = {}
    for p in pages:
        for im in p["images"]:
            first.setdefault(urlsplit(im["urls"][0]).netloc, im["urls"][0])

    def probe(url: str) -> None:
        try:
            fetcher.get(url, IMAGE_BYTES)
        except Exception:
            pass
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(probe, [u for h, u in first.items() if h not in fetcher.ok]))
    refused = {h for h in first if h in fetcher.refused}
    for p in pages:
        had = len(p["images"])
        p["images"] = [im for im in p["images"] if urlsplit(im["urls"][0]).netloc not in refused]
        if had and not p["images"]:
            p["error"] = "图片不让下载"


# ── 내려받기·확인·중복 ────────────────────────────────────

def open_image(data: bytes) -> Image.Image:
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        im = Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP", "AVIF"))
        im.load()
    return im.convert("RGB")


def dhash(im: Image.Image) -> int:
    g = im.convert("L").resize((17, 16), Image.Resampling.LANCZOS)
    px = g.tobytes()
    return sum(1 << (y * 16 + x) for y in range(16) for x in range(16) if px[y * 17 + x] > px[y * 17 + x + 1])


def download(rows: List[Dict], folder: Path, fetcher: Fetcher) -> List[Dict]:
    """후보를 받아 folder 에 JPEG 로 저장하고, 같은 그림은 큰 것 하나만 남긴다. 순서는 rows 그대로(앞이 중요)."""
    folder.mkdir(parents=True, exist_ok=True)

    def one(row: Dict) -> Optional[Dict]:
        best = None
        for url in row["urls"][:4]:
            try:
                im = open_image(fetcher.get(url, IMAGE_BYTES)[2])
            except Blocked:
                return None
            except Exception:
                continue
            if best is None or im.width > best[1].width:
                best = (url, im)
            if im.width >= 1280:  # 큰 주소부터 시도하므로 충분히 크면 끝
                break
        if best is None:
            return None
        url, im = best
        if im.width < MIN_W or im.height < MIN_H or not RATIO[0] <= im.width / im.height <= RATIO[1]:
            return None
        if im.width > SAVE_W:
            im = im.resize((SAVE_W, round(im.height * SAVE_W / im.width)), Image.Resampling.LANCZOS)
        return dict(row, url=url, im=im, hash=dhash(im))

    with ThreadPoolExecutor(8) as pool:
        got = [r for r in pool.map(one, rows) if r]
    kept: List[Dict] = []
    for r in got:
        same = next((k for k in kept if bin(k["hash"] ^ r["hash"]).count("1") <= SAME), None)
        if same is None:
            kept.append(r)
            continue
        same.setdefault("also", []).append({"page_url": r["page_url"], "alt": r["alt"], "caption": r["caption"]})
        if r["im"].width > same["im"].width * 1.2:
            same.update({k: r[k] for k in ("im", "url", "hash")})
    for i, r in enumerate(kept, 1):
        r["id"] = "I%02d" % i
        r["file"] = r["id"] + ".jpg"
        im = r.pop("im")
        r["w"], r["h"] = im.size
        im.save(folder / r["file"], quality=92, subsampling=0)
        del r["hash"]
    return kept


def thumb(path: Path, width: int) -> bytes:
    with Image.open(path) as im:
        im = im.convert("RGB")
        if im.width > width:
            im = im.resize((width, round(im.height * width / im.width)), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=82)
    return buf.getvalue()


# ── 글로 어울림 재기 ──────────────────────────────────────
_STOP = set("the and for with from that this are was its his her you your can how what when into onto out off has have not all one two who image images photo "
            "screenshot screenshots official game games png jpg jpeg webp www com https http".split())


def words(text: str) -> set:
    """영어는 낱말(RainyDayFund → rainy day fund), 한자는 두 글자씩."""
    t = re.sub(r"(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", str(text or ""))
    out = set()
    for w in re.findall(r"[a-z0-9]{3,}|\d+", t.lower()):
        w = w[:-1] if w.endswith("s") and not w.endswith("ss") and len(w) > 4 else w
        if w not in _STOP:
            out.add(w)
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", t):
        out.update(run[i:i + 2] for i in range(len(run) - 1))
    return out


def context(row: Dict) -> str:
    return " ".join(str(row.get(k) or "") for k in ("alt", "caption", "name", "heading")) + " " + str(row.get("near") or "")[:160]
