"""자료 등록 파이프라인.

    업로드 → (중복·버전 확인) → 00_inbox 저장 → 파싱 → 청크 임베딩 → Source/Chunk 기록
           → FILE_CLASSIFICATION 제안 (검토함)  ──승인──▶  카테고리 폴더로 이동 + 검색 대상(approved)

- Source.status: inbox(분류 대기, 검색 제외) → approved(검색 대상) / superseded(새 버전에 대체) / archived
- 같은 내용(해시) 파일은 다시 등록하지 않는다.
- 같은 이름 파일이 다시 올라오면 새 버전(vN+1)으로 등록하고, 승인 시 이전 버전은 99_archive 로 옮긴다.
- '직접 분류'를 고르면 제안을 만든 뒤 사용자 결정으로 바로 승인한다 (감사 기록은 동일하게 남음).
"""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from core import embedding as emb
from core.graph.neo4j_client import run, session
from core.ingest import classify, parsers, storage

LIVE_STATUSES = ["inbox", "approved"]


@dataclass
class IngestResult:
    filename: str
    status: str                     # created | new_version | duplicate | unsupported | error
    message: str
    source_id: str | None = None
    proposal_id: str | None = None
    chunks: int = 0
    suggestion: dict | None = None
    warnings: list[str] = field(default_factory=list)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _base_name(name: str) -> str:
    return Path(name.replace("\\", "/")).name


# ------------------------------------------------------------
# 조회
# ------------------------------------------------------------
def list_sources(project_id: str, statuses: list[str] | None = None) -> list[dict]:
    return run("""
        MATCH (p:Project {id: $pid})-[:HAS_SOURCE]->(s:Source)
        WHERE $statuses IS NULL OR s.status IN $statuses
        OPTIONAL MATCH (s)-[:HAS_CHUNK]->(c:Chunk)
        WITH s, count(c) AS chunks
        OPTIONAL MATCH (q:Proposal {kind: 'FILE_CLASSIFICATION', status: 'pending'})-[:TARGETS]->(s)
        RETURN s {.*, embedding: null} AS s, chunks, q.id AS pending_proposal
        ORDER BY s.uploaded_at DESC
    """, pid=project_id, statuses=statuses)


def _find_duplicate(project_id: str, content_hash: str) -> dict | None:
    rows = run("""
        MATCH (s:Source {project_id: $pid, content_hash: $h})
        WHERE s.status IN $live RETURN s.id AS id, s.title AS title, s.status AS status LIMIT 1
    """, pid=project_id, h=content_hash, live=LIVE_STATUSES)
    return rows[0] if rows else None


def _find_previous(project_id: str, base_name: str) -> dict | None:
    rows = run("""
        MATCH (s:Source {project_id: $pid, original_name: $name})
        WHERE s.status IN $live
        RETURN s {.id, .title, .category, .phase, .sensitivity, .version, .status} AS s
        ORDER BY s.version DESC LIMIT 1
    """, pid=project_id, name=base_name, live=LIVE_STATUSES)
    return rows[0]["s"] if rows else None


def _current_phase(project_id: str) -> str:
    rows = run("MATCH (p:Project {id: $pid}) RETURN p.current_phase AS ph", pid=project_id)
    if not rows:
        raise ValueError(f"프로젝트가 없습니다: {project_id}")
    return rows[0]["ph"] or "PRE"


# ------------------------------------------------------------
# 등록
# ------------------------------------------------------------
def ingest_file(project_id: str, filename: str, data: bytes, *, context_note: str = "",
                manual: dict | None = None, actor: str = "user", existing_rel: str | None = None,
                folder_hint: str | None = None) -> IngestResult:
    """파일 1개 등록. filename 은 폴더 업로드 시 'folder/sub/file.pptx' 형태일 수 있다(분류 힌트로만 사용).
    existing_rel: 이미 workspace 안에 있는 파일을 그 자리에서 등록할 때(폴더 스캔) 그 상대경로.
                  이 경우 파일을 복사하지 않고, DB 기록이 실패해도 파일을 지우지 않는다."""
    base = _base_name(filename)
    fmt = parsers.detect_format(base)
    if not fmt:
        return IngestResult(filename, "unsupported", f"지원하지 않는 형식: {Path(base).suffix or '(확장자 없음)'}")
    if parsers.legacy_hint(base):
        return IngestResult(filename, "unsupported", parsers.legacy_hint(base))

    content_hash = hashlib.sha256(data).hexdigest()
    dup = _find_duplicate(project_id, content_hash)
    if dup:
        return IngestResult(filename, "duplicate", f"이미 등록된 파일과 내용이 같습니다: {dup['title']}",
                            source_id=dup["id"])

    previous = _find_previous(project_id, base)
    version = (previous["version"] or 1) + 1 if previous else 1
    source_id = f"{project_id}:src:{uuid.uuid4().hex[:12]}"
    now = _now()

    parsed = parsers.parse(fmt, data, base)
    head = "\n".join(u.text for u in parsed.units[:3])
    suggestion = classify.suggest(filename, fmt, parsed.title, head, _current_phase(project_id), previous,
                                  folder_hint=folder_hint)

    vectors = emb.embed_passages([u.text for u in parsed.units]) if parsed.units else []
    rel = existing_rel or storage.save_to_inbox(project_id, source_id, base, data)

    chunks = [{
        "id": f"{source_id}:{i:04d}", "project_id": project_id, "source_id": source_id, "seq": i,
        "locator": u.locator, "section": u.section, "modality": "text", "text": u.text,
        "embedding": v, "embedding_model": emb.signature(),
    } for i, (u, v) in enumerate(zip(parsed.units, vectors))]

    source = {
        "id": source_id, "project_id": project_id, "title": suggestion["title"], "format": fmt,
        "category": None, "phase": None, "sensitivity": None,
        "path": rel, "storage": "workspace", "original_name": base, "original_path": filename,
        "content_hash": content_hash, "size": len(data), "version": version,
        "context_note": context_note or None, "summary": None, "uploaded_at": now.isoformat(),
        "uploaded_by": actor, "status": "inbox", "pages": parsed.pages,
        "needs_vision": parsed.needs_vision, "parse_warnings": parsed.warnings,
    }
    payload = {k: suggestion[k] for k in ("category", "phase", "sensitivity", "title")}
    proposal_id = f"{source_id}:prop:FILE_CLASSIFICATION"

    def _write(tx):
        tx.run("""
            MATCH (p:Project {id: $pid})
            CREATE (s:Source) SET s = $source, s.created_by = $actor, s.schema_version = 1
            CREATE (p)-[:HAS_SOURCE]->(s)
            WITH s
            UNWIND $chunks AS c
            CREATE (k:Chunk) SET k = c, k.status = 'approved', k.created_by = 'system'
            CREATE (s)-[:HAS_CHUNK]->(k)
        """, pid=project_id, source=source, chunks=chunks, actor=actor)
        tx.run("""
            UNWIND range(0, size($ids) - 2) AS i
            MATCH (a:Chunk {id: $ids[i]}), (b:Chunk {id: $ids[i + 1]})
            CREATE (a)-[:NEXT]->(b)
        """, ids=[c["id"] for c in chunks])
        if previous:
            tx.run("""
                MATCH (n:Source {id: $new}), (o:Source {id: $old})
                MERGE (n)-[:SUPERSEDES]->(o)
            """, new=source_id, old=previous["id"])
        tx.run("""
            MATCH (s:Source {id: $sid})
            CREATE (q:Proposal {id: $qid, project_id: $pid, kind: 'FILE_CLASSIFICATION', status: 'pending',
                                payload: $payload, confidence: $conf, rationale: $why,
                                evidence_chunks: $ev, created_at: $now, created_by: 'system'})
            CREATE (q)-[:TARGETS]->(s)
            CREATE (:AuditEvent {id: randomUUID(), project_id: $pid, action: 'UPLOAD_SOURCE',
                                 target_id: $sid, actor: $actor, at: $now, after: $after})
        """, sid=source_id, qid=proposal_id, pid=project_id,
             payload=json.dumps(payload, ensure_ascii=False), conf=suggestion["confidence"],
             why=suggestion["rationale"], ev=[c["id"] for c in chunks[:3]], now=now.isoformat(),
             actor=actor, after=json.dumps({"file": filename, "version": version, "chunks": len(chunks)},
                                           ensure_ascii=False))

    try:
        with session() as s:
            s.execute_write(_write)
    except Exception:
        # DB 기록 실패 시 inbox 에 남은 파일 정리 (사용자가 넣어 둔 파일은 그대로 둔다)
        if not existing_rel:
            storage.abs_path(rel).unlink(missing_ok=True)
        raise

    result = IngestResult(
        filename, "new_version" if previous else "created",
        f"v{version} 등록 (이전 버전을 대체 예정)" if previous else "등록 완료",
        source_id=source_id, proposal_id=proposal_id, chunks=len(chunks),
        suggestion=suggestion, warnings=parsed.warnings,
    )
    if manual:
        from core.hitl import review

        review.approve(proposal_id, edits=manual, actor=actor, note="업로드 시 직접 분류")
        result.message += " · 직접 분류로 확정"
    return result


def add_note(project_id: str, title: str, body: str, *, category: str, phase: str,
             sensitivity: str = "INTERNAL", note_date: str | None = None, actor: str = "user") -> IngestResult:
    """앱에서 직접 쓴 진행 메모·확인된 정보를 .md 파일로 만들어 등록 (작성자가 분류를 정하므로 바로 확정)."""
    date = note_date or _now().date().isoformat()
    md = f"# {title}\n\n- 날짜: {date}\n- 작성: {actor}\n\n{body.strip()}\n"
    fname = f"{date.replace('-', '')}_{storage.safe_component(title, 60)}.md"
    return ingest_file(project_id, fname, md.encode("utf-8"), actor=actor,
                       manual={"category": category, "phase": phase, "sensitivity": sensitivity, "title": title})


# ------------------------------------------------------------
# 분류 승인 후 파일 정리 (review.approve 에서 호출)
# ------------------------------------------------------------
def relocate_source(source_id: str) -> str | None:
    """승인된 분류대로 파일을 카테고리 폴더로 옮기고 표준 파일명으로 바꾼다. 이전 버전은 99_archive 로."""
    rows = run("""
        MATCH (s:Source {id: $sid})
        OPTIONAL MATCH (s)-[:SUPERSEDES]->(o:Source)
        RETURN s {.*, embedding: null} AS s, collect(o {.id, .path, .storage, .status}) AS olds
    """, sid=source_id)
    if not rows:
        return None
    s, olds = rows[0]["s"], rows[0]["olds"]
    if s.get("storage") != "workspace" or not s.get("category"):
        return None

    uploaded = datetime.fromisoformat(s["uploaded_at"])
    ext = Path(s["original_name"]).suffix
    new_rel = storage.move(
        s["path"], s["project_id"], storage.category_folder(s["category"]),
        storage.standard_name(s.get("title") or Path(s["original_name"]).stem, s["category"],
                              s.get("version") or 1, ext, uploaded),
    )
    run("MATCH (s:Source {id: $sid}) SET s.path = $p", sid=source_id, p=new_rel)

    for o in olds:
        if o.get("storage") == "workspace" and o.get("status") == "superseded" and "/99_archive/" not in f"/{o['path']}":
            try:
                arch = storage.move(o["path"], s["project_id"], storage.ARCHIVE, Path(o["path"]).name)
                run("MATCH (o:Source {id: $id}) SET o.path = $p", id=o["id"], p=arch)
            except storage.StorageError:
                pass
    return new_rel


def archive_source(source_id: str, actor: str = "user") -> None:
    """자료를 보관 처리: 검색에서 제외하고 99_archive 로 이동."""
    rows = run("MATCH (s:Source {id: $sid}) RETURN s {.*, embedding: null} AS s", sid=source_id)
    if not rows:
        return
    s = rows[0]["s"]
    path = s["path"]
    if s.get("storage") == "workspace":
        path = storage.move(s["path"], s["project_id"], storage.ARCHIVE, Path(s["path"]).name)
    run("""
        MATCH (s:Source {id: $sid}) SET s.status = 'archived', s.path = $p, s.archived_at = $now
        WITH s
        OPTIONAL MATCH (q:Proposal {status: 'pending'})-[:TARGETS]->(s)
        SET q.status = 'rejected', q.decided_by = $actor, q.decided_at = $now, q.decision_note = '자료 보관 처리'
        WITH DISTINCT s
        CREATE (:AuditEvent {id: randomUUID(), project_id: s.project_id, action: 'ARCHIVE_SOURCE',
                             target_id: s.id, actor: $actor, at: $now})
    """, sid=source_id, p=path, now=_now().isoformat(), actor=actor)


def set_context_note(source_id: str, note: str, actor: str = "user") -> None:
    run("""
        MATCH (s:Source {id: $sid}) SET s.context_note = $note
        CREATE (:AuditEvent {id: randomUUID(), project_id: s.project_id, action: 'SET_CONTEXT_NOTE',
                             target_id: s.id, actor: $actor, at: $now, after: $note})
    """, sid=source_id, note=note, actor=actor, now=_now().isoformat())
