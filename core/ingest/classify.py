"""업로드 파일 분류 제안 (category / phase / sensitivity / title).

현재는 규칙 기반: 폴더 경로·파일명·문서 제목·본문 앞부분에서 taxonomy 의 keywords 를 찾는다.
결과는 항상 FILE_CLASSIFICATION 제안으로 검토함에 올라가고, 사람이 확정한다.
Claude 키가 연결되면 suggest_with_llm 으로 교체/보강한다 (TODO P2).
"""

from __future__ import annotations

import re
from pathlib import Path

from core.config import source_taxonomy

CONFIDENTIAL_RE = re.compile(r"대외비|기밀|비밀|confidential|secret|극비", re.IGNORECASE)
_DATE_RE = re.compile(r"(?<!\d)(20\d{2}[-_.]?\d{2}[-_.]?\d{2}|\d{6})(?!\d)")
_VER_RE = re.compile(r"[_\s-]*(v\d+(\.\d+)*|ver\d+|rev\d+|최종|final|수정본?|\(\d+\))$", re.IGNORECASE)

# format 만으로 추정할 때의 기본값
_FORMAT_DEFAULT = {"XLSX": "DAT", "IMAGE": "MTG", "NOTE": "WIP"}


def clean_title(filename: str) -> str:
    stem = Path(filename.replace("\\", "/")).stem
    stem = _DATE_RE.sub(" ", stem)
    for _ in range(3):
        stem = _VER_RE.sub("", stem.strip())
    stem = re.sub(r"[_]+", " ", stem)
    return re.sub(r"\s+", " ", stem).strip(" -.") or Path(filename).stem


def suggest(filename: str, fmt: str, title: str | None, text_head: str, current_phase: str,
            previous: dict | None = None, folder_hint: str | None = None) -> dict:
    """분류 제안. previous = 같은 파일의 이전 버전 Source (있으면 그 분류를 이어받는다).
    folder_hint = 사용자가 직접 넣어 둔 프로젝트 폴더(예: '02_research'). 그 폴더의 카테고리 안에서 고른다."""
    tax = source_taxonomy()
    cats = {c["code"]: c for c in tax["categories"]}
    final_title = re.sub(r"\s+", " ", title or "").strip() or clean_title(filename)   # PPT 줄바꿈(\x0b) 등 정리
    sensitivity = "CONFIDENTIAL" if CONFIDENTIAL_RE.search(f"{filename} {title or ''} {text_head[:1000]}") else "INTERNAL"

    if previous and previous.get("category"):
        return {
            "category": previous["category"],
            "phase": previous.get("phase") or current_phase,
            "sensitivity": previous.get("sensitivity") or sensitivity,
            "title": previous.get("title") or final_title,
            "confidence": 0.9,
            "rationale": f"이전 버전(v{previous.get('version', 1)})의 분류를 이어받음",
        }

    path = filename.replace("\\", "/").lower()
    folder, name = (path.rsplit("/", 1) if "/" in path else ("", path))
    fields = [(folder, 2.0, "폴더명"), (name, 2.0, "파일명"), ((title or "").lower(), 1.0, "문서 제목"),
              (text_head[:600].lower(), 0.5, "본문")]
    scores: dict[str, float] = {}
    hits: dict[str, list[str]] = {}
    for code, cat in cats.items():
        for kw in cat.get("keywords") or []:
            k = str(kw).lower()
            for text, weight, where in fields:
                if k and k in text:
                    scores[code] = scores.get(code, 0) + weight
                    hits.setdefault(code, []).append(f"{where}:'{kw}'")

    in_folder = [c for c, cat in cats.items() if folder_hint and cat.get("folder") == folder_hint
                 and folder_hint != "00_inbox"]
    if in_folder:
        scored = {c: scores[c] for c in in_folder if c in scores}
        if scored:
            best = max(scored, key=scored.get)
            confidence = min(0.85, 0.6 + 0.05 * scored[best])
            rationale = f"폴더 위치 '{folder_hint}' + 키워드 " + ", ".join(dict.fromkeys(hits[best]))
        else:
            best, confidence = in_folder[0], 0.5
            rationale = f"폴더 위치 '{folder_hint}' 기준 (같은 폴더의 다른 분류: " \
                        f"{', '.join(cats[c]['name'] for c in in_folder[1:]) or '없음'})"
    elif scores:
        best = max(scores, key=scores.get)
        ranked = sorted(scores.values(), reverse=True)
        margin = ranked[0] - (ranked[1] if len(ranked) > 1 else 0)
        confidence = min(0.75, 0.35 + 0.1 * ranked[0] + 0.05 * margin)
        rationale = "키워드 " + ", ".join(dict.fromkeys(hits[best]))
        others = [c for c in sorted(scores, key=scores.get, reverse=True) if c != best][:2]
        if others:
            rationale += f" (다른 후보: {', '.join(cats[c]['name'] for c in others)})"
    elif fmt in _FORMAT_DEFAULT:
        best, confidence = _FORMAT_DEFAULT[fmt], 0.3
        rationale = f"키워드 없음 → {fmt} 형식의 일반적 분류"
    else:
        best, confidence, rationale = "ETC", 0.2, "판단 근거 없음 → 직접 분류 필요"

    return {
        "category": best,
        "phase": cats[best].get("default_phase") or current_phase,
        "sensitivity": sensitivity,
        "title": final_title,
        "confidence": round(confidence, 2),
        "rationale": rationale + ("; 대외비 표시 발견" if sensitivity == "CONFIDENTIAL" else ""),
    }
