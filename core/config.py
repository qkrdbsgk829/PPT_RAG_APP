"""앱 전역 설정. 모든 모델명/경로/접속정보는 여기서만 읽는다."""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml
from dotenv import load_dotenv

load_dotenv()

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT_DIR / "config"


def _env(name: str, default: str | None = None) -> str | None:
    value = os.getenv(name)
    return value if value not in (None, "") else default


# ------------------------------------------------------------
# LLM (Claude)
# ------------------------------------------------------------
# 역할(task)별로 모델과 effort를 분리한다. 기본은 전부 Claude Opus 5.5이고,
# effort로 비용·속도를 조절한다. 대량 추출 비용이 부담되면
# LLM_MODEL_EXTRACT=claude-haiku-5-5 처럼 역할별로 바꿀 수 있다.
DEFAULT_MODEL = "claude-opus-5-5"


@dataclass(frozen=True)
class TaskProfile:
    model: str
    effort: str        # low | medium | high | xhigh | max
    max_tokens: int


def _profile(task: str, effort: str, max_tokens: int) -> TaskProfile:
    key = task.upper()
    return TaskProfile(
        model=_env(f"LLM_MODEL_{key}", _env("LLM_MODEL", DEFAULT_MODEL)),
        effort=_env(f"LLM_EFFORT_{key}", effort),
        max_tokens=int(_env(f"LLM_MAX_TOKENS_{key}", str(max_tokens))),
    )


LLM_TASKS: dict[str, TaskProfile] = {
    # 라우팅/판정/질문 재작성: 짧은 JSON, 빠르게
    "route": _profile("route", "low", 16000),
    # 파일 분류, 스키마/엔티티 추출: 정확도 중요, 대량 처리
    "extract": _profile("extract", "medium", 32000),
    # 일반 RAG 답변
    "answer": _profile("answer", "medium", 32000),
    # 컨설턴트 분석·인사이트·브리프: 깊이 우선
    "consult": _profile("consult", "high", 64000),
}

# 정책상 거절 시 서버가 대체 모델로 자동 재시도 (Claude API 전용 beta)
LLM_FALLBACKS_ENABLED = _env("LLM_FALLBACKS", "on").lower() != "off"

# ------------------------------------------------------------
# Embedding — Claude는 임베딩 API가 없으므로 별도 제공자 사용
# ------------------------------------------------------------
# 기본은 로컬 모델(fastembed): API 키가 필요 없고 문서가 PC 밖으로 나가지 않는다.
# OpenAI로 되돌리려면 EMBEDDING_PROVIDER=openai (+ OPENAI_API_KEY).
# 모델을 바꾸면 `python -m scripts.reembed_chunks` 로 청크를 다시 임베딩해야 한다.
_DEFAULT_EMBEDDING_MODEL = {
    "local": "intfloat/multilingual-e5-large",   # 2026-12-22 비교 평가로 선정
    "openai": "text-embedding-3-small",
}
_DEFAULT_EMBEDDING_DIM = {
    "google/embeddinggemma-300m": 768,
    "intfloat/multilingual-e5-large": 1024,
    "Qwen/Qwen3-Embedding-0.6B-Q": 1024,
    "sentence-transformers/paraphrase-multilingual-mpnet-base-v2": 768,
    "text-embedding-3-small": 1536,
    "text-embedding-3-large": 3072,
}
EMBEDDING_PROVIDER = _env("EMBEDDING_PROVIDER", "local").lower()
EMBEDDING_MODEL = _env("EMBEDDING_MODEL", _DEFAULT_EMBEDDING_MODEL.get(EMBEDDING_PROVIDER, ""))
EMBEDDING_DIM = int(_env("EMBEDDING_DIM", str(_DEFAULT_EMBEDDING_DIM.get(EMBEDDING_MODEL, 768))))
EMBEDDING_CACHE_DIR = Path(_env("EMBEDDING_CACHE_DIR", str(ROOT_DIR / ".models")))
OPENAI_API_KEY = _env("OPENAI_API_KEY")

# ------------------------------------------------------------
# Neo4j
# ------------------------------------------------------------
NEO4J_URI = _env("NEO4J_URI", "bolt://localhost:7687")
NEO4J_USERNAME = _env("NEO4J_USERNAME", "neo4j")
NEO4J_PASSWORD = _env("NEO4J_PASSWORD")
NEO4J_DATABASE = _env("NEO4J_DATABASE", "neo4j")

# ------------------------------------------------------------
# 파일 저장소
# ------------------------------------------------------------
def _root_path(value: str) -> Path:
    """상대 경로는 실행 위치가 아니라 repo 루트 기준으로 해석한다."""
    p = Path(value).expanduser()
    return p if p.is_absolute() else (ROOT_DIR / p).resolve()


# 기본: repo 안의 workspace/ (gitignore 대상).
# 나중에 다른 위치로 옮길 때는 scripts/move_workspace.py 로 복사·검증 후
# .env 의 WORKSPACE_DIR 만 바꾸면 된다. DB에는 workspace 기준 상대 경로만 저장된다.
WORKSPACE_DIR = _root_path(_env("WORKSPACE_DIR", "workspace"))
GLOBAL_PROJECT_ID = "_global"

TAVILY_API_KEY = _env("TAVILY_API_KEY")


@lru_cache
def load_yaml(name: str) -> dict:
    with open(CONFIG_DIR / name, encoding="utf-8") as f:
        return yaml.safe_load(f)


def source_taxonomy() -> dict:
    return load_yaml("source_taxonomy.yaml")


def core_schema() -> dict:
    return load_yaml("core_schema.yaml")
