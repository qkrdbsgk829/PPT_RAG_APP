"""기존 PPT1~3 데이터(JSON)를 새 Core 스키마로 Neo4j에 이관한다.

    python -m scripts.migrate_legacy_ppt            # 이관 (프로젝트가 이미 있으면 중단)
    python -m scripts.migrate_legacy_ppt --reset    # 기존 legacy-ppt 프로젝트 데이터를 지우고 다시 이관

이관 정책 (docs/design/02_graph_schema.md §기존 데이터 마이그레이션)
- Document              -> Source (format=PPTX) + FILE_CLASSIFICATION / CONTEXT_NOTE Proposal
- chunks.json + 임베딩   -> Chunk (embedding 포함, NEXT 순서 연결)
    * PPT3 chunks.json이 PPT2와 같은 chunk_id(ppt2_chunk_xxxx)를 쓰는 문제가 있어
      새 id는 "{project}:{doc}:{seq}" 로 부여하고 원래 id는 legacy_chunk_id 로 보존
- Page / Section        -> Chunk.section 속성으로 흡수
- Topic / SubTopic / Section -> Entity:Topic (status=proposed) + ENTITY Proposal
- Keyword / Detail      -> Entity:Concept (status=proposed) + ENTITY Proposal
    * 같은 타입 + 같은 이름(정규화)은 한 엔티티로 합치고 aliases/legacy_ids 에 기록
- Topic->SubTopic, (Sub)Topic->Keyword, Section->Detail 관계 -> RELATION Proposal (승인 시 실제 관계 생성)
    * PPT1 의 Topic-HAS_PAGE->Page-HAS_KEYWORD->Keyword 는 Topic-HAS_CONCEPT->Concept 로 유도 (confidence 0.5)
- 원본에 근거 청크가 없는 노드는 confidence 0.3 + "근거 없음" 표시
- Topic/Concept/HAS_SUBTOPIC/HAS_CONCEPT 타입 -> SchemaType(proposed) + SCHEMA_TYPE Proposal
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from core import embedding as emb_mod
from core.config import ROOT_DIR, source_taxonomy
from core.graph.neo4j_client import run, session

PROJECT_ID = "legacy-ppt"
PROJECT_NAME = "레거시 PPT 자료 (PPT 1~3)"
DOCS = [
    {"key": "ppt1", "document": "PPT 1", "folder": "data/PPT자료1"},
    {"key": "ppt2", "document": "PPT 2", "folder": "data/PPT자료2"},
    {"key": "ppt3", "document": "PPT 3", "folder": "data/PPT자료3"},
]
EMBEDDING_FILE = ROOT_DIR / "ppt_1_2_3_embeddings.json"
LEGACY_EMBEDDING_SIGNATURE = "openai:text-embedding-3-small"

TOPIC_TYPES = {"Topic", "SubTopic", "Section"}
CONCEPT_TYPES = {"Keyword", "Detail"}
LOCATOR_TYPES = {"Page", "Section"}
SLIDE_RE = re.compile(r"슬라이드\s*(\d+)(?:\s*[:：]\s*([\w.\-]+\.(?:png|jpg|jpeg)))?", re.IGNORECASE)

NOW = datetime.now(timezone.utc).isoformat()
BATCH = 200


def load(path: Path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def norm(name: str) -> str:
    return re.sub(r"\s+", " ", name.strip()).lower()


def slug(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:10]


def chunked(rows: list, size: int = BATCH):
    for i in range(0, len(rows), size):
        yield rows[i : i + size]


def write(query: str, rows: list, **params) -> None:
    with session() as s:
        for part in chunked(rows):
            s.execute_write(lambda tx: tx.run(query, rows=part, **params).consume())


# ------------------------------------------------------------
# 1. JSON 읽어서 이관 데이터 구성
# ------------------------------------------------------------

def build_payload() -> dict:
    # 기존 JSON 임베딩은 OpenAI text-embedding-3-small 결과. 설정이 같을 때만 재사용하고,
    # 아니면 아래에서 현재 임베딩 모델로 새로 계산한다.
    reuse_file = emb_mod.signature() == LEGACY_EMBEDDING_SIGNATURE
    embeddings = (
        {(e["document"], e["chunk_id"]): e["embedding"] for e in load(EMBEDDING_FILE)}
        if reuse_file else {}
    )

    sources, chunks, next_links = [], [], []
    entities: dict[tuple, dict] = {}
    legacy_to_entity: dict[tuple, str] = {}        # (doc_key, legacy node id) -> entity id
    relations = []

    for doc in DOCS:
        folder = ROOT_DIR / doc["folder"]
        k = doc["key"]
        raw_chunks = load(folder / "chunks.json")
        nodes = load(folder / f"nodes_visual_{k}.json")
        rels = load(folder / f"relationships_visual_{k}.json")

        doc_node = next(n for n in nodes if n["type"] == "Document")
        source_id = f"{PROJECT_ID}:{k}"
        chunk_file = folder / "chunks.json"
        sources.append({
            "id": source_id,
            "project_id": PROJECT_ID,
            "title": doc_node.get("description") or doc["document"],
            "legacy_document": doc["document"],
            "format": "PPTX",
            "category": None,
            "phase": None,
            "sensitivity": "INTERNAL",
            "path": doc["folder"],
            "original_name": (raw_chunks[0].get("metadata", {}).get("source_file") or "").split("/")[-1],
            "content_hash": hashlib.sha256(chunk_file.read_bytes()).hexdigest(),
            "version": 1,
            "context_note": None,
            "summary": doc_node.get("description", ""),
            "uploaded_at": NOW,
            "status": "approved",
        })

        # 레거시 chunk id -> 새 chunk id (문서 범위 안에서만 해석 → PPT2/3 충돌 해소)
        legacy_map: dict[str, str] = {}
        slide_no, slide_img = None, None
        for seq, c in enumerate(raw_chunks):
            text = c.get("text", "")
            if not text.strip():
                continue
            m = SLIDE_RE.search(text)
            if m:
                slide_no = int(m.group(1))
                slide_img = m.group(2) or slide_img
            cid = f"{source_id}:{seq:04d}"
            legacy_map[c["chunk_id"]] = cid
            emb = embeddings.get((doc["document"], c["chunk_id"]))
            chunks.append({
                "id": cid,
                "project_id": PROJECT_ID,
                "source_id": source_id,
                "seq": seq,
                "locator": f"slide:{slide_no}" if slide_no else f"chunk:{seq}",
                "image": f"slide_images/{k}/{slide_img}" if slide_img else None,
                "modality": "text",
                "text": text,
                "legacy_chunk_id": c["chunk_id"],
                "section": None,
                "embedding": emb,
                "embedding_model": LEGACY_EMBEDDING_SIGNATURE if emb else None,
            })
        doc_chunk_ids = [c["id"] for c in chunks if c["source_id"] == source_id]
        next_links += [{"a": a, "b": b} for a, b in zip(doc_chunk_ids, doc_chunk_ids[1:])]

        # Page/Section -> chunk.section
        chunk_by_id = {c["id"]: c for c in chunks if c["source_id"] == source_id}
        for n in nodes:
            if n["type"] in LOCATOR_TYPES:
                for lc in n.get("source_chunks", []):
                    cid = legacy_map.get(lc)
                    if cid and not chunk_by_id[cid]["section"]:
                        chunk_by_id[cid]["section"] = n["name"]

        # Topic/SubTopic/Keyword/Detail -> Entity (같은 타입+이름은 병합)
        for n in nodes:
            if n["type"] in TOPIC_TYPES:
                etype = "Topic"
            elif n["type"] in CONCEPT_TYPES:
                etype = "Concept"
            else:
                continue
            key = (etype, norm(n["name"]))
            eid = f"{PROJECT_ID}:{etype}:{slug(key[1])}"
            e = entities.setdefault(key, {
                "id": eid, "project_id": PROJECT_ID, "type": etype, "name": n["name"].strip(),
                "aliases": set(), "descriptions": [], "legacy_types": set(), "legacy_ids": [],
                "documents": set(), "chunks": set(),
            })
            e["aliases"].add(n["name"].strip())
            if n.get("description"):
                e["descriptions"].append(n["description"])
            e["legacy_types"].add(n["type"])
            e["legacy_ids"].append(f"{k}:{n['id']}")
            e["documents"].add(doc["document"])
            e["chunks"].update(legacy_map[lc] for lc in n.get("source_chunks", []) if lc in legacy_map)
            legacy_to_entity[(k, n["id"])] = eid

        # 레거시 관계 -> RELATION 후보 (엔티티 간 관계만)
        for r in rels:
            a = legacy_to_entity.get((k, r["source_id"]))
            b = legacy_to_entity.get((k, r["target_id"]))
            if not a or not b or a == b:
                continue
            rtype = "HAS_SUBTOPIC" if r["target_type"] in TOPIC_TYPES else "HAS_CONCEPT"
            relations.append({
                "from": a, "to": b, "type": rtype, "legacy_relation": r["relation"], "confidence": 0.6,
                "evidence": [legacy_map[lc] for lc in r.get("source_chunks", []) if lc in legacy_map],
                "evidence_text": r.get("evidence_list", []),
            })

        # 2-hop 유도: Topic -HAS_PAGE-> Page -HAS_KEYWORD-> Keyword  =>  Topic -HAS_CONCEPT-> Concept
        page_topics = defaultdict(list)
        for r in rels:
            if r["relation"] == "HAS_PAGE":
                page_topics[r["target_id"]].append(r["source_id"])
        for r in rels:
            if r["source_type"] != "Page":
                continue
            b = legacy_to_entity.get((k, r["target_id"]))
            for topic_legacy in page_topics.get(r["source_id"], []):
                a = legacy_to_entity.get((k, topic_legacy))
                if a and b and a != b:
                    relations.append({
                        "from": a, "to": b, "type": "HAS_CONCEPT",
                        "legacy_relation": "HAS_PAGE>HAS_KEYWORD", "confidence": 0.5,
                        "evidence": [legacy_map[lc] for lc in r.get("source_chunks", []) if lc in legacy_map],
                        "evidence_text": [f"페이지 경유: {r['source']}"],
                    })

    # 관계 중복 제거 (같은 from/to/type 은 근거 합침)
    merged: dict[tuple, dict] = {}
    for r in relations:
        key = (r["from"], r["type"], r["to"])
        if key in merged:
            merged[key]["evidence"] = sorted(set(merged[key]["evidence"]) | set(r["evidence"]))
        else:
            merged[key] = r

    entity_rows = []
    for e in entities.values():
        descs = list(dict.fromkeys(d for d in e["descriptions"] if d))
        entity_rows.append({
            "id": e["id"], "project_id": PROJECT_ID, "type": e["type"], "name": e["name"],
            "aliases": sorted(e["aliases"]), "aliases_text": " ".join(sorted(e["aliases"])),
            "description": " / ".join(descs[:3]),
            "legacy_types": sorted(e["legacy_types"]), "legacy_ids": e["legacy_ids"],
            "documents": sorted(e["documents"]), "chunks": sorted(e["chunks"]),
        })

    if not reuse_file:
        print(f"청크 {len(chunks)}개 임베딩 계산 중 ({emb_mod.signature()})...", flush=True)
        vectors = emb_mod.embed_passages([c["text"] for c in chunks])
        for c, v in zip(chunks, vectors):
            c["embedding"], c["embedding_model"] = v, emb_mod.signature()

    return {
        "sources": sources, "chunks": chunks, "next": next_links,
        "entities": entity_rows, "relations": list(merged.values()),
    }


# ------------------------------------------------------------
# 2. Proposal 구성
# ------------------------------------------------------------

def proposal(kind: str, key: str, payload: dict, confidence: float, rationale: str,
             targets: list[str], evidence: list[str] | None = None) -> dict:
    return {
        "id": f"{PROJECT_ID}:prop:{kind}:{slug(key)}",
        "project_id": PROJECT_ID,
        "kind": kind,
        "status": "pending",
        "payload": json.dumps(payload, ensure_ascii=False),
        "confidence": confidence,
        "rationale": rationale,
        "evidence_chunks": evidence or [],
        "created_at": NOW,
        "created_by": "system",
        "targets": targets,
    }


SCHEMA_TYPES = [
    {"kind": "NODE", "name": "Topic", "description": "자료가 다루는 주제/하위주제 (레거시 Topic·SubTopic)",
     "from_types": [], "to_types": []},
    {"kind": "NODE", "name": "Concept", "description": "주제를 구성하는 핵심 개념·키워드 (레거시 Keyword·Detail)",
     "from_types": [], "to_types": []},
    {"kind": "EDGE", "name": "HAS_SUBTOPIC", "description": "상위 주제 -> 하위 주제",
     "from_types": ["Topic"], "to_types": ["Topic"]},
    {"kind": "EDGE", "name": "HAS_CONCEPT", "description": "주제 -> 핵심 개념",
     "from_types": ["Topic"], "to_types": ["Concept"]},
]


def build_proposals(data: dict) -> tuple[list[dict], list[dict]]:
    props, schema_rows = [], []

    for st in SCHEMA_TYPES:
        sid = f"{PROJECT_ID}:{st['kind']}:{st['name']}:v1"
        schema_rows.append({**st, "id": sid, "project_id": PROJECT_ID, "version": 1,
                            "status": "proposed", "properties": "[]", "examples": "[]"})
        props.append(proposal("SCHEMA_TYPE", sid, st, 0.7,
                              "레거시 그래프 구조에서 도출한 타입", [sid]))

    tax = source_taxonomy()
    for s in data["sources"]:
        props.append(proposal(
            "FILE_CLASSIFICATION", s["id"],
            {"category": "REF", "phase": "ANALYSIS", "sensitivity": "INTERNAL",
             "title": s["title"], "folder": next(c["folder"] for c in tax["categories"] if c["code"] == "REF")},
            0.3, "레거시 이관 기본값 — 실제 자료 종류/단계 확인 필요", [s["id"]]))
        props.append(proposal(
            "CONTEXT_NOTE", s["id"],
            {"context_note": f"{s['title']}. 기존 PPT RAG 앱에서 사용하던 OCR 기반 자료({s['legacy_document']})를 이관함."},
            0.3, "레거시 문서 설명 기반 초안", [s["id"]]))

    for e in data["entities"]:
        no_evidence = not e["chunks"]
        props.append(proposal(
            "ENTITY", e["id"],
            {k: e[k] for k in ("name", "type", "description", "aliases", "legacy_types", "documents")},
            0.3 if no_evidence else 0.6,
            f"레거시 {'/'.join(e['legacy_types'])} 노드에서 이관"
            + (f" (문서 {len(e['documents'])}개에서 동일 이름 병합)" if len(e["documents"]) > 1 else "")
            + (" — 근거 청크 없음: 거절 또는 근거 보강 필요" if no_evidence else ""),
            [e["id"]], e["chunks"][:20]))

    for r in data["relations"]:
        key = f"{r['from']}|{r['type']}|{r['to']}"
        props.append(proposal(
            "RELATION", key,
            {"type": r["type"], "from": r["from"], "to": r["to"], "legacy_relation": r["legacy_relation"],
             "evidence_text": r["evidence_text"]},
            r["confidence"], f"레거시 {r['legacy_relation']} 관계에서 이관", [r["from"], r["to"]], r["evidence"][:20]))

    return props, schema_rows


# ------------------------------------------------------------
# 3. Neo4j 쓰기
# ------------------------------------------------------------

def reset_project() -> int:
    rows = run("MATCH (n {project_id: $pid}) DETACH DELETE n RETURN count(*) AS c", pid=PROJECT_ID)
    run("MATCH (p:Project {id: $pid}) DETACH DELETE p", pid=PROJECT_ID)
    return rows[0]["c"] if rows else 0


def write_all(data: dict, props: list[dict], schema_rows: list[dict]) -> None:
    tax = source_taxonomy()
    run("""
        MERGE (p:Project {id: $pid})
        SET p.project_id = $pid, p.name = $name, p.status = 'active', p.current_phase = 'ANALYSIS',
            p.description = '기존 PPT RAG 앱 데이터를 이관한 프로젝트', p.created_at = $now,
            p.created_by = 'system', p.schema_version = 1
        WITH p
        UNWIND $phases AS ph
        MERGE (f:Phase {id: $pid + ':' + ph.code})
        SET f.project_id = $pid, f.code = ph.code, f.name = ph.name, f.order = ph.order
        MERGE (p)-[:HAS_PHASE]->(f)
    """, pid=PROJECT_ID, name=PROJECT_NAME, now=NOW, phases=tax["phases"])

    write("""
        UNWIND $rows AS r
        MATCH (p:Project {id: r.project_id})
        MERGE (s:Source {id: r.id})
        SET s += r, s.created_by = 'system', s.schema_version = 1
        MERGE (p)-[:HAS_SOURCE]->(s)
    """, data["sources"])

    write("""
        UNWIND $rows AS r
        MATCH (s:Source {id: r.source_id})
        MERGE (c:Chunk {id: r.id})
        SET c += r, c.created_by = 'system', c.status = 'approved', c.schema_version = 1
        MERGE (s)-[:HAS_CHUNK]->(c)
    """, data["chunks"])

    write("""
        UNWIND $rows AS r
        MATCH (a:Chunk {id: r.a}), (b:Chunk {id: r.b})
        MERGE (a)-[:NEXT]->(b)
    """, data["next"])

    write("""
        UNWIND $rows AS r
        MATCH (p:Project {id: $pid})
        MERGE (t:SchemaType {id: r.id})
        SET t += r, t.created_by = 'system', t.created_at = $now
        MERGE (p)-[:DEFINES_TYPE]->(t)
    """, schema_rows, pid=PROJECT_ID, now=NOW)

    # 엔티티: :Entity + 보조 라벨(Topic/Concept). 승인 전이므로 status=proposed
    for label in ("Topic", "Concept"):
        rows = [{k: v for k, v in e.items() if k != "chunks"} | {"chunks": e["chunks"]}
                for e in data["entities"] if e["type"] == label]
        write(f"""
            UNWIND $rows AS r
            MERGE (e:Entity {{id: r.id}})
            SET e:{label}, e += r {{.project_id, .type, .name, .aliases, .aliases_text, .description,
                                    .legacy_types, .legacy_ids, .documents}},
                e.status = 'proposed', e.confidence = CASE WHEN size(r.chunks) = 0 THEN 0.3 ELSE 0.6 END,
                e.created_by = 'system',
                e.created_at = $now, e.schema_version = 1
            WITH e, r
            UNWIND r.chunks AS cid
            MATCH (c:Chunk {{id: cid}})
            MERGE (c)-[m:MENTIONS]->(e)
            SET m.status = 'proposed', m.created_by = 'system'
        """, rows, now=NOW)

    write("""
        UNWIND $rows AS r
        MERGE (p:Proposal {id: r.id})
        SET p += r {.project_id, .kind, .status, .payload, .confidence, .rationale,
                    .evidence_chunks, .created_at, .created_by}
        WITH p, r
        UNWIND r.targets AS tid
        MATCH (t {id: tid})
        MERGE (p)-[:TARGETS]->(t)
    """, props)

    counts = {k: len(v) for k, v in data.items()} | {"proposals": len(props)}
    run("""
        CREATE (a:AuditEvent {id: $id, project_id: $pid, action: 'MIGRATE_LEGACY_PPT',
                              actor: 'system', at: $now, after: $after})
    """, id=str(uuid.uuid4()), pid=PROJECT_ID, now=NOW, after=json.dumps(counts))


# ------------------------------------------------------------
# 4. 검증
# ------------------------------------------------------------

def verify() -> None:
    q = {
        "sources": "MATCH (:Project {id:$pid})-[:HAS_SOURCE]->(s:Source) RETURN count(s) AS c",
        "chunks": "MATCH (c:Chunk {project_id:$pid}) RETURN count(c) AS c",
        "chunks_with_embedding": "MATCH (c:Chunk {project_id:$pid}) WHERE c.embedding IS NOT NULL RETURN count(c) AS c",
        "entities(Topic)": "MATCH (e:Entity:Topic {project_id:$pid}) RETURN count(e) AS c",
        "entities(Concept)": "MATCH (e:Entity:Concept {project_id:$pid}) RETURN count(e) AS c",
        "mentions": "MATCH (:Chunk {project_id:$pid})-[m:MENTIONS]->() RETURN count(m) AS c",
        "schema_types": "MATCH (t:SchemaType {project_id:$pid}) RETURN count(t) AS c",
        "orphan_entities(no evidence)": "MATCH (e:Entity {project_id:$pid}) WHERE NOT ()-[:MENTIONS]->(e) RETURN count(e) AS c",
    }
    for name, query in q.items():
        print(f"  {name:32s} {run(query, pid=PROJECT_ID)[0]['c']}")
    print("  proposals (pending):")
    for r in run("MATCH (p:Proposal {project_id:$pid}) RETURN p.kind AS kind, count(*) AS c ORDER BY kind", pid=PROJECT_ID):
        print(f"    {r['kind']:22s} {r['c']}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reset", action="store_true", help="기존 legacy-ppt 데이터를 지우고 다시 이관")
    args = parser.parse_args()

    exists = run("MATCH (p:Project {id:$pid}) RETURN count(p) AS c", pid=PROJECT_ID)[0]["c"]
    if exists and not args.reset:
        raise SystemExit(f"프로젝트 '{PROJECT_ID}'가 이미 있습니다. 다시 이관하려면 --reset (HITL 결정도 초기화됨)")
    if args.reset:
        print(f"reset: {reset_project()} nodes deleted")

    data = build_payload()
    missing = sum(1 for c in data["chunks"] if c["embedding"] is None)
    print(f"build: sources={len(data['sources'])} chunks={len(data['chunks'])} (embedding 없음 {missing}) "
          f"entities={len(data['entities'])} relations={len(data['relations'])}")

    props, schema_rows = build_proposals(data)
    write_all(data, props, schema_rows)
    print("migrated. verify:")
    verify()


if __name__ == "__main__":
    main()
