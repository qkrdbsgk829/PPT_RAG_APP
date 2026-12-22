"""원본 파일 저장소: workspace/{project_id}/{폴더}/{파일}.

    workspace/
      {project_id}/
        00_inbox/         업로드 직후 (분류 확정 전)
        01_brief/ … 05_deliverables/   분류 승인 시 카테고리 폴더로 이동
        99_archive/       새 버전에 밀려난 이전 버전
        .derived/         파싱 결과 등 재생성 가능한 파일

DB(Source.path)에는 workspace 기준 상대경로를 '/' 로 저장한다.
업로드 파일명은 신뢰할 수 없으므로 폴더·파일 이름은 모두 이 모듈에서 만든다.
"""

from __future__ import annotations

import re
import shutil
from datetime import datetime
from pathlib import Path

from core.config import WORKSPACE_DIR, source_taxonomy

INBOX = "00_inbox"
ARCHIVE = "99_archive"
_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


class StorageError(Exception):
    pass


def safe_component(name: str, max_len: int = 80) -> str:
    """파일/폴더 이름 한 칸으로 쓸 수 있게 정리 (경로 구분자·예약어 제거)."""
    name = _BAD.sub("_", name or "").strip(" .")
    name = re.sub(r"\s+", " ", name)
    name = re.sub(r"_+", "_", name)
    if not name or name.upper() in _RESERVED:
        name = "file"
    return name[:max_len].rstrip(" .")


def project_root(project_id: str) -> Path:
    return WORKSPACE_DIR / safe_component(project_id)


def ensure_project_dirs(project_id: str) -> Path:
    root = project_root(project_id)
    for folder in source_taxonomy()["project_folders"]:
        (root / folder).mkdir(parents=True, exist_ok=True)
    return root


def abs_path(rel: str) -> Path:
    p = (WORKSPACE_DIR / rel).resolve()
    if WORKSPACE_DIR.resolve() not in p.parents:
        raise StorageError(f"workspace 밖 경로: {rel}")
    return p


def rel_path(p: Path) -> str:
    return p.resolve().relative_to(WORKSPACE_DIR.resolve()).as_posix()


def _unique(path: Path) -> Path:
    if not path.exists():
        return path
    for i in range(2, 1000):
        cand = path.with_name(f"{path.stem} ({i}){path.suffix}")
        if not cand.exists():
            return cand
    raise StorageError(f"같은 이름 파일이 너무 많습니다: {path.name}")


def category_folder(category: str | None) -> str:
    for c in source_taxonomy()["categories"]:
        if c["code"] == category:
            return c["folder"]
    return INBOX


def standard_name(title: str, category: str, version: int, ext: str, date: datetime) -> str:
    """{date:%Y%m%d}_{category}_{title}_v{version}{ext}"""
    return f"{date:%Y%m%d}_{category}_{safe_component(title, 60)}_v{version}{ext.lower()}"


def save_to_inbox(project_id: str, source_id: str, original_name: str, data: bytes) -> str:
    root = ensure_project_dirs(project_id)
    base = Path(original_name.replace("\\", "/")).name          # 업로드 경로의 마지막 이름만
    target = _unique(root / INBOX / f"{source_id[-8:]}_{safe_component(base)}")
    target.write_bytes(data)
    return rel_path(target)


def move(rel: str, project_id: str, folder: str, filename: str) -> str:
    """파일을 프로젝트의 folder/filename 으로 옮기고 새 상대경로를 돌려준다."""
    src = abs_path(rel)
    if folder not in source_taxonomy()["project_folders"]:
        raise StorageError(f"알 수 없는 폴더: {folder}")
    dst_dir = ensure_project_dirs(project_id) / folder
    dst = dst_dir / safe_component(filename, 120)
    if src == dst:
        return rel
    if not src.exists():
        raise StorageError(f"원본 파일이 없습니다: {rel}")
    dst = _unique(dst)
    shutil.move(str(src), str(dst))
    return rel_path(dst)


def tree(project_id: str) -> dict[str, list[dict]]:
    """폴더별 실제 파일 목록 (DB와 무관하게 디스크 기준)."""
    root = project_root(project_id)
    out: dict[str, list[dict]] = {}
    for folder in source_taxonomy()["project_folders"]:
        if folder.startswith("."):
            continue
        d = root / folder
        files = sorted(d.iterdir()) if d.exists() else []
        out[folder] = [{"name": f.name, "size": f.stat().st_size, "rel": rel_path(f)} for f in files if f.is_file()]
    return out
