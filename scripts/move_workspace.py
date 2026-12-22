"""원본 파일 저장소(workspace)를 다른 위치로 옮길 때 쓰는 스크립트.

DB(Source.path)에는 workspace 기준 상대 경로만 저장되므로, 폴더를 그대로 옮기고
.env 의 WORKSPACE_DIR 만 바꾸면 DB 수정은 필요 없다. 이 스크립트는
1) 현재 workspace를 새 위치로 복사하고  2) 파일 수·크기·해시를 대조하고
3) DB에 등록된 모든 파일이 새 위치에 있는지 확인한다.
원본은 지우지 않는다. 확인 후 .env 를 바꾸고 앱을 재시작한 다음 직접 정리하면 된다.

    python -m scripts.move_workspace "D:/ProjectFiles"           # 복사 + 검증
    python -m scripts.move_workspace "D:/ProjectFiles" --check   # 검증만 (이미 복사한 경우)
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
from pathlib import Path

from core.config import WORKSPACE_DIR
from core.graph.neo4j_client import run


def _files(root: Path) -> dict[str, Path]:
    return {p.relative_to(root).as_posix(): p for p in root.rglob("*") if p.is_file()}


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def verify(src: Path, dst: Path) -> list[str]:
    problems: list[str] = []
    a, b = _files(src), _files(dst)
    for rel, p in a.items():
        q = b.get(rel)
        if q is None:
            problems.append(f"누락: {rel}")
        elif p.stat().st_size != q.stat().st_size or _sha(p) != _sha(q):
            problems.append(f"내용 불일치: {rel}")
    rows = run(
        "MATCH (s:Source) WHERE s.storage = 'workspace' AND s.path IS NOT NULL "
        "RETURN s.id AS id, s.path AS path"
    )
    for r in rows:
        if not (dst / r["path"]).is_file():
            problems.append(f"DB 등록 파일 없음: {r['path']} ({r['id']})")
    print(f"원본 {len(a)}개 / 대상 {len(b)}개 파일, DB 등록 {len(rows)}건 확인")
    return problems


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("target", help="새 workspace 위치 (절대 경로 권장)")
    ap.add_argument("--check", action="store_true", help="복사하지 않고 검증만")
    args = ap.parse_args()

    src = WORKSPACE_DIR.resolve()
    dst = Path(args.target).expanduser().resolve()
    if dst == src or src in dst.parents:
        print("대상이 현재 workspace와 같거나 그 안에 있습니다.")
        return 2
    print(f"현재: {src}\n대상: {dst}")

    if not args.check:
        if dst.exists() and any(dst.iterdir()):
            print("대상 폴더가 비어 있지 않습니다. 비어 있는 폴더를 지정하거나 --check 로 검증만 하세요.")
            return 2
        shutil.copytree(src, dst, dirs_exist_ok=True)
        print("복사 완료")

    problems = verify(src, dst)
    if problems:
        print(f"문제 {len(problems)}건:")
        for p in problems[:50]:
            print("  -", p)
        return 1
    print("\n검증 통과. 다음 순서로 전환하세요:")
    print(f'  1) .env 에 WORKSPACE_DIR={dst.as_posix()} 로 변경')
    print("  2) 앱 재시작 후 자료관리에서 파일 다운로드가 되는지 확인")
    print(f"  3) 이상 없으면 기존 폴더({src}) 정리")
    return 0


if __name__ == "__main__":
    sys.exit(main())
