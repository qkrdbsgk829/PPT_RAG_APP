"""임베딩 계층. 질문/문서 임베딩은 반드시 여기를 거친다.

- local  : fastembed(ONNX)로 PC에서 직접 계산. API 키 불필요, 문서가 외부로 나가지 않음.
- openai : OpenAI 임베딩 API (OPENAI_API_KEY 필요).

검색용 모델은 질문(query)과 문서(passage)에 서로 다른 접두어를 붙여야 성능이 나온다.
fastembed는 접두어를 자동으로 붙이지 않으므로 LOCAL_MODELS 표에서 관리한다.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Iterable

from core import config


@dataclass(frozen=True)
class LocalModel:
    dim: int
    query_prefix: str = ""
    passage_prefix: str = ""


LOCAL_MODELS: dict[str, LocalModel] = {
    "google/embeddinggemma-300m": LocalModel(
        768, "task: search result | query: ", "title: none | text: "
    ),
    "intfloat/multilingual-e5-large": LocalModel(1024, "query: ", "passage: "),
    "Qwen/Qwen3-Embedding-0.6B-Q": LocalModel(
        1024, "Instruct: Given a question, retrieve relevant document passages\nQuery:", ""
    ),
    "sentence-transformers/paraphrase-multilingual-mpnet-base-v2": LocalModel(768),
}

OPENAI_DIMS = {"text-embedding-3-small": 1536, "text-embedding-3-large": 3072}


class EmbeddingError(RuntimeError):
    pass


def signature() -> str:
    """청크에 저장해 두는 임베딩 출처 표시. 모델이 바뀌면 재임베딩이 필요하다."""
    return f"{config.EMBEDDING_PROVIDER}:{config.EMBEDDING_MODEL}"


def dimension() -> int:
    return config.EMBEDDING_DIM


@lru_cache
def _local_model():
    try:
        from fastembed import TextEmbedding
    except ImportError as e:  # pragma: no cover
        raise EmbeddingError("fastembed가 설치되어 있지 않습니다: pip install fastembed") from e
    if config.EMBEDDING_MODEL not in LOCAL_MODELS:
        raise EmbeddingError(
            f"지원하지 않는 로컬 임베딩 모델: {config.EMBEDDING_MODEL} "
            f"(가능: {', '.join(LOCAL_MODELS)})"
        )
    # 최초 1회 모델 다운로드 후 캐시 사용
    return TextEmbedding(config.EMBEDDING_MODEL, cache_dir=str(config.EMBEDDING_CACHE_DIR))


@lru_cache
def _openai_client():
    if not config.OPENAI_API_KEY:
        raise EmbeddingError("EMBEDDING_PROVIDER=openai 인데 OPENAI_API_KEY가 비어 있습니다.")
    from openai import OpenAI

    return OpenAI(api_key=config.OPENAI_API_KEY)


def _local(texts: list[str], prefix: str, batch_size: int) -> list[list[float]]:
    model = _local_model()
    vecs = model.embed([prefix + t for t in texts], batch_size=batch_size)
    return [v.tolist() for v in vecs]


def _openai(texts: list[str]) -> list[list[float]]:
    client = _openai_client()
    out: list[list[float]] = []
    for i in range(0, len(texts), 100):
        resp = client.embeddings.create(model=config.EMBEDDING_MODEL, input=texts[i : i + 100])
        out += [d.embedding for d in resp.data]
    return out


def embed_passages(texts: Iterable[str], batch_size: int = 8) -> list[list[float]]:
    texts = [t or "" for t in texts]
    if not texts:
        return []
    if config.EMBEDDING_PROVIDER == "local":
        return _local(texts, LOCAL_MODELS[config.EMBEDDING_MODEL].passage_prefix, batch_size)
    if config.EMBEDDING_PROVIDER == "openai":
        return _openai(texts)
    raise EmbeddingError(f"알 수 없는 EMBEDDING_PROVIDER: {config.EMBEDDING_PROVIDER}")


def embed_query(text: str) -> list[float]:
    if config.EMBEDDING_PROVIDER == "local":
        return _local([text], LOCAL_MODELS[config.EMBEDDING_MODEL].query_prefix, 1)[0]
    if config.EMBEDDING_PROVIDER == "openai":
        return _openai([text])[0]
    raise EmbeddingError(f"알 수 없는 EMBEDDING_PROVIDER: {config.EMBEDDING_PROVIDER}")
