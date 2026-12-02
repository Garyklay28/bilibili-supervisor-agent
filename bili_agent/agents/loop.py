"""Claude API 호출과 공용 tool-use 루프 (슈퍼바이저·워커가 같은 루프를 쓴다).

- Anthropic 공식 Python SDK(anthropic)의 messages API 를 직접 사용한다(프레임워크 없음).
- 종료 조건: 지정한 '종료 도구'(submit_findings / submit_report)가 호출되면 끝.
- 모델이 도구 없이 대화를 끝내면 한 번 더 제출을 요청한다(강제 tool_choice 는 이 모델에서 400).
"""
import copy
import json
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import anthropic

from .. import config
from ..workspace import Workspace

FALLBACK_BETA = "server-side-fallback-2026-07-01"


class LLM:
    """얇은 래퍼: 모델·토큰·거절 시 대체 모델 설정을 한곳에 모은다."""

    def __init__(self, client: Optional[anthropic.Anthropic] = None):
        self.client = client or anthropic.Anthropic()

    def create(self, system: str, messages: List[Dict], tools: List[Dict], agent: str = "", multi_turn: bool = False):
        kwargs: Dict[str, Any] = dict(model=config.MODEL, max_tokens=config.MAX_TOKENS, messages=messages, tools=tools,
                                      # 도구·시스템 프롬프트는 같은 에이전트가 다시 불릴 때마다 같다 → 캐시
                                      system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}] if system else "")
        if multi_turn:  # 도구를 쓰는 루프는 턴마다 앞 대화를 통째로 다시 보낸다 → 마지막 블록까지 자동 캐시
            kwargs["cache_control"] = {"type": "ephemeral"}
        if config.EFFORT.get(agent):
            kwargs["output_config"] = {"effort": config.EFFORT[agent]}
        if config.ENABLE_REFUSAL_FALLBACK:
            # 안전 분류기가 거절하면 서버가 같은 요청을 대체 모델로 다시 실행한다.
            kwargs.update(betas=[FALLBACK_BETA], fallbacks="default")
        # 분镜표가 든 기획안은 길다(2026-12-03 실측: 16000 에서 잘림). 긴 출력은 스트리밍으로 받아야 시간 초과가 없다.
        with self.client.beta.messages.stream(**kwargs) as stream:
            return stream.get_final_message()


def run_tool_loop(
    llm: LLM,
    ws: Workspace,
    agent_name: str,
    system: str,
    tools: List[Dict],
    handlers: Dict[str, Callable[..., Dict]],
    first_message: str,
    terminal_tool: str,
    max_steps: int,
    terminal_check: Optional[Callable[[Dict], Optional[str]]] = None,
    on_response: Optional[Callable[[Any], None]] = None,
    multi_turn: Optional[bool] = None,
) -> Tuple[Optional[Dict], List[str]]:
    """도구 호출 루프. (종료 도구의 입력, 경고 목록)을 돌려준다. on_response: 응답마다 부르는 함수(서버 도구 결과 모으기).

    terminal_check 가 오류 문자열을 돌려주면 제출을 거부하고(is_error) 모델에게 고치게 한다.
    """
    messages: List[Dict] = [{"role": "user", "content": first_message}]
    warnings: List[str] = []
    nudged = False
    for step in range(max_steps):
        t0 = time.time()
        try:
            resp = llm.create(system, messages, tools, agent=agent_name, multi_turn=bool(handlers) if multi_turn is None else multi_turn)
        except anthropic.RateLimitError as exc:
            warnings.append("%s: 요청 한도 초과(429) - %s" % (agent_name, exc))
            ws.log(agent_name, "api_error", "429", ok=False)
            return None, warnings
        except anthropic.APIStatusError as exc:
            warnings.append("%s: API 오류 %s - %s" % (agent_name, exc.status_code, exc.message))
            ws.log(agent_name, "api_error", str(exc.status_code), ok=False)
            return None, warnings
        except anthropic.APIConnectionError as exc:
            warnings.append("%s: 네트워크 오류 - %s" % (agent_name, exc))
            ws.log(agent_name, "api_error", "connection", ok=False)
            return None, warnings
        in_tok, out_tok, cached = _record_usage(ws, resp, agent_name)
        ws.log(agent_name, "llm_turn", "step=%d stop=%s %.1fs in=%d cached=%d out=%d" % (
            step + 1, resp.stop_reason, time.time() - t0, in_tok, cached, out_tok))

        if resp.stop_reason == "refusal":
            warnings.append("%s: 모델이 요청을 거절함(refusal)" % agent_name)
            return None, warnings

        if resp.stop_reason == "max_tokens":  # 잘린 도구 입력을 완성된 제출로 받지 않는다
            warnings.append("%s: 출력이 max_tokens(%d)에서 잘림" % (agent_name, config.MAX_TOKENS))
            return None, warnings

        if on_response:
            on_response(resp)
        messages.append({"role": "assistant", "content": resp.content})
        if resp.stop_reason == "pause_turn":  # 서버 도구(웹 검색)가 길어져 쉬는 것 — 그대로 다시 보내면 이어진다
            continue
        tool_uses = [b for b in resp.content if b.type == "tool_use"]

        if not tool_uses:
            if nudged:
                warnings.append("%s: 결과를 제출하지 않고 종료(stop=%s)" % (agent_name, resp.stop_reason))
                return None, warnings
            nudged = True
            messages.append({"role": "user", "content":
                             "아직 `%s` 도구를 호출하지 않았습니다. 지금 `%s`로 결과를 제출하세요." % (terminal_tool, terminal_tool)})
            continue

        results, terminal_input = [], None
        for tu in tool_uses:
            if tu.name == terminal_tool:
                problem = terminal_check(dict(tu.input)) if terminal_check else None
                if problem:
                    results.append({"type": "tool_result", "tool_use_id": tu.id, "is_error": True,
                                    "content": "제출 거부: " + problem})
                    ws.log(agent_name, "submit_rejected", problem, ok=False)
                    continue
                terminal_input = dict(tu.input)
                results.append({"type": "tool_result", "tool_use_id": tu.id, "content": "제출 완료"})
                ws.log(agent_name, "submit", tu.name)
                continue
            results.append(_execute(ws, agent_name, handlers, tu))
        if terminal_input is not None:
            return terminal_input, warnings
        # 병렬 도구 호출 결과는 하나의 user 메시지로 함께 돌려준다.
        messages.append({"role": "user", "content": results})

    warnings.append("%s: 최대 단계(%d) 도달" % (agent_name, max_steps))
    return None, warnings


USAGE_KEYS = ("llm_calls", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "web_searches")  # input_tokens 는 캐시까지 합친 전체 입력


def _record_usage(ws: Workspace, resp, agent: str) -> Tuple[int, int, int]:
    """토큰 사용량을 전체·에이전트별로 누적한다(비용 확인용)."""
    get = lambda k: getattr(getattr(resp, "usage", None), k, 0) or 0  # noqa: E731
    read, write, out_tok = get("cache_read_input_tokens"), get("cache_creation_input_tokens"), get("output_tokens")
    in_tok = get("input_tokens") + read + write
    searches = getattr(getattr(getattr(resp, "usage", None), "server_tool_use", None), "web_search_requests", 0) or 0
    total = ws.cache.setdefault("usage", {})
    for t in (total, total.setdefault("by_agent", {}).setdefault(agent, {})):
        for k, n in zip(USAGE_KEYS, (1, in_tok, out_tok, read, write, searches)):
            t[k] = t.get(k, 0) + n
    return in_tok, out_tok, read


def _cost(u: Dict) -> Optional[float]:
    price = config.PRICE_PER_MTOK.get(config.MODEL)
    if not price:
        return None
    read, write = u.get("cache_read_tokens", 0), u.get("cache_write_tokens", 0)
    plain = u["input_tokens"] - read - write
    eq_in = plain + write * config.CACHE_WRITE_X + read * config.CACHE_READ_X.get(config.MODEL, 0.1)
    return round(eq_in / 1e6 * price[0] + u["output_tokens"] / 1e6 * price[1] + u.get("web_searches", 0) * config.WEB_SEARCH_USD, 4)


def usage_with_cost(ws: Workspace) -> Dict:
    u = copy.deepcopy(ws.cache.get("usage") or {})
    for k in USAGE_KEYS[:3]:
        u.setdefault(k, 0)
    cost = _cost(u)
    if cost is not None:
        u.update(model=config.MODEL, estimated_cost_usd=cost)
        for a in u.get("by_agent", {}).values():
            a["estimated_cost_usd"] = _cost(a)
    return u


def over_budget(ws: Workspace) -> bool:
    return (usage_with_cost(ws).get("estimated_cost_usd") or 0) >= config.PLAN_BUDGET_USD


def _execute(ws: Workspace, agent_name: str, handlers: Dict[str, Callable[..., Dict]], tu) -> Dict:
    handler = handlers.get(tu.name)
    args = dict(tu.input or {})
    if handler is None:
        content, is_error = "알 수 없는 도구: %s" % tu.name, True
    else:
        try:
            content, is_error = json.dumps(handler(ws, **args), ensure_ascii=False, default=str), False
        except Exception as exc:  # 도구 오류는 모델에게 돌려줘 스스로 복구하게 한다
            content, is_error = "도구 실행 오류: %s: %s" % (type(exc).__name__, exc), True
    ws.log(agent_name, "tool:" + tu.name, json.dumps(args, ensure_ascii=False), ok=not is_error)
    block = {"type": "tool_result", "tool_use_id": tu.id, "content": content}
    if is_error:
        block["is_error"] = True
    return block
