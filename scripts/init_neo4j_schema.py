"""Neo4j에 Core 스키마(제약조건/인덱스)를 생성한다.

    python -m scripts.init_neo4j_schema --dry-run   # 실행할 Cypher만 출력
    python -m scripts.init_neo4j_schema             # 실제 적용 (IF NOT EXISTS, 기존 데이터 변경 없음)
"""

import argparse

from core.graph.neo4j_client import run, schema_statements


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    statements = schema_statements()
    for stmt in statements:
        first_line = stmt.splitlines()[0]
        if args.dry_run:
            print(stmt + ";\n")
        else:
            run(stmt)
            print("OK ", first_line)

    if not args.dry_run:
        rows = run("SHOW CONSTRAINTS YIELD name RETURN count(*) AS c")
        idx = run("SHOW INDEXES YIELD name RETURN count(*) AS c")
        print(f"\nconstraints={rows[0]['c']} indexes={idx[0]['c']}")
    print(f"\n{len(statements)} statements {'(dry-run)' if args.dry_run else 'applied'}")


if __name__ == "__main__":
    main()
