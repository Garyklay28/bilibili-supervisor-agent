"""사람 승인 요청을 n8n 에 보내고 결과를 읽는 얇은 클라이언트 (n8n/ 폴더의 워크플로 2개와 짝).

- 결과를 만드는 길은 n8n 양식 제출뿐이다. 이 모듈은 '읽기'만 하고, LLM 도구로 노출하지 않는다.
- 나중에 웹사이트 승인 화면으로 바꿀 때는 submit / status 두 함수만 바꾸면 된다.
"""
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Optional

from .. import config

HEADER = "X-Bili-Review-Key"
_LOCAL = ("localhost", "127.0.0.1", "::1", "host.docker.internal")


class ReviewUnavailable(RuntimeError):
    """n8n 에 연결할 수 없음 → 승인된 것으로 치지 않고 멈춘다(fail closed)."""


class ReviewClient:
    def __init__(self, base_url: Optional[str] = None, secret: Optional[str] = None):
        self.base = (base_url or config.REVIEW_URL).rstrip("/")
        self.secret = secret or config.REVIEW_SECRET
        u = urllib.parse.urlparse(self.base)
        if u.scheme != "https" and u.hostname not in _LOCAL:
            raise ReviewUnavailable("BILI_REVIEW_URL 은 로컬이 아니면 https 여야 합니다 (비밀값이 평문으로 나가지 않도록)")
        if not self.secret:
            raise ReviewUnavailable("BILI_REVIEW_SECRET 이 없습니다. n8n/setup_local.sh 를 먼저 실행하세요.")

    def _call(self, path: str, body: Optional[Dict] = None) -> Dict[str, Any]:
        req = urllib.request.Request(self.base + path, headers={HEADER: self.secret, "Content-Type": "application/json"},
                                     data=json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as exc:
            raise ReviewUnavailable("n8n 응답 %s (%s)" % (exc.code, path)) from exc
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise ReviewUnavailable("n8n 에 연결할 수 없음: %s" % exc) from exc

    def submit(self, payload: Dict) -> str:
        """승인 요청 등록 → 사람이 열 양식 주소."""
        url = self._call("/webhook/bili-review", payload).get("form_url")
        if not url:
            raise ReviewUnavailable("n8n 이 양식 주소를 돌려주지 않았습니다")
        return url

    def status(self, review_id: str) -> Dict[str, Any]:
        return self._call("/webhook/bili-review-status?" + urllib.parse.urlencode({"review_id": review_id}))

    def wait(self, review_id: str, minutes: float, poll_s: float) -> Optional[Dict[str, Any]]:
        """답이 올 때까지 기다린다. 시간 안에 없으면 None.

        조회 1번 = n8n 실행 1회(클라우드는 월 실행 횟수 제한)라서 간격을 최대 60초까지 늘려 간다.
        """
        deadline = time.time() + minutes * 60
        while True:
            r = self.status(review_id)
            if r.get("status") in ("decided", "expired"):
                return r
            if time.time() >= deadline:
                return None
            time.sleep(min(poll_s, max(deadline - time.time(), 0.05)))
            poll_s = min(poll_s * 1.5, max(poll_s, 60.0))
