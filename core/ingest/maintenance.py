"""저장소 점검과 폴더 스캔: 디스크(workspace)와 DB(Source)가 어긋난 곳을 찾고 맞춘다.

점검 결과 분류
    unregistered  디스크에만 있고 DB에 없는 파일 (탐색기로 직접 넣은 파일) → 폴더 스캔 등록 대상
    moved         DB 경로엔 파일이 없지만 같은 내용(해시) 파일이 다른 위치에 있음 → 경로 자동 연결
    missing       DB 경로에 파일이 없고 같은 내용 파일도 없음 → '파일 없음'으로 보관 처리
    modified      경로는 같은데 내용(해시)이 바뀜 → 내용 갱신(재파싱·재임베딩) 또는 그대로 두기
    copies        이미 등록된 파일과 내용이 같은 사본 (등록하지 않음, 정리는 사용자가)
    unsupported   지원하지 않는 형식이라 등록할 수 없는 파일
    ignored       Office 잠금 파일(~$…), 숨김 파일, Thumbs.db 등 (보고만)

workspace 저장소(storage='workspace')를 쓰는 자료만 대상이다. 기존 PPT 마이그레이션 자료는 건드리지 않는다.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from core import embedding as emb
from core.config import source_taxonomy
from core.graph.neo4j_client import run, session
from core.ingest import parsers, storage

_IGNORE_NAMES = {"thumbs.db", "desktop.ini", ".ds_store"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _ignored(p: Path) -> bool:
    n = p.name.lower()
    return n.startswith("~$") or n.startswith(".") or n in _IGNORE_NAMES or n.endswith(".tmp")


def _disk_files(project_id: str) -> list[Path]:
    """프로젝트 폴더 아래 모든 파일 (재생성 가능한 .derived 제외, 하위 폴더 포함)."""
    root = storage.project_root(project_id)
    if not root.exists():
        return []
    return [p for p in root.rglob("*")
            if p.is_file() and ".derived" not in p.relative_to(root).parts]


def folder_of(rel: str, project_id: str) -> str | None:
    """'pid/02_research/sub/a.pptx' → '02_research' (프로젝트 표준 폴더일 때만)."""
    parts = rel.split("/")
    if len(parts) >= 3 and parts[0] == storage.safe_component(project_id):
        if parts[1] in source_taxonomy()["project_folders"]:
            return parts[1]
    return None


# ------------------------------------------------------------
# 점검
# ------------------------------------------------------------
def check_project(project_id: str) -> dict:
    sources = run("""
        MATCH (:Project {id: $pid})-[:HAS_SOURCE]->(s:Source {storage: 'workspace'})
        RETURN s.id AS id, s.title AS title, s.path AS path, s.status AS status,
               s.content_hash AS hash, s.original_name AS original_name, s.size AS size
    """, pid=project_id)
    by_path = {s["path"]: s for s in sources if s["path"]}

    report = {k: [] for k in ("unregistered", "moved", "missing", "modified", "copies", "unsupported", "ignored")}
    disk: dict[str, dict] = {}           # 등록되지 않은 디스크 파일: rel → info
    for p in _disk_files(project_id):
        rel = storage.rel_path(p)
        info = {"rel": rel, "name": p.name, "size": p.stat().st_size,
                "modified_at": datetime.fromtimestamp(p.stat().st_mtime).isoformat(timespec="seconds"),
                "folder": folder_of(rel, project_id)}
        if _ignored(p):
            report["ignored"].append(info)
            continue
        src = by_path.get(rel)
        if src:
            if src["hash"] and _sha(p) != src["hash"]:
                report["modified"].append({**info, "source_id": src["id"], "title": src["title"],
                                           "status": src["status"]})
            continue
        info["hash"] = _sha(p)
        disk[rel] = info

    # DB 경로에 파일이 없는 자료 → 같은 해시 파일이 있으면 '이동됨', 없으면 '사라짐'
    unclaimed = {i["hash"]: i for i in disk.values()}
    for s in sources:
        if not s["path"]:
            continue
        try:
            exists = storage.abs_path(s["path"]).is_file()
        except storage.StorageError:
            exists = False
        if exists:
            continue
        hit = unclaimed.pop(s["hash"], None) if s["hash"] else None
        row = {"source_id": s["id"], "title": s["title"], "status": s["status"], "old_rel": s["path"]}
        if hit:
            disk.pop(hit["rel"], None)
            report["moved"].append({**row, "rel": hit["rel"]})
        else:
            report["missing"].append(row)

    # 남은 디스크 파일: 등록된 자료의 사본 / 미지원 형식 / 등록 대상
    hash_owner = {s["hash"]: s for s in sources if s["hash"] and s["status"] in ("inbox", "approved")}
    for info in disk.values():
        owner = hash_owner.get(info["hash"])
        if owner:
            report["copies"].append({**info, "source_id": owner["id"], "title": owner["title"]})
        elif not parsers.detect_format(info["name"]) or parsers.legacy_hint(info["name"]):
            report["unsupported"].append(info)
        else:
            report["unregistered"].append(info)

    report["summary"] = {k: len(v) for k, v in report.items()}
    report["checked_at"] = _now()
    report["registered"] = len(sources)
    return report


# ------------------------------------------------------------
# 조치
# ------------------------------------------------------------
def _audit(tx, project_id: str, action: str, target: str, actor: str, after: dict) -> None:
    tx.run("""CREATE (:AuditEvent {id: randomUUID(), project_id: $pid, action: $a, target_id: $t,
                                   actor: $actor, at: $now, after: $after})""",
           pid=project_id, a=action, t=target, actor=actor, now=_now(),
           after=json.dumps(after, ensure_ascii=False))


def relink(source_id: str, rel: str, actor: str = "user") -> None:
    """옮겨진 파일의 새 위치를 DB에 반영 (내용이 같을 때만)."""
    rows = run("MATCH (s:Source {id: $sid}) RETURN s.project_id AS pid, s.path AS path, s.content_hash AS h",
               sid=source_id)
    if not rows:
        raise ValueError(f"자료가 없습니다: {source_id}")
    r = rows[0]
    p = storage.abs_path(rel)
    if not p.is_file() or _sha(p) != r["h"]:
        raise ValueError("파일 내용이 등록된 자료와 다릅니다")

    def _tx(tx):
        tx.run("MATCH (s:Source {id: $sid}) SET s.path = $p, s.missing = null", sid=source_id, p=rel)
        _audit(tx, r["pid"], "RELINK_SOURCE", source_id, actor, {"from": r["path"], "to": rel})

    with session() as s:
        s.execute_write(_tx)


def retire_missing(source_id: str, actor: str = "user") -> None:
    """파일이 사라진 자료를 보관 처리: 검색에서 빼고 대기 중 제안은 반려 (그래프 기록은 남긴다)."""
    def _tx(tx):
        row = tx.run("""
            MATCH (s:Source {id: $sid})
            SET s.status = 'archived', s.missing = true, s.archived_at = $now
            WITH s
            OPTIONAL MATCH (q:Proposal {status: 'pending'})-[:TARGETS]->(s)
            SET q.status = 'rejected', q.decided_by = $actor, q.decided_at = $now,
                q.decision_note = '원본 파일 없음'
            RETURN DISTINCT s.project_id AS pid, s.path AS path
        """, sid=source_id, now=_now(), actor=actor).single()
        if row:
            _audit(tx, row["pid"], "RETIRE_MISSING_SOURCE", source_id, actor, {"path": row["path"]})

    with session() as s:
        s.execute_write(_tx)


def refresh_content(source_id: str, actor: str = "user") -> int:
    """경로는 같고 내용만 바뀐 파일: 청크를 다시 만들고 임베딩한다. 분류·맥락 메모는 유지. 새 청크 수를 돌려준다."""
    rows = run("MATCH (s:Source {id: $sid}) RETURN s {.*, embedding: null} AS s", sid=source_id)
    if not rows:
        raise ValueError(f"자료가 없습니다: {source_id}")
    src = rows[0]["s"]
    p = storage.abs_path(src["path"])
    data = p.read_bytes()
    parsed = parsers.parse(src["format"], data, src["original_name"])
    vectors = emb.embed_passages([u.text for u in parsed.units]) if parsed.units else []
    chunks = [{
        "id": f"{source_id}:r{datetime.now():%y%m%d%H%M%S}:{i:04d}", "project_id": src["project_id"],
        "source_id": source_id, "seq": i, "locator": u.locator, "section": u.section, "modality": "text",
        "text": u.text, "embedding": v, "embedding_model": emb.signature(),
    } for i, (u, v) in enumerate(zip(parsed.units, vectors))]

    def _tx(tx):
        tx.run("MATCH (:Source {id: $sid})-[:HAS_CHUNK]->(c:Chunk) DETACH DELETE c", sid=source_id)
        tx.run("""
            MATCH (s:Source {id: $sid})
            SET s.content_hash = $h, s.size = $size, s.pages = $pages, s.needs_vision = $nv,
                s.parse_warnings = $warn, s.updated_at = $now
            WITH s
            UNWIND $chunks AS c
            CREATE (k:Chunk) SET k = c, k.status = 'approved', k.created_by = 'system'
            CREATE (s)-[:HAS_CHUNK]->(k)
        """, sid=source_id, h=hashlib.sha256(data).hexdigest(), size=len(data), pages=parsed.pages,
             nv=parsed.needs_vision, warn=parsed.warnings, now=_now(), chunks=chunks)
        tx.run("""
            UNWIND range(0, size($ids) - 2) AS i
            MATCH (a:Chunk {id: $ids[i]}), (b:Chunk {id: $ids[i + 1]})
            CREATE (a)-[:NEXT]->(b)
        """, ids=[c["id"] for c in chunks])
        _audit(tx, src["project_id"], "REFRESH_SOURCE_CONTENT", source_id, actor,
               {"old_hash": src.get("content_hash"), "chunks": len(chunks)})

    with session() as s:
        s.execute_write(_tx)
    return len(chunks)


def register_unregistered(project_id: str, rels: list[str], *, context_note: str = "",
                          actor: str = "user", on_progress=None) -> list:
    """폴더 스캔: 디스크에만 있는 파일을 그 자리에서 등록 (복사하지 않음). 분류 제안은 검토함으로 간다.
    표준 폴더(예: 02_research)에 넣어 둔 파일은 그 폴더를 분류 힌트로 쓴다."""
    from core.ingest import pipeline

    results = []
    root = storage.project_root(project_id).resolve()
    for i, rel in enumerate(rels):
        p = storage.abs_path(rel)
        if root not in p.parents or not p.is_file():
            results.append(pipeline.IngestResult(rel, "error", "프로젝트 폴더 밖이거나 파일이 없습니다"))
            continue
        inner = p.relative_to(root).as_posix()        # '02_research/sub/a.pptx' (분류 힌트)
        try:
            r = pipeline.ingest_file(project_id, inner, p.read_bytes(), context_note=context_note,
                                     actor=actor, existing_rel=rel, folder_hint=folder_of(rel, project_id))
        except Exception as e:  # noqa: BLE001 - 한 파일 실패가 전체를 막지 않게
            r = pipeline.IngestResult(rel, "error", f"등록 실패: {e}")
        results.append(r)
        if on_progress:
            on_progress(i + 1, len(rels), rel)
    return results
