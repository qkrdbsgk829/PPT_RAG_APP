"""Neo4j 접속 및 공통 쿼리 헬퍼."""

from __future__ import annotations

import re
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path
from typing import Any, Iterator

from neo4j import Driver, GraphDatabase, Session

from core import config

SCHEMA_FILE = Path(__file__).with_name("schema.cypher")

# 도메인 라벨/관계 타입은 Cypher 파라미터로 넘길 수 없으므로,
# SchemaType으로 승인된 이름만 이 규칙을 통과시켜 쿼리에 삽입한다.
_LABEL_RE = re.compile(r"^[A-Z][A-Za-z0-9]{0,63}$")
_REL_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")


@lru_cache
def get_driver() -> Driver:
    if not config.NEO4J_PASSWORD:
        raise RuntimeError("NEO4J_PASSWORD가 설정되지 않았습니다 (.env 확인)")
    driver = GraphDatabase.driver(
        config.NEO4J_URI,
        auth=(config.NEO4J_USERNAME, config.NEO4J_PASSWORD),
        # 아직 값이 없는 선택 속성(context_note 등) 조회 시 'property key does not exist' 경고가
        # 반복 출력되는 것을 막는다. DEPRECATION 등 다른 경고는 유지.
        notifications_disabled_classifications=["UNRECOGNIZED"],
    )
    driver.verify_connectivity()
    return driver


@contextmanager
def session() -> Iterator[Session]:
    with get_driver().session(database=config.NEO4J_DATABASE) as s:
        yield s


def run(query: str, **params: Any) -> list[dict]:
    with session() as s:
        return [r.data() for r in s.run(query, **params)]


def safe_label(name: str) -> str:
    if not _LABEL_RE.match(name):
        raise ValueError(f"Invalid node label: {name!r} (PascalCase 영문/숫자만 허용)")
    return name


def safe_rel_type(name: str) -> str:
    if not _REL_RE.match(name):
        raise ValueError(f"Invalid relationship type: {name!r} (UPPER_SNAKE_CASE만 허용)")
    return name


def schema_statements() -> list[str]:
    text = SCHEMA_FILE.read_text(encoding="utf-8")
    text = text.replace("{{EMBEDDING_DIM}}", str(config.EMBEDDING_DIM))
    lines = [re.sub(r"\s*//.*$", "", ln) for ln in text.splitlines()]
    return [stmt.strip() for stmt in "\n".join(lines).split(";") if stmt.strip()]
