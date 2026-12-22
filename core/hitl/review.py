"""HITL 검토함: Proposal 조회·승인·거절·병합.

승인 순서 규칙 (위반 시 ReviewError)
  1. SCHEMA_TYPE  — 타입이 승인되어야 그 타입의 엔티티/관계를 승인할 수 있다.
  2. ENTITY       — 양 끝 엔티티가 승인되어야 관계를 승인할 수 있다.
  3. RELATION     — 승인 시 실제 Neo4j 관계가 생성된다.
모든 결정은 한 트랜잭션으로 처리되고 AuditEvent 가 남는다.
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any

from core.config import GLOBAL_PROJECT_ID, source_taxonomy
from core.graph.neo4j_client import run, safe_label, safe_rel_type, session

KIND_ORDER = ["SCHEMA_TYPE", "FILE_CLASSIFICATION", "CONTEXT_NOTE", "ENTITY", "RELATION",
              "GLOBAL_LINK", "INSIGHT", "BRIEF_UPDATE", "PROMOTION"]
KIND_LABELS = {
    "SCHEMA_TYPE": "스키마 타입", "FILE_CLASSIFICATION": "파일 분류", "CONTEXT_NOTE": "파일 맥락",
    "ENTITY": "엔티티", "RELATION": "관계", "GLOBAL_LINK": "Global 연결", "INSIGHT": "인사이트",
    "BRIEF_UPDATE": "브리프", "PROMOTION": "승격",
}
STATUS_FILTERS = {
    "대기": ["pending"],
    "처리됨": ["approved", "edited", "auto_approved"],
    "거절": ["rejected"],
    "전체": None,
}
DECIDED = {"approved", "edited", "auto_approved", "rejected"}


class ReviewError(Exception):
    """승인 규칙 위반 등 사용자에게 보여줄 오류."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ============================================================
# 조회
# ============================================================

def list_projects() -> list[dict]:
    return run("""
        MATCH (p:Project)
        OPTIONAL MATCH (q:Proposal {project_id: p.id, status: 'pending'})
        RETURN p.id AS id, p.name AS name, count(q) AS pending
        ORDER BY p.name
    """)


def counts(project_id: str) -> list[dict]:
    return run("""
        MATCH (p:Proposal {project_id: $pid})
        RETURN p.kind AS kind, p.status AS status, count(*) AS c
    """, pid=project_id)


_FILTER = """
MATCH (p:Proposal {project_id: $pid})
WHERE ($kind IS NULL OR p.kind = $kind)
  AND ($statuses IS NULL OR p.status IN $statuses)
  AND p.confidence >= $min_conf AND p.confidence <= $max_conf
  AND ($q IS NULL OR toLower(p.payload) CONTAINS toLower($q))
"""


def _filter_params(project_id, kind, statuses, min_conf, max_conf, q):
    return dict(pid=project_id, kind=kind, statuses=statuses, min_conf=min_conf,
                max_conf=max_conf, q=(q or None))


def count_proposals(project_id: str, kind=None, statuses=None, min_conf=0.0, max_conf=1.0, q=None) -> int:
    return run(_FILTER + "RETURN count(p) AS c",
               **_filter_params(project_id, kind, statuses, min_conf, max_conf, q))[0]["c"]


def list_proposals(project_id: str, kind=None, statuses=None, min_conf=0.0, max_conf=1.0, q=None,
                   skip: int = 0, limit: int = 20) -> list[dict]:
    rows = run(_FILTER + """
        WITH p ORDER BY
          CASE p.kind WHEN 'SCHEMA_TYPE' THEN 0 WHEN 'FILE_CLASSIFICATION' THEN 1
                      WHEN 'CONTEXT_NOTE' THEN 2 WHEN 'ENTITY' THEN 3 WHEN 'RELATION' THEN 4 ELSE 5 END,
          p.confidence DESC, p.id
        SKIP $skip LIMIT $limit
        OPTIONAL MATCH (p)-[:TARGETS]->(t)
        RETURN p {.*} AS p,
               collect(t {.id, .name, .title, .type, .kind, .status, .category, .phase,
                          .sensitivity, .context_note, labels: labels(t)}) AS targets
    """, skip=skip, limit=limit, **_filter_params(project_id, kind, statuses, min_conf, max_conf, q))
    out = []
    for r in rows:
        p = r["p"]
        p["payload"] = json.loads(p.get("payload") or "{}")
        if p.get("final_payload"):
            p["final_payload"] = json.loads(p["final_payload"])
        p["targets"] = r["targets"]
        out.append(p)
    return out


def ids_matching(project_id: str, kind=None, statuses=None, min_conf=0.0, max_conf=1.0, q=None) -> list[str]:
    return [r["id"] for r in run(_FILTER + "RETURN p.id AS id",
                                 **_filter_params(project_id, kind, statuses, min_conf, max_conf, q))]


def entities_by_id(ids: list[str]) -> dict[str, dict]:
    rows = run("""
        UNWIND $ids AS id
        MATCH (e:Entity {id: id})
        OPTIONAL MATCH (e)-[:MERGED_INTO*1..5]->(m:Entity) WHERE NOT (m)-[:MERGED_INTO]->()
        RETURN e.id AS id, e.name AS name, e.type AS type, e.status AS status,
               m.id AS merged_into, m.name AS merged_name
    """, ids=list(set(ids)))
    return {r["id"]: r for r in rows}


def evidence(chunk_ids: list[str], limit: int = 3) -> list[dict]:
    return run("""
        UNWIND range(0, size($ids) - 1) AS i
        WITH i, $ids[i] AS cid
        MATCH (s:Source)-[:HAS_CHUNK]->(c:Chunk {id: cid})
        RETURN c.id AS id, c.locator AS locator, c.section AS section,
               coalesce(s.legacy_document, s.title) AS document, c.text AS text
        ORDER BY i LIMIT $limit
    """, ids=chunk_ids, limit=limit)


def schema_types(project_id: str, kind: str | None = None) -> list[dict]:
    return run("""
        MATCH (t:SchemaType)
        WHERE t.project_id IN [$pid, $g] AND ($kind IS NULL OR t.kind = $kind) AND t.status <> 'rejected'
        RETURN t.id AS id, t.kind AS kind, t.name AS name, t.status AS status,
               t.from_types AS from_types, t.to_types AS to_types
        ORDER BY t.kind, t.name
    """, pid=project_id, g=GLOBAL_PROJECT_ID, kind=kind)


def _lucene_escape(text: str) -> str:
    return re.sub(r'([+\-&|!(){}\[\]^"~*?:\\/])', r"\\\1", text)


def merge_candidates(entity_id: str, limit: int = 5) -> list[dict]:
    """이름이 비슷한 같은 프로젝트의 다른 엔티티 (병합 후보)."""
    e = run("MATCH (e:Entity {id: $id}) RETURN e.name AS name, e.project_id AS pid", id=entity_id)
    if not e or not e[0]["name"]:
        return []
    terms = [t for t in re.split(r"\s+", e[0]["name"]) if t]
    query = " OR ".join(f"{_lucene_escape(t)}~" if len(t) > 3 else _lucene_escape(t) for t in terms)
    return run("""
        MATCH (node:Entity)
          SEARCH node IN (FULLTEXT INDEX entity_name_ft FOR $q LIMIT $fetch) SCORE AS score
        WITH node, score
        WHERE node.id <> $id AND node.project_id = $pid AND node.status IN ['approved', 'proposed']
        RETURN node.id AS id, node.name AS name, node.type AS type, node.status AS status, score
        ORDER BY score DESC LIMIT $limit
    """, q=query, id=entity_id, pid=e[0]["pid"], fetch=limit * 4, limit=limit)


# ============================================================
# 결정 (승인 / 거절)
# ============================================================

def _load(tx, proposal_id: str) -> dict:
    rec = tx.run("""
        MATCH (p:Proposal {id: $id})
        OPTIONAL MATCH (p)-[:TARGETS]->(t)
        RETURN p {.*} AS p, collect(t.id) AS targets
    """, id=proposal_id).single()
    if not rec:
        raise ReviewError(f"Proposal 없음: {proposal_id}")
    p = rec["p"]
    if p["status"] in DECIDED:
        raise ReviewError("이미 처리된 항목입니다.")
    p["payload"] = json.loads(p.get("payload") or "{}")
    p["targets"] = rec["targets"]
    return p


def _audit(tx, project_id, action, target_id, actor, before, after):
    tx.run("""
        CREATE (:AuditEvent {id: $id, project_id: $pid, action: $action, target_id: $tid,
                             actor: $actor, at: $at, before: $before, after: $after})
    """, id=str(uuid.uuid4()), pid=project_id, action=action, tid=target_id, actor=actor,
         at=_now(), before=json.dumps(before, ensure_ascii=False), after=json.dumps(after, ensure_ascii=False))


def _resolve_entity(tx, entity_id: str) -> dict | None:
    rec = tx.run("""
        MATCH (e:Entity {id: $id})
        OPTIONAL MATCH (e)-[:MERGED_INTO*1..5]->(m:Entity) WHERE NOT (m)-[:MERGED_INTO]->()
        WITH coalesce(m, e) AS x
        RETURN x.id AS id, x.name AS name, x.type AS type, x.status AS status, x.project_id AS pid
    """, id=entity_id).single()
    return dict(rec) if rec else None


def _approved_type(tx, project_id: str, kind: str, name: str) -> dict | None:
    rec = tx.run("""
        MATCH (t:SchemaType {kind: $kind, name: $name, status: 'approved'})
        WHERE t.project_id IN [$pid, $g]
        RETURN t {.*} AS t LIMIT 1
    """, kind=kind, name=name, pid=project_id, g=GLOBAL_PROJECT_ID).single()
    return rec["t"] if rec else None


# ---------- 종류별 승인 처리: 반환값 = RESULTED_IN 대상 id 목록 ----------

def _apply_schema_type(tx, p: dict, final: dict) -> list[str]:
    tid = p["targets"][0]
    t = tx.run("MATCH (t:SchemaType {id: $id}) RETURN t {.*} AS t", id=tid).single()["t"]
    kind, old, new = t["kind"], t["name"], (final.get("name") or t["name"]).strip()
    (safe_label if kind == "NODE" else safe_rel_type)(new)

    if new != old:
        dup = tx.run("""
            MATCH (x:SchemaType {project_id: $pid, kind: $kind, name: $name})
            WHERE x.id <> $id AND x.status <> 'rejected' RETURN count(x) AS c
        """, pid=t["project_id"], kind=kind, name=new, id=tid).single()["c"]
        if dup:
            raise ReviewError(f"같은 이름의 {kind} 타입 '{new}'이(가) 이미 있습니다.")
        if kind == "NODE":
            tx.run(f"""
                MATCH (e:Entity {{project_id: $pid, type: $old}})
                REMOVE e:{safe_label(old)} SET e:{safe_label(new)}, e.type = $new
            """, pid=t["project_id"], old=old, new=new)
            tx.run("""
                MATCH (x:SchemaType {project_id: $pid, kind: 'EDGE'})
                SET x.from_types = [v IN coalesce(x.from_types, []) | CASE v WHEN $old THEN $new ELSE v END],
                    x.to_types   = [v IN coalesce(x.to_types, [])   | CASE v WHEN $old THEN $new ELSE v END]
            """, pid=t["project_id"], old=old, new=new)
        else:
            # 대기 중인 RELATION 제안의 type 도 새 이름으로
            for r in tx.run("""
                MATCH (q:Proposal {project_id: $pid, kind: 'RELATION', status: 'pending'})
                RETURN q.id AS id, q.payload AS payload
            """, pid=t["project_id"]).data():
                pl = json.loads(r["payload"])
                if pl.get("type") == old:
                    pl["type"] = new
                    tx.run("MATCH (q:Proposal {id: $id}) SET q.payload = $pl",
                           id=r["id"], pl=json.dumps(pl, ensure_ascii=False))

    tx.run("""
        MATCH (t:SchemaType {id: $id})
        SET t.name = $name, t.description = $desc, t.status = 'approved', t.approved_at = $now
    """, id=tid, name=new, desc=final.get("description", t.get("description")), now=_now())
    return [tid]


def _apply_entity(tx, p: dict, final: dict) -> list[str]:
    eid = p["targets"][0]
    e = tx.run("MATCH (e:Entity {id: $id}) RETURN e {.*} AS e", id=eid).single()["e"]
    if not _approved_type(tx, e["project_id"], "NODE", e["type"]):
        raise ReviewError(f"'{e['type']}' 스키마 타입을 먼저 승인하세요.")

    merge_into = final.get("merge_into")
    if merge_into:
        target = _resolve_entity(tx, merge_into)
        if not target or target["id"] == eid:
            raise ReviewError("병합 대상 엔티티가 올바르지 않습니다.")
        tid = target["id"]
        # 1) 근거(MENTIONS)를 대상 엔티티로 이동
        tx.run("""
            MATCH (c:Chunk)-[m:MENTIONS]->(e:Entity {id: $eid})
            MATCH (t:Entity {id: $tid})
            MERGE (c)-[m2:MENTIONS]->(t)
              ON CREATE SET m2.status = t.status, m2.created_by = 'merge'
            DELETE m
        """, eid=eid, tid=tid)
        # 2) 이름/별칭 합치기
        t_aliases = tx.run("MATCH (t:Entity {id: $id}) RETURN t.aliases AS a", id=tid).single()["a"] or []
        aliases = list(dict.fromkeys([*t_aliases, e["name"], *(e.get("aliases") or [])]))
        tx.run("""
            MATCH (e:Entity {id: $eid}), (t:Entity {id: $tid})
            SET t.aliases = $aliases, t.aliases_text = reduce(s = '', a IN $aliases | s + ' ' + a),
                e.status = 'merged', e.merged_at = $now
            MERGE (e)-[:MERGED_INTO]->(t)
        """, eid=eid, tid=tid, aliases=aliases, now=_now())
        return [tid]

    aliases = final.get("aliases", e.get("aliases") or [])
    tx.run("""
        MATCH (e:Entity {id: $id})
        SET e.name = $name, e.description = $desc, e.aliases = $aliases,
            e.aliases_text = reduce(s = '', a IN $aliases | s + ' ' + a),
            e.status = 'approved', e.approved_at = $now
        WITH e
        OPTIONAL MATCH (:Chunk)-[m:MENTIONS]->(e)
        SET m.status = 'approved'
    """, id=eid, name=final.get("name", e["name"]), desc=final.get("description", e.get("description")),
         aliases=aliases, now=_now())
    return [eid]


def _apply_relation(tx, p: dict, final: dict) -> list[str]:
    a = _resolve_entity(tx, final["from"])
    b = _resolve_entity(tx, final["to"])
    for label, x in (("시작", a), ("끝", b)):
        if not x:
            raise ReviewError(f"{label} 엔티티가 없습니다.")
        if x["status"] != "approved":
            raise ReviewError(f"{label} 엔티티 '{x['name']}'을(를) 먼저 승인하세요 (현재: {x['status']}).")
    if a["id"] == b["id"]:
        raise ReviewError("병합 결과 시작과 끝이 같은 엔티티가 되어 관계를 만들 수 없습니다. 거절하세요.")

    rtype = final["type"]
    t = _approved_type(tx, a["pid"], "EDGE", rtype)
    if not t:
        raise ReviewError(f"'{rtype}' 관계 타입을 먼저 승인하세요.")
    if t.get("from_types") and a["type"] not in t["from_types"]:
        raise ReviewError(f"{rtype}의 시작은 {t['from_types']} 타입이어야 합니다 (현재 {a['type']}).")
    if t.get("to_types") and b["type"] not in t["to_types"]:
        raise ReviewError(f"{rtype}의 끝은 {t['to_types']} 타입이어야 합니다 (현재 {b['type']}).")

    tx.run(f"""
        MATCH (a:Entity {{id: $a}}), (b:Entity {{id: $b}})
        MERGE (a)-[r:{safe_rel_type(rtype)}]->(b)
        SET r.status = 'approved', r.project_id = $pid, r.proposal_id = $prop,
            r.evidence_chunks = $ev, r.confidence = $conf, r.approved_at = $now
    """, a=a["id"], b=b["id"], pid=a["pid"], prop=p["id"], ev=p.get("evidence_chunks") or [],
         conf=p.get("confidence"), now=_now())
    return [a["id"], b["id"]]


def _apply_file_classification(tx, p: dict, final: dict) -> list[str]:
    tax = source_taxonomy()
    sid = p["targets"][0]
    for field, key in (("category", "categories"), ("phase", "phases"), ("sensitivity", "sensitivities")):
        if final.get(field) not in {x["code"] for x in tax[key]}:
            raise ReviewError(f"{field} 값이 분류 체계에 없습니다: {final.get(field)}")
    tx.run("""
        MATCH (s:Source {id: $sid})
        SET s.category = $category, s.phase = $phase, s.sensitivity = $sensitivity,
            s.title = coalesce($title, s.title), s.classified_at = $now
        WITH s
        OPTIONAL MATCH (s)-[old:IN_PHASE]->()
        DELETE old
        WITH DISTINCT s
        MATCH (f:Phase {id: s.project_id + ':' + $phase})
        MERGE (s)-[:IN_PHASE]->(f)
    """, sid=sid, category=final["category"], phase=final["phase"], sensitivity=final["sensitivity"],
         title=final.get("title"), now=_now())
    # 업로드 자료: 분류가 확정되면 검색 대상이 되고, 이전 버전은 대체 처리된다.
    # (파일 이동은 트랜잭션 커밋 뒤 approve()에서 처리)
    tx.run("""
        MATCH (s:Source {id: $sid}) WHERE s.status = 'inbox'
        SET s.status = 'approved', s.approved_at = $now
        WITH s
        OPTIONAL MATCH (s)-[:SUPERSEDES]->(o:Source) WHERE o.status IN ['inbox', 'approved']
        SET o.status = 'superseded', o.superseded_at = $now
    """, sid=sid, now=_now())
    return [sid]


def _apply_context_note(tx, p: dict, final: dict) -> list[str]:
    sid = p["targets"][0]
    tx.run("MATCH (s:Source {id: $sid}) SET s.context_note = $note", sid=sid, note=final.get("context_note", ""))
    return [sid]


_APPLY = {
    "SCHEMA_TYPE": _apply_schema_type,
    "ENTITY": _apply_entity,
    "RELATION": _apply_relation,
    "FILE_CLASSIFICATION": _apply_file_classification,
    "CONTEXT_NOTE": _apply_context_note,
}


def _approve_tx(tx, proposal_id: str, edits: dict | None, actor: str, note: str) -> str:
    p = _load(tx, proposal_id)
    handler = _APPLY.get(p["kind"])
    if not handler:
        raise ReviewError(f"{p['kind']} 승인 처리는 아직 지원하지 않습니다.")
    final = {**p["payload"], **(edits or {})}
    edited = final != p["payload"]
    resulted = handler(tx, p, final)
    status = "edited" if edited else "approved"
    tx.run("""
        MATCH (p:Proposal {id: $id})
        SET p.status = $status, p.final_payload = $final, p.decided_at = $now,
            p.decided_by = $actor, p.decision_note = $note
        WITH p
        UNWIND $resulted AS rid
        MATCH (x {id: rid})
        MERGE (p)-[:RESULTED_IN]->(x)
    """, id=proposal_id, status=status, final=json.dumps(final, ensure_ascii=False), now=_now(),
         actor=actor, note=note, resulted=resulted)
    _audit(tx, p["project_id"], f"APPROVE_{p['kind']}", proposal_id, actor, p["payload"], final)
    return status


def _reject_tx(tx, proposal_id: str, actor: str, note: str) -> str:
    p = _load(tx, proposal_id)
    if p["kind"] == "ENTITY":
        tx.run("""
            MATCH (e:Entity {id: $id}) SET e.status = 'rejected'
            WITH e OPTIONAL MATCH (:Chunk)-[m:MENTIONS]->(e) SET m.status = 'rejected'
        """, id=p["targets"][0])
    elif p["kind"] == "SCHEMA_TYPE":
        tx.run("MATCH (t:SchemaType {id: $id}) SET t.status = 'rejected'", id=p["targets"][0])
    tx.run("""
        MATCH (p:Proposal {id: $id})
        SET p.status = 'rejected', p.decided_at = $now, p.decided_by = $actor, p.decision_note = $note
    """, id=proposal_id, now=_now(), actor=actor, note=note)
    _audit(tx, p["project_id"], f"REJECT_{p['kind']}", proposal_id, actor, p["payload"], None)
    return "rejected"


def approve(proposal_id: str, edits: dict | None = None, actor: str = "user", note: str = "") -> str:
    with session() as s:
        status = s.execute_write(_approve_tx, proposal_id, edits, actor, note)
    _after_commit(proposal_id)
    return status


def _after_commit(proposal_id: str) -> None:
    """DB 확정 뒤에 해야 하는 파일 작업 (실패해도 결정은 유지되고, 다음 승인/정리 때 다시 시도된다)."""
    rows = run("""
        MATCH (p:Proposal {id: $id})-[:TARGETS]->(s:Source)
        WHERE p.kind = 'FILE_CLASSIFICATION' RETURN s.id AS sid
    """, id=proposal_id)
    if rows:
        from core.ingest.pipeline import relocate_source  # 순환 import 방지

        try:
            relocate_source(rows[0]["sid"])
        except Exception as e:  # noqa: BLE001 — 파일 이동 실패를 승인 실패로 만들지 않는다
            print(f"[경고] 파일 이동 실패 ({rows[0]['sid']}): {type(e).__name__}: {e}")


def reject(proposal_id: str, actor: str = "user", note: str = "") -> str:
    with session() as s:
        return s.execute_write(_reject_tx, proposal_id, actor, note)


def _kind_of(ids: list[str]) -> dict[str, str]:
    return {r["id"]: r["kind"] for r in run(
        "UNWIND $ids AS id MATCH (p:Proposal {id: id}) RETURN p.id AS id, p.kind AS kind", ids=ids)}


def bulk(proposal_ids: list[str], action: str, actor: str = "user") -> tuple[int, list[tuple[str, str]]]:
    """여러 건 처리. 승인은 KIND_ORDER 순서(스키마 → 엔티티 → 관계)로 진행. (성공 수, [(id, 오류)])"""
    kinds = _kind_of(proposal_ids)
    ordered = sorted(proposal_ids, key=lambda i: KIND_ORDER.index(kinds.get(i, "PROMOTION")))
    ok, errors = 0, []
    for pid in ordered:
        try:
            approve(pid, actor=actor) if action == "approve" else reject(pid, actor=actor)
            ok += 1
        except ReviewError as e:
            errors.append((pid, str(e)))
    return ok, errors


def graph_stats(project_id: str) -> dict[str, Any]:
    r = run("""
        CALL () { MATCH (e:Entity {project_id: $pid, status: 'approved'}) RETURN count(e) AS entities }
        CALL () { MATCH (:Entity {project_id: $pid})-[r]->(:Entity) WHERE r.status = 'approved'
                  RETURN count(r) AS relations }
        CALL () { MATCH (t:SchemaType {project_id: $pid, status: 'approved'}) RETURN count(t) AS types }
        RETURN entities, relations, types
    """, pid=project_id)
    return r[0] if r else {"entities": 0, "relations": 0, "types": 0}
