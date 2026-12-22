"""자료관리: 프로젝트 생성, 파일·폴더 업로드, 진행 메모 기록, 프로젝트 폴더별 자료 정리."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import streamlit as st

from core.config import source_taxonomy
from core.ingest import maintenance, parsers, pipeline, storage
from core import projects as P

st.set_page_config(page_title="자료관리", page_icon="🗂️", layout="wide")

TAX = source_taxonomy()
CATS = {c["code"]: c for c in TAX["categories"]}
PHASES = {p["code"]: p["name"] for p in TAX["phases"]}
SENS = {s["code"]: s["name"] for s in TAX["sensitivities"]}
FOLDER_NAMES = {
    "00_inbox": "00 수신함 (분류 대기)", "01_brief": "01 요구사항·배경", "02_research": "02 조사·기술·데이터",
    "03_working": "03 계획·작업 초안", "04_meetings": "04 회의·인터뷰", "05_deliverables": "05 산출물",
    "99_archive": "99 보관 (이전 버전)",
}
STATUS_BADGE = {"inbox": "🟡 분류 대기", "approved": "🟢 검색 중", "superseded": "⚪ 이전 버전", "archived": "⚫ 보관"}
RESULT_BADGE = {"created": "✅ 등록", "new_version": "🔁 새 버전", "duplicate": "⏭️ 중복", "unsupported": "⛔ 미지원",
                "error": "❌ 오류"}


def cat_label(code: str | None) -> str:
    return f"{CATS[code]['name']}" if code in CATS else "미분류"


def review_link(where, label: str, icon: str) -> None:
    try:
        where.page_link("pages/2_검토함.py", label=label, icon=icon)
    except Exception:  # noqa: BLE001 — 단독 실행 등으로 페이지 목록이 없을 때
        where.caption(f"{icon} {label} (사이드바의 '검토함' 메뉴)")


def flash(msg: str, kind: str = "success") -> None:
    st.session_state["_flash_upload"] = (kind, msg)


# ------------------------------------------------------------
# 프로젝트 만들기 폼
# ------------------------------------------------------------
def project_form(key: str) -> None:
    with st.form(key, clear_on_submit=False):
        c1, c2 = st.columns([2, 1])
        name = c1.text_input("프로젝트 이름 *", placeholder="예: 코오롱 DX 전략 수립")
        pid = c2.text_input("프로젝트 코드 *", placeholder="예: kolon-dx-2027",
                            help="영문 소문자·숫자·하이픈. 폴더 이름과 DB 키로 쓰이며 나중에 바꿀 수 없습니다.")
        c3, c4 = st.columns(2)
        client = c3.text_input("고객사 / 부서")
        phase = c4.selectbox("현재 단계", list(PHASES), format_func=PHASES.get)
        goal = st.text_input("프로젝트 목표 (한 줄)")
        desc = st.text_area("설명", height=80)
        c5, c6 = st.columns(2)
        start = c5.date_input("시작일", value=date.today())
        end = c6.date_input("종료 예정일", value=None)
        if st.form_submit_button("프로젝트 만들기", type="primary"):
            try:
                p = P.create_project(pid, name, desc, client, goal, phase,
                                     start.isoformat() if start else None, end.isoformat() if end else None)
                st.session_state["current_project_id"] = p["id"]
                flash(f"프로젝트를 만들었습니다: {p['name']} → workspace/{p['id']}/")
                st.rerun()
            except P.ProjectError as e:
                st.error(str(e))


# ------------------------------------------------------------
# 프로젝트 선택
# ------------------------------------------------------------
try:
    projects = P.list_projects()
except Exception as e:
    st.error(f"Neo4j에 연결할 수 없습니다: {type(e).__name__}: {e}")
    st.stop()

st.title("🗂️ 자료관리")

if "_flash_upload" in st.session_state:
    kind, msg = st.session_state.pop("_flash_upload")
    getattr(st, kind)(msg)

if not projects:
    st.info("먼저 프로젝트를 만드세요. 프로젝트마다 `workspace/{코드}/` 아래에 정리 폴더가 생깁니다.")
    project_form("first_project")
    st.stop()

with st.sidebar:
    ids = [p["id"] for p in projects]
    current = st.session_state.get("current_project_id")
    project = st.selectbox("프로젝트", projects, index=ids.index(current) if current in ids else 0,
                           format_func=lambda p: f"{p['name']}  ({p['inbox']} 대기)" if p["inbox"] else p["name"])
    st.session_state["current_project_id"] = project["id"]
    with st.popover("➕ 새 프로젝트", width="stretch"):
        project_form("new_project")

pid = project["id"]
cur_phase = project.get("current_phase") or "PRE"

st.caption(f"{project.get('client') or ''}  ·  현재 단계: **{PHASES.get(cur_phase, cur_phase)}**  ·  "
           f"저장 위치: `workspace/{pid}/`")
sources = pipeline.list_sources(pid)
by_status = {}
for r in sources:
    by_status[r["s"]["status"]] = by_status.get(r["s"]["status"], 0) + 1
m = st.columns(4)
m[0].metric("검색 중인 자료", by_status.get("approved", 0))
m[1].metric("분류 대기", by_status.get("inbox", 0))
m[2].metric("이전 버전·보관", by_status.get("superseded", 0) + by_status.get("archived", 0))
m[3].metric("검색 단위(청크)", sum(r["chunks"] for r in sources if r["s"]["status"] == "approved"))
if by_status.get("inbox"):
    review_link(st, f"분류 대기 {by_status['inbox']}건 → 검토함에서 확정하기", "✅")

tab_up, tab_note, tab_list, tab_scan, tab_set = st.tabs(
    ["📤 파일 올리기", "📝 진행 메모", "📁 프로젝트 자료", "🩺 점검·폴더 스캔", "⚙️ 프로젝트 설정"])

# ------------------------------------------------------------
# 1. 파일 올리기
# ------------------------------------------------------------
with tab_up:
    st.markdown(
        "파일을 올리면 **수신함(00_inbox)** 에 저장되고 내용이 검색 단위로 나뉩니다. "
        "분류(자료 종류·단계·보안등급)를 확정하면 해당 폴더로 옮겨지고 질문 검색에 쓰입니다."
    )
    mode = st.radio("올리는 방식", ["파일 여러 개", "폴더 통째로"], horizontal=True,
                    help="폴더를 올리면 폴더 이름도 분류 힌트로 씁니다 (예: '회의록/…' → 회의록).")
    with st.form("upload", clear_on_submit=True):
        files = st.file_uploader(
            "PPT · Excel · Word · PDF · 이미지 · 텍스트",
            type=parsers.supported_extensions(),
            accept_multiple_files="directory" if mode == "폴더 통째로" else True,
        )
        how = st.radio("분류 방식", ["자동 제안 → 검토함에서 확정 (권장)", "지금 직접 지정 (이번에 올리는 파일 전체)"])
        c = st.columns(3)
        m_cat = c[0].selectbox("자료 종류", list(CATS), format_func=lambda k: f"{CATS[k]['name']} → {CATS[k]['folder']}",
                               index=list(CATS).index("REF"))
        m_phase = c[1].selectbox("단계", list(PHASES), format_func=PHASES.get, index=list(PHASES).index(cur_phase))
        m_sens = c[2].selectbox("보안등급", list(SENS), format_func=SENS.get, index=list(SENS).index("INTERNAL"))
        st.caption("자료 종류·단계·보안등급은 '지금 직접 지정'을 골랐을 때만 적용됩니다.")
        note = st.text_area("이 자료의 맥락 (선택)", height=70,
                            placeholder="예: 고객 IT팀이 1차 인터뷰 후 보내준 현행 시스템 자료. 수치는 2026년 3분기 기준.")
        go = st.form_submit_button("등록", type="primary")

    if go and files:
        manual = None
        if how.startswith("지금"):
            manual = {"category": m_cat, "phase": m_phase, "sensitivity": m_sens}
        results = []
        bar = st.progress(0.0, text="등록 중…")
        for i, f in enumerate(files, start=1):
            bar.progress(i / len(files), text=f"{i}/{len(files)}  {f.name}")
            try:
                r = pipeline.ingest_file(pid, f.name, f.getvalue(), context_note=note.strip(),
                                         manual=manual)
            except Exception as e:  # noqa: BLE001
                r = pipeline.IngestResult(f.name, "error", f"{type(e).__name__}: {e}")
            results.append(r)
        bar.empty()
        st.session_state["_upload_results"] = results
        st.rerun()
    elif go:
        st.warning("올릴 파일을 선택하세요.")

    results = st.session_state.get("_upload_results")
    if results:
        st.subheader("방금 올린 결과")
        rows = []
        for r in results:
            sg = r.suggestion or {}
            rows.append({
                "파일": r.filename,
                "결과": RESULT_BADGE.get(r.status, r.status),
                "제안 분류": f"{cat_label(sg.get('category'))} / {PHASES.get(sg.get('phase'), '')}" if sg else "",
                "신뢰도": sg.get("confidence"),
                "검색 단위": r.chunks,
                "메모": " · ".join([r.message] + r.warnings),
            })
        st.dataframe(rows, hide_index=True, width="stretch",
                     column_config={"신뢰도": st.column_config.ProgressColumn(min_value=0, max_value=1, format="%.2f")})
        c1, c2 = st.columns([1, 4])
        if c1.button("결과 지우기"):
            st.session_state.pop("_upload_results")
            st.rerun()
        if any(r.status in ("created", "new_version") and "직접 분류" not in r.message for r in results):
            review_link(c2, "검토함에서 분류 확정하기", "✅")

    with st.expander("자료 종류별 저장 폴더"):
        st.dataframe(
            [{"자료 종류": c["name"], "설명": c["description"], "폴더": FOLDER_NAMES.get(c["folder"], c["folder"]),
              "자동 분류 키워드": ", ".join(map(str, c.get("keywords") or []))} for c in TAX["categories"]],
            hide_index=True, width="stretch",
        )

# ------------------------------------------------------------
# 2. 진행 메모 (확인된 정보 기록)
# ------------------------------------------------------------
with tab_note:
    st.markdown("회의에서 확인된 사실, 고객 요청 변경, 결정 사항처럼 **파일이 없는 정보**를 바로 기록합니다. "
                "메모는 `.md` 파일로 저장되고 즉시 검색 대상이 됩니다.")
    with st.form("note", clear_on_submit=True):
        c = st.columns([3, 1])
        n_title = c[0].text_input("제목 *", placeholder="예: 2차 인터뷰 — 재고 기준 변경 확인")
        n_date = c[1].date_input("날짜", value=date.today())
        c = st.columns(3)
        n_cat = c[0].selectbox("종류", list(CATS), index=list(CATS).index("MTG"),
                               format_func=lambda k: f"{CATS[k]['name']} → {CATS[k]['folder']}")
        n_phase = c[1].selectbox("단계", list(PHASES), format_func=PHASES.get, index=list(PHASES).index(cur_phase))
        n_sens = c[2].selectbox("보안등급", list(SENS), format_func=SENS.get, index=list(SENS).index("INTERNAL"))
        n_body = st.text_area("내용 *", height=220,
                              placeholder="- 확인된 사실\n- 결정 사항\n- 후속 조치 (담당/기한)\n\n마크다운 사용 가능")
        if st.form_submit_button("메모 저장", type="primary"):
            if not n_title.strip() or not n_body.strip():
                st.warning("제목과 내용을 입력하세요.")
            else:
                try:
                    r = pipeline.add_note(pid, n_title.strip(), n_body, category=n_cat, phase=n_phase,
                                          sensitivity=n_sens, note_date=n_date.isoformat())
                    flash(f"메모를 저장했습니다: {n_title} ({CATS[n_cat]['folder']})")
                    st.rerun()
                except Exception as e:  # noqa: BLE001
                    st.error(f"저장 실패: {type(e).__name__}: {e}")

    notes = [r for r in sources if r["s"].get("format") == "NOTE" and r["s"]["status"] == "approved"][:10]
    if notes:
        st.subheader("최근 메모")
        for r in notes:
            s = r["s"]
            with st.expander(f"{s['uploaded_at'][:10]} · {s['title']}  ({cat_label(s.get('category'))})"):
                try:
                    st.markdown(storage.abs_path(s["path"]).read_text(encoding="utf-8"))
                except (OSError, storage.StorageError):
                    st.caption("파일을 찾을 수 없습니다.")

# ------------------------------------------------------------
# 3. 프로젝트 자료 (폴더별)
# ------------------------------------------------------------
with tab_list:
    c = st.columns([2, 2, 3])
    show = c[0].radio("보기", ["현재 자료", "분류 대기", "이전 버전·보관", "전체"], horizontal=False)
    view = c[1].radio("묶음", ["폴더별", "단계별"])
    q = c[2].text_input("검색 (제목·파일명·맥락)")
    status_map = {"현재 자료": ["approved", "inbox"], "분류 대기": ["inbox"],
                  "이전 버전·보관": ["superseded", "archived"], "전체": None}
    allowed = status_map[show]
    rows = [r for r in sources if allowed is None or r["s"]["status"] in allowed]
    if q:
        ql = q.lower()
        rows = [r for r in rows if ql in " ".join(str(r["s"].get(k) or "") for k in
                                                 ("title", "original_name", "context_note")).lower()]
    if not rows:
        st.info("해당하는 자료가 없습니다.")

    def group_key(s: dict) -> str:
        if view == "단계별":
            return PHASES.get(s.get("phase"), "단계 미정")
        folder = Path(s.get("path") or "").parent.name if s.get("storage") == "workspace" else "(기존 이관 자료)"
        return FOLDER_NAMES.get(folder, folder)

    groups: dict[str, list] = {}
    for r in rows:
        groups.setdefault(group_key(r["s"]), []).append(r)

    for g in sorted(groups):
        st.markdown(f"#### 📁 {g}  ·  {len(groups[g])}건")
        for r in groups[g]:
            s = r["s"]
            head = (f"{STATUS_BADGE.get(s['status'], s['status'])} · **{s.get('title')}**  "
                    f"`{s.get('format')}` v{s.get('version') or 1} · {cat_label(s.get('category'))} · "
                    f"검색 단위 {r['chunks']}")
            with st.expander(head):
                info = st.columns(3)
                info[0].caption(f"원본 파일: {s.get('original_path') or s.get('original_name')}")
                info[1].caption(f"등록: {(s.get('uploaded_at') or '')[:16].replace('T', ' ')}")
                info[2].caption(f"보안: {SENS.get(s.get('sensitivity'), '미정')} · 단계: {PHASES.get(s.get('phase'), '미정')}")
                st.caption(f"저장 위치: `{s.get('path')}`")
                for w in s.get("parse_warnings") or []:
                    st.warning(w, icon="⚠️")
                if r["pending_proposal"]:
                    review_link(st, "분류가 아직 확정되지 않았습니다 → 검토함", "🟡")

                new_note = st.text_area("맥락 메모", value=s.get("context_note") or "", key=f"ctx::{s['id']}",
                                        height=70, placeholder="이 자료가 어떤 맥락의 자료인지 적어두면 답변 근거 표시에 함께 쓰입니다.")
                b = st.columns([1, 1, 1, 3])
                if b[0].button("맥락 저장", key=f"save::{s['id']}"):
                    pipeline.set_context_note(s["id"], new_note.strip())
                    flash("맥락 메모를 저장했습니다.")
                    st.rerun()
                if s.get("storage") == "workspace":
                    fpath = storage.abs_path(s["path"])
                    if fpath.exists():
                        b[1].download_button("내려받기", data=lambda p=fpath: p.read_bytes(),
                                             file_name=fpath.name, key=f"dl::{s['id']}")
                    if s["status"] in ("inbox", "approved"):
                        with b[2].popover("보관"):
                            st.write("검색에서 빼고 `99_archive` 폴더로 옮깁니다.")
                            if st.button("보관 처리", key=f"arc::{s['id']}", type="primary"):
                                pipeline.archive_source(s["id"])
                                flash(f"보관 처리했습니다: {s.get('title')}")
                                st.rerun()

    with st.expander("디스크 폴더 구조 보기"):
        lines = [f"workspace/{pid}/"]
        for folder, files in storage.tree(pid).items():
            lines.append(f"├─ {folder}/  ({len(files)})")
            lines += [f"│   └─ {f['name']}" for f in files[:30]]
            if len(files) > 30:
                lines.append(f"│   └─ … 외 {len(files) - 30}개")
        st.code("\n".join(lines), language=None)

# ------------------------------------------------------------
# 4. 점검 · 폴더 스캔
# ------------------------------------------------------------
with tab_scan:
    proj_dir = storage.project_root(pid).resolve()
    st.markdown(
        "탐색기로 프로젝트 폴더에 **직접 넣은 파일**을 찾아 등록하고, 디스크와 DB가 어긋난 곳(옮겨진 파일, 사라진 파일, "
        "내용이 바뀐 파일)을 찾아 맞춥니다."
    )
    st.code(str(proj_dir), language=None)
    st.caption("하위 폴더도 모두 훑습니다. 표준 폴더(예: 02_research)에 넣어 두면 그 폴더를 분류 힌트로 씁니다.")

    rep_key = f"_check_{pid}"
    if st.button("🔍 점검 실행", type="primary"):
        with st.spinner("파일을 확인하는 중…"):
            st.session_state[rep_key] = maintenance.check_project(pid)
        st.session_state.pop("_scan_results", None)
    rep = st.session_state.get(rep_key)

    if rep:
        sm = rep["summary"]
        problems = sm["moved"] + sm["missing"] + sm["modified"]
        k = st.columns(4)
        k[0].metric("등록 안 된 파일", sm["unregistered"])
        k[1].metric("옮겨진 파일", sm["moved"])
        k[2].metric("사라진 파일", sm["missing"])
        k[3].metric("내용이 바뀐 파일", sm["modified"])
        st.caption(f"점검 시각 {rep['checked_at'][:19].replace('T', ' ')} UTC · 등록 자료 {rep['registered']}건")
        if not problems and not sm["unregistered"]:
            st.success("디스크와 DB가 일치합니다.")

        def _done(msg: str) -> None:
            flash(msg)
            st.session_state[rep_key] = maintenance.check_project(pid)
            st.rerun()

        # --- 등록 안 된 파일 (폴더 스캔) ---
        if rep["unregistered"]:
            st.subheader(f"📥 등록 안 된 파일 {sm['unregistered']}개")
            rows = [{"등록": True, "파일": u["rel"].split("/", 1)[1], "폴더 힌트": FOLDER_NAMES.get(u["folder"], "-"),
                     "크기(KB)": round(u["size"] / 1024, 1), "수정 시각": u["modified_at"]} for u in rep["unregistered"]]
            edited = st.data_editor(rows, hide_index=True, width="stretch", key=f"scan_pick_{rep['checked_at']}",
                                    disabled=["파일", "폴더 힌트", "크기(KB)", "수정 시각"])
            scan_note = st.text_input("이 파일들의 맥락 (선택)", key="scan_note")
            picked = [u["rel"] for u, e in zip(rep["unregistered"], edited) if e["등록"]]
            if st.button(f"선택한 {len(picked)}개 등록", disabled=not picked):
                bar = st.progress(0.0, text="등록 중…")
                res = maintenance.register_unregistered(
                    pid, picked, context_note=scan_note.strip(),
                    on_progress=lambda i, n, rel: bar.progress(i / n, text=f"{i}/{n}  {rel.rsplit('/', 1)[-1]}"))
                bar.empty()
                st.session_state["_scan_results"] = res
                ok = sum(r.status in ("created", "new_version") for r in res)
                _done(f"{ok}개 파일을 등록했습니다. 검토함에서 분류를 확정하면 해당 폴더로 정리됩니다.")

        res = st.session_state.get("_scan_results")
        if res:
            st.dataframe([{"파일": r.filename.split("/", 1)[-1], "결과": RESULT_BADGE.get(r.status, r.status),
                           "제안 분류": cat_label((r.suggestion or {}).get("category")) if r.suggestion else "",
                           "신뢰도": (r.suggestion or {}).get("confidence"), "검색 단위": r.chunks,
                           "메모": " · ".join([r.message] + r.warnings)} for r in res],
                         hide_index=True, width="stretch")
            review_link(st, "검토함에서 분류 확정하기", "✅")

        # --- 옮겨진 파일 ---
        if rep["moved"]:
            st.subheader(f"🔀 옮겨진 파일 {sm['moved']}개")
            st.caption("DB에 기록된 위치엔 없지만, 같은 내용의 파일을 다른 위치에서 찾았습니다.")
            st.dataframe([{"자료": m["title"], "기록된 위치": m["old_rel"], "찾은 위치": m["rel"]} for m in rep["moved"]],
                         hide_index=True, width="stretch")
            if st.button("찾은 위치로 연결"):
                for m in rep["moved"]:
                    maintenance.relink(m["source_id"], m["rel"])
                _done(f"{len(rep['moved'])}개 자료의 위치를 갱신했습니다.")

        # --- 사라진 파일 ---
        if rep["missing"]:
            st.subheader(f"❓ 사라진 파일 {sm['missing']}개")
            st.caption("기록된 위치에 파일이 없고 같은 내용의 파일도 찾지 못했습니다. 파일을 되돌려 놓고 다시 점검하거나, "
                       "보관 처리하면 검색에서 빠집니다 (그래프 기록은 남습니다).")
            for m in rep["missing"]:
                c1, c2 = st.columns([5, 1])
                c1.markdown(f"**{m['title']}** · {STATUS_BADGE.get(m['status'], m['status'])}  \n`{m['old_rel']}`")
                if m["status"] != "archived" and c2.button("보관 처리", key=f"retire_{m['source_id']}"):
                    maintenance.retire_missing(m["source_id"])
                    _done(f"'{m['title']}' 을(를) 보관 처리했습니다.")

        # --- 내용이 바뀐 파일 ---
        if rep["modified"]:
            st.subheader(f"✏️ 내용이 바뀐 파일 {sm['modified']}개")
            st.caption("등록 후 파일을 직접 수정했습니다. '내용 갱신'은 분류·맥락 메모를 유지한 채 검색 단위를 다시 만듭니다. "
                       "이전 내용을 보존하려면 수정본을 '파일 올리기'로 새 버전으로 올리세요.")
            for m in rep["modified"]:
                c1, c2 = st.columns([5, 1])
                c1.markdown(f"**{m['title']}** · 수정 {m['modified_at'].replace('T', ' ')}  \n`{m['rel']}`")
                if c2.button("내용 갱신", key=f"refresh_{m['source_id']}"):
                    with st.spinner("다시 읽고 임베딩하는 중…"):
                        n = maintenance.refresh_content(m["source_id"])
                    _done(f"'{m['title']}' 내용을 갱신했습니다 (검색 단위 {n}개).")

        # --- 참고 ---
        extra = [("📎 이미 등록된 자료의 사본", rep["copies"], "같은 내용이 이미 등록되어 있어 따로 등록하지 않습니다."),
                 ("⛔ 지원하지 않는 형식", rep["unsupported"], "등록할 수 없는 형식입니다 (.doc/.xls 는 새 형식으로 저장 후 다시)."),
                 ("🙈 무시한 파일", rep["ignored"], "Office 잠금 파일(~$…), 숨김·임시 파일")]
        for title, items, why in extra:
            if items:
                with st.expander(f"{title} {len(items)}개"):
                    st.caption(why)
                    st.dataframe([{"파일": i["rel"], **({"등록된 자료": i["title"]} if "title" in i else {})} for i in items],
                                 hide_index=True, width="stretch")

# ------------------------------------------------------------
# 5. 프로젝트 설정
# ------------------------------------------------------------
with tab_set:
    with st.form("project_settings"):
        c1, c2 = st.columns([2, 1])
        name = c1.text_input("프로젝트 이름", value=project.get("name") or "")
        phase = c2.selectbox("현재 단계", list(PHASES), format_func=PHASES.get, index=list(PHASES).index(cur_phase),
                             help="회의록·산출물처럼 단계가 정해지지 않은 자료는 이 단계로 제안됩니다.")
        client = st.text_input("고객사 / 부서", value=project.get("client") or "")
        goal = st.text_input("프로젝트 목표", value=project.get("goal") or "")
        desc = st.text_area("설명", value=project.get("description") or "", height=80)
        if st.form_submit_button("저장", type="primary"):
            P.update_project(pid, name=name, current_phase=phase, client=client, goal=goal, description=desc)
            flash("프로젝트 정보를 저장했습니다.")
            st.rerun()
    st.caption(f"프로젝트 코드: `{pid}` (변경 불가)")
