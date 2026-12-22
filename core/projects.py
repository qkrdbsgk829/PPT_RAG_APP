"""프로젝트 생성·조회·단계 변경. 프로젝트 = 그래프의 Project 노드 + workspace/{id}/ 폴더."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from core.config import source_taxonomy
from core.graph.neo4j_client import run
from core.ingest import storage

PROJECT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,39}$")


class ProjectError(Exception):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def list_projects() -> list[dict]:
    return run("""
        MATCH (p:Project)
        OPTIONAL MATCH (p)-[:HAS_SOURCE]->(s:Source)
        WITH p, count(s) AS sources, sum(CASE WHEN s.status = 'inbox' THEN 1 ELSE 0 END) AS inbox
        RETURN p.id AS id, p.name AS name, p.description AS description, p.client AS client,
               p.goal AS goal, p.current_phase AS current_phase, p.status AS status,
               p.start_date AS start_date, p.end_date AS end_date, sources, inbox
        ORDER BY p.created_at DESC
    """)


def get_project(project_id: str) -> dict | None:
    rows = [p for p in list_projects() if p["id"] == project_id]
    return rows[0] if rows else None


def create_project(project_id: str, name: str, description: str = "", client: str = "",
                   goal: str = "", current_phase: str = "PRE",
                   start_date: str | None = None, end_date: str | None = None) -> dict:
    project_id = (project_id or "").strip().lower()
    if not PROJECT_ID_RE.match(project_id):
        raise ProjectError("프로젝트 코드는 영문 소문자·숫자·하이픈 2~40자여야 합니다 (예: kolon-dx-2027).")
    if not name.strip():
        raise ProjectError("프로젝트 이름을 입력하세요.")
    if run("MATCH (p:Project {id: $id}) RETURN p.id AS id", id=project_id):
        raise ProjectError(f"이미 있는 프로젝트 코드입니다: {project_id}")
    phases = source_taxonomy()["phases"]
    if current_phase not in {p["code"] for p in phases}:
        raise ProjectError(f"알 수 없는 단계: {current_phase}")

    run("""
        CREATE (p:Project {id: $pid})
        SET p.project_id = $pid, p.name = $name, p.description = $desc, p.client = $client,
            p.goal = $goal, p.status = 'active', p.current_phase = $phase,
            p.start_date = $start, p.end_date = $end, p.created_at = $now,
            p.created_by = 'user', p.schema_version = 1
        WITH p
        UNWIND $phases AS ph
        MERGE (f:Phase {id: $pid + ':' + ph.code})
        SET f.project_id = $pid, f.code = ph.code, f.name = ph.name, f.order = ph.order
        MERGE (p)-[:HAS_PHASE]->(f)
        WITH DISTINCT p
        CREATE (a:AuditEvent {id: randomUUID(), project_id: $pid, action: 'CREATE_PROJECT',
                              target_id: $pid, actor: 'user', at: $now})
    """, pid=project_id, name=name.strip(), desc=description, client=client, goal=goal,
         phase=current_phase, start=start_date, end=end_date, now=_now(), phases=phases)
    storage.ensure_project_dirs(project_id)
    return get_project(project_id)


def update_project(project_id: str, **fields) -> None:
    allowed = {"name", "description", "client", "goal", "current_phase", "status", "start_date", "end_date"}
    data = {k: v for k, v in fields.items() if k in allowed}
    if "current_phase" in data and data["current_phase"] not in {p["code"] for p in source_taxonomy()["phases"]}:
        raise ProjectError(f"알 수 없는 단계: {data['current_phase']}")
    run("""
        MATCH (p:Project {id: $pid}) SET p += $data, p.updated_at = $now
        CREATE (a:AuditEvent {id: randomUUID(), project_id: $pid, action: 'UPDATE_PROJECT',
                              target_id: $pid, actor: 'user', at: $now, after: $after})
    """, pid=project_id, data=data, now=_now(), after=json.dumps(data, ensure_ascii=False))
