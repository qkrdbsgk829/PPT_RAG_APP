"""모든 Chunk를 현재 임베딩 설정(core/config.py)으로 다시 임베딩하고 벡터 인덱스를 재생성한다.

임베딩 모델/차원을 바꾼 뒤 한 번 실행한다. 그래프·검토함 데이터는 건드리지 않는다.

    python -m scripts.reembed_chunks            # 모델이 다른 청크만
    python -m scripts.reembed_chunks --all      # 전부 다시
    python -m scripts.reembed_chunks --check    # 상태만 확인
"""

from __future__ import annotations

import argparse
import time

from core import embedding as emb
from core.graph.neo4j_client import run, schema_statements

INDEX = "chunk_embedding"
BATCH = 32


def index_dimension() -> int | None:
    rows = run(
        "SHOW VECTOR INDEXES YIELD name, options WHERE name = $n RETURN options AS o", n=INDEX
    )
    if not rows:
        return None
    cfg = rows[0]["o"].get("indexConfig", {})
    return cfg.get("vector.dimensions")


def status() -> dict:
    rows = run(
        """MATCH (c:Chunk)
           RETURN coalesce(c.embedding_model, CASE WHEN c.embedding IS NULL THEN 'none' ELSE 'unknown' END) AS model,
                  count(*) AS n"""
    )
    return {
        "signature": emb.signature(),
        "dim": emb.dimension(),
        "index_dim": index_dimension(),
        "chunks_by_model": {r["model"]: r["n"] for r in rows},
    }


def recreate_index() -> None:
    run(f"DROP INDEX {INDEX} IF EXISTS")
    for stmt in schema_statements():
        if INDEX in stmt:
            run(stmt)
    run("CALL db.awaitIndexes(300)")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true", help="모델이 같아도 전부 다시 임베딩")
    ap.add_argument("--check", action="store_true", help="상태만 출력")
    args = ap.parse_args()

    before = status()
    print("현재:", before)
    if args.check:
        return

    sig = emb.signature()
    where = "" if args.all else "WHERE c.embedding_model IS NULL OR c.embedding_model <> $sig"
    todo = run(f"MATCH (c:Chunk) {where} RETURN c.id AS id, c.text AS text ORDER BY c.id", sig=sig)
    print(f"다시 임베딩할 청크: {len(todo)}개 ({sig}, dim={emb.dimension()})")

    t0 = time.time()
    for i in range(0, len(todo), BATCH):
        part = todo[i : i + BATCH]
        vecs = emb.embed_passages([r["text"] for r in part])
        bad = [len(v) for v in vecs if len(v) != emb.dimension()]
        if bad:
            raise SystemExit(f"차원 불일치: 설정 {emb.dimension()} / 모델 출력 {bad[0]} → EMBEDDING_DIM 확인")
        run(
            """UNWIND $rows AS r
               MATCH (c:Chunk {id: r.id})
               SET c.embedding = r.v, c.embedding_model = $sig""",
            rows=[{"id": r["id"], "v": v} for r, v in zip(part, vecs)],
            sig=sig,
        )
        print(f"  {min(i + BATCH, len(todo))}/{len(todo)}  ({time.time() - t0:.0f}s)", flush=True)

    # 차원이 다른 벡터는 인덱스에 들어가지 않으므로, 차원이 바뀌었을 때만 인덱스를 다시 만든다
    if before["index_dim"] != emb.dimension():
        print(f"벡터 인덱스 재생성 (dim {before['index_dim']} → {emb.dimension()})")
        recreate_index()

    print("완료:", status())


if __name__ == "__main__":
    main()
