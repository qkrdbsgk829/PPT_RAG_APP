"""Claude 호출 래퍼.

모든 LLM 호출은 이 모듈을 거친다. 역할(task)별 모델/effort는 core.config.LLM_TASKS 참고.

    from core.llm import chat, chat_json
    text = chat(system_prompt, user_prompt, task="answer")
    data = chat_json(system_prompt, user_prompt, task="route", fallback={...})

user 인자에는 문자열 또는 Claude content block 리스트(이미지/PDF 포함)를 넘길 수 있다.
"""

from __future__ import annotations

import json
import logging
import re
from functools import lru_cache
from typing import Any

import anthropic

from core.config import LLM_FALLBACKS_ENABLED, LLM_TASKS, TaskProfile

logger = logging.getLogger(__name__)

FALLBACK_BETA = "server-side-fallback-2026-07-01"
REFUSAL_MESSAGE = "요청이 모델 안전 정책에 의해 처리되지 않았습니다. 질문을 바꿔 다시 시도해 주세요."


class LLMRefusal(RuntimeError):
    """모델(및 fallback 체인)이 요청을 거절한 경우."""


@lru_cache
def get_client() -> anthropic.Anthropic:
    # ANTHROPIC_API_KEY 또는 `ant auth login` 프로필을 자동으로 사용
    return anthropic.Anthropic()


def _profile(task: str) -> TaskProfile:
    if task not in LLM_TASKS:
        raise ValueError(f"Unknown LLM task '{task}'. Use one of {list(LLM_TASKS)}")
    return LLM_TASKS[task]


def _request(system: str, user: str | list[dict], task: str) -> anthropic.types.beta.BetaMessage:
    p = _profile(task)
    content = user if isinstance(user, list) else [{"type": "text", "text": user}]
    kwargs: dict[str, Any] = dict(
        model=p.model,
        max_tokens=p.max_tokens,
        system=system,
        messages=[{"role": "user", "content": content}],
        output_config={"effort": p.effort},
    )
    if LLM_FALLBACKS_ENABLED:
        kwargs["betas"] = [FALLBACK_BETA]
        kwargs["fallbacks"] = "default"

    # 긴 출력에도 타임아웃이 나지 않도록 항상 스트리밍 후 최종 메시지를 조립
    with get_client().beta.messages.stream(**kwargs) as stream:
        message = stream.get_final_message()

    if message.stop_reason == "refusal":
        category = getattr(message.stop_details, "category", None) if message.stop_details else None
        logger.warning("Claude refusal (task=%s, category=%s, id=%s)", task, category, message.id)
        raise LLMRefusal(category or "refusal")
    if message.stop_reason == "max_tokens":
        logger.warning("Claude output truncated at max_tokens (task=%s, id=%s)", task, message.id)
    return message


def chat(system: str, user: str | list[dict], task: str = "answer") -> str:
    """텍스트 응답을 반환한다. 거절 시 안내 문구를 반환한다."""
    try:
        message = _request(system, user, task)
    except LLMRefusal:
        return REFUSAL_MESSAGE
    return "".join(b.text for b in message.content if b.type == "text").strip()


_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def parse_json(raw: str) -> Any:
    """LLM 출력에서 JSON 객체/배열을 추출한다. 실패 시 ValueError."""
    raw = (raw or "").strip()
    fenced = _FENCE.search(raw)
    if fenced:
        raw = fenced.group(1).strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass
    # 앞뒤 설명문이 붙은 경우: 첫 { 또는 [ 부터 마지막 } 또는 ] 까지
    starts = [i for i in (raw.find("{"), raw.find("[")) if i != -1]
    if starts:
        start = min(starts)
        end = max(raw.rfind("}"), raw.rfind("]"))
        if end > start:
            return json.loads(raw[start : end + 1])
    raise ValueError("No JSON found in LLM output")


def chat_json(system: str, user: str | list[dict], task: str = "route", fallback: Any = None) -> Any:
    """JSON 응답을 파싱해 반환한다. 거절/파싱 실패 시 fallback."""
    system = system.rstrip() + "\n\n응답은 설명 없이 JSON만 출력한다."
    try:
        message = _request(system, user, task)
    except LLMRefusal:
        return fallback
    raw = "".join(b.text for b in message.content if b.type == "text")
    try:
        return parse_json(raw)
    except ValueError:
        logger.warning("JSON parse failed (task=%s): %s", task, raw[:300])
        return fallback
