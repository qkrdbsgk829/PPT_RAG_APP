"""Neo4j 벡터 인덱스(chunk_embedding) 기반 청크 검색."""

from __future__ import annotations

from core.config import GLOBAL_PROJECT_ID
from core.graph.neo4j_client import run

_OVERFETCH = 4

# 전체 검색: 벡터 인덱스(근사 검색)
_QUERY_ALL = """
MATCH (node:Chunk)
  SEARCH node IN (VECTOR INDEX chunk_embedding FOR $embedding LIMIT $fetch) SCORE AS score
WITH node, score
MATCH (s:Source)-[:HAS_CHUNK]->(node)
WHERE s.status = 'approved'
""" + "RETURN {ret}"

# 프로젝트 범위 검색: 해당 프로젝트 청크만 정확 계산.
# (인덱스 상위 N개를 뽑은 뒤 거르면, 다른 프로젝트 자료가 많을 때 결과가 비는 문제가 있음)
# 점수는 인덱스와 같은 정규화 코사인 (1 + cos) / 2.
_QUERY_PROJECT = """
MATCH (s:Source)-[:HAS_CHUNK]->(node:Chunk)
WHERE s.project_id IN $project_ids AND s.status = 'approved' AND node.embedding IS NOT NULL
  AND size(node.embedding) = size($embedding)
WITH s, node, vector.similarity.cosine(node.embedding, $embedding) AS score
""" + "RETURN {ret}"

_RETURN = """ node.id AS id, node.legacy_chunk_id AS legacy_chunk_id, node.text AS text,
       node.locator AS locator, node.section AS section, node.image AS image,
       node.project_id AS project_id,
       s.id AS source_id, s.title AS source_title,
       coalesce(s.legacy_document, s.title) AS document,
       s.context_note AS context_note, s.category AS category, s.phase AS phase,
       score
ORDER BY score DESC
LIMIT $k
"""


def search_chunks(
    embedding: list[float],
    top_k: int = 5,
    project_id: str | None = None,
    include_global: bool = True,
) -> list[dict]:
    """질문 임베딩으로 승인된 Source의 청크를 검색한다.

    project_id=None 이면 전체 프로젝트, 지정하면 해당 프로젝트(+ _global)만.
    반환 형식은 기존 rag_core.retrieve_chunks 와 호환된다
    (chunk_id 는 레거시 id 가 있으면 그것을 사용 → 기존 그래프 하이라이트 유지).
    """
    project_ids = None
    if project_id:
        project_ids = [project_id] + ([GLOBAL_PROJECT_ID] if include_global else [])

    if project_ids:
        rows = run(_QUERY_PROJECT.format(ret=_RETURN), embedding=embedding, k=top_k, project_ids=project_ids)
    else:
        # 인덱스 결과 중 미승인 자료가 걸러질 수 있어 여유 있게 가져온다
        rows = run(_QUERY_ALL.format(ret=_RETURN), embedding=embedding, fetch=top_k * _OVERFETCH, k=top_k)
    return [
        {
            "score": r["score"],
            "chunk_id": r["legacy_chunk_id"] or r["id"],
            "document": r["document"],
            "text": r["text"],
            "metadata": {
                "neo4j_chunk_id": r["id"],
                "project_id": r["project_id"],
                "source_id": r["source_id"],
                "source_title": r["source_title"],
                "locator": r["locator"],
                "section": r["section"],
                "image": r["image"],
                "context_note": r["context_note"],
                "category": r["category"],
                "phase": r["phase"],
            },
        }
        for r in rows
    ]
