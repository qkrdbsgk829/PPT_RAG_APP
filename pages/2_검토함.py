"""HITL 검토함 — LLM/시스템이 만든 제안(Proposal)을 승인·수정·거절·병합한다."""

import streamlit as st

import core.hitl.review as R
from core.config import source_taxonomy

st.set_page_config(page_title="검토함", page_icon="✅", layout="wide")

TAX = source_taxonomy()
CATEGORY = {c["code"]: c["name"] for c in TAX["categories"]}
PHASE = {p["code"]: p["name"] for p in TAX["phases"]}
SENSITIVITY = {s["code"]: s["name"] for s in TAX["sensitivities"]}
STATUS_BADGE = {
    "pending": ":orange[대기]", "approved": ":green[승인]", "edited": ":green[수정 승인]",
    "auto_approved": ":green[자동 승인]", "rejected": ":red[거절]",
}
NO_MERGE = "— 병합 안 함 —"


# ------------------------------------------------------------
# 공통
# ------------------------------------------------------------

def flash(kind: str, msg: str) -> None:
    st.session_state.setdefault("_flash", []).append((kind, msg))


def show_flash() -> None:
    for kind, msg in st.session_state.pop("_flash", []):
        getattr(st, kind)(msg)


def run_action(fn, *args, success: str, **kwargs) -> None:
    try:
        fn(*args, **kwargs)
        flash("success", success)
    except R.ReviewError as e:
        flash("error", str(e))
    except Exception as e:  # 예상 못 한 오류도 화면에 표시
        flash("error", f"{type(e).__name__}: {e}")
    st.rerun()


def diff(payload: dict, values: dict) -> dict:
    return {k: v for k, v in values.items() if payload.get(k) != v}


# ------------------------------------------------------------
# 사이드바: 필터
# ------------------------------------------------------------

try:
    projects = R.list_projects()
except Exception as e:
    st.error(f"Neo4j에 연결할 수 없습니다: {type(e).__name__}: {e}")
    st.stop()

if not projects:
    st.info("프로젝트가 없습니다. **자료관리** 메뉴에서 프로젝트를 만들고 자료를 올리세요.")
    st.stop()

with st.sidebar:
    st.header("검토함 필터")
    ids = [p["id"] for p in projects]
    current = st.session_state.get("current_project_id")
    project = st.selectbox(
        "프로젝트", projects, index=ids.index(current) if current in ids else 0,
        format_func=lambda p: f"{p['name']} (대기 {p['pending']})"
    )
    pid = project["id"]
    st.session_state["current_project_id"] = pid
    kind = st.selectbox("종류", [None] + R.KIND_ORDER[:5],
                        format_func=lambda k: "전체" if k is None else R.KIND_LABELS[k])
    status_label = st.radio("상태", list(R.STATUS_FILTERS), horizontal=True)
    statuses = R.STATUS_FILTERS[status_label]
    conf = st.slider("신뢰도(confidence)", 0.0, 1.0, (0.0, 1.0), 0.05)
    q = st.text_input("검색 (이름·내용)", placeholder="예: ROP, 재고")
    page_size = st.select_slider("페이지당", [10, 20, 50], value=20)

filters = dict(kind=kind, statuses=statuses, min_conf=conf[0], max_conf=conf[1], q=q.strip() or None)

# ------------------------------------------------------------
# 헤더: 현황
# ------------------------------------------------------------

st.title("검토함")
show_flash()

count_rows = R.counts(pid)
pending_by_kind = {k: 0 for k in R.KIND_ORDER[:5]}
for r in count_rows:
    if r["status"] == "pending" and r["kind"] in pending_by_kind:
        pending_by_kind[r["kind"]] += r["c"]
stats = R.graph_stats(pid)

cols = st.columns(len(pending_by_kind) + 3)
for col, (k, c) in zip(cols, pending_by_kind.items()):
    col.metric(f"대기 · {R.KIND_LABELS[k]}", c)
cols[-3].metric("승인된 타입", stats["types"])
cols[-2].metric("승인된 엔티티", stats["entities"])
cols[-1].metric("승인된 관계", stats["relations"])

if pending_by_kind["SCHEMA_TYPE"] and kind not in (None, "SCHEMA_TYPE"):
    st.info(f"스키마 타입 {pending_by_kind['SCHEMA_TYPE']}건이 대기 중입니다. "
            "타입이 승인되어야 그 타입의 엔티티·관계를 승인할 수 있습니다.")

# ------------------------------------------------------------
# 목록 + 페이지
# ------------------------------------------------------------

total = R.count_proposals(pid, **filters)
pages = max(1, -(-total // page_size))
top = st.columns([3, 1])
top[0].caption(f"조건에 맞는 항목 {total}건 · 정렬: 스키마 → 파일 → 엔티티 → 관계, 신뢰도 높은 순")
page = top[1].number_input("페이지", 1, pages, 1, label_visibility="collapsed") if pages > 1 else 1

items = R.list_proposals(pid, skip=(page - 1) * page_size, limit=page_size, **filters)

entity_ids = [x for p in items if p["kind"] == "RELATION" for x in (p["payload"]["from"], p["payload"]["to"])]
entity_info = R.entities_by_id(entity_ids) if entity_ids else {}
edge_types = [t["name"] for t in R.schema_types(pid, "EDGE")]


def entity_label(eid: str) -> str:
    e = entity_info.get(eid)
    if not e:
        return eid
    label = f"{e['name']} [{e['type']}] {STATUS_BADGE.get(e['status'], e['status'])}"
    if e.get("merged_into"):
        label += f" → 병합됨: {e['merged_name']}"
    return label


def summary(p: dict) -> str:
    pl, t = p["payload"], (p["targets"][0] if p["targets"] else {})
    if p["kind"] == "SCHEMA_TYPE":
        return f"{pl['kind']} **{pl['name']}** — {pl.get('description', '')}"
    if p["kind"] == "ENTITY":
        return f"[{pl['type']}] **{pl['name']}** · {', '.join(pl.get('documents', []))}"
    if p["kind"] == "RELATION":
        return f"{entity_label(pl['from'])} ─ **{pl['type']}** → {entity_label(pl['to'])}"
    if p["kind"] == "FILE_CLASSIFICATION":
        return f"**{t.get('title', '')}** → {CATEGORY.get(pl.get('category'), pl.get('category'))} / {PHASE.get(pl.get('phase'), '-')}"
    if p["kind"] == "CONTEXT_NOTE":
        return f"**{t.get('title', '')}** 맥락 설명"
    return p["id"]


# ------------------------------------------------------------
# 일괄 처리
# ------------------------------------------------------------

selected = [p["id"] for p in items if st.session_state.get(f"sel::{p['id']}")]
pending_items = [p for p in items if p["status"] == "pending"]

with st.container(border=True):
    b = st.columns([2, 1, 1, 1, 3])
    if b[0].checkbox("이 페이지 대기 항목 전체 선택", key=f"selall::{page}::{status_label}::{kind}"):
        for p in pending_items:
            st.session_state[f"sel::{p['id']}"] = True
        selected = [p["id"] for p in pending_items]
    b[1].write(f"선택 {len(selected)}건")
    if b[2].button("선택 승인", type="primary", disabled=not selected):
        ok, errors = R.bulk(selected, "approve")
        flash("success", f"{ok}건 승인")
        for _, msg in errors[:10]:
            flash("warning", msg)
        if len(errors) > 10:
            flash("warning", f"그 외 {len(errors) - 10}건 실패")
        for i in selected:
            st.session_state.pop(f"sel::{i}", None)
        st.rerun()
    if b[3].button("선택 거절", disabled=not selected):
        ok, _ = R.bulk(selected, "reject")
        flash("success", f"{ok}건 거절")
        for i in selected:
            st.session_state.pop(f"sel::{i}", None)
        st.rerun()

    if statuses == ["pending"] and total:
        with b[4].popover(f"필터 결과 {total}건 전체 처리"):
            st.write("현재 필터(종류·신뢰도·검색어)에 맞는 **모든 대기 항목**을 처리합니다. "
                     "승인은 스키마 → 엔티티 → 관계 순으로 진행되며, 규칙에 어긋나는 항목은 건너뜁니다.")
            confirm = st.checkbox("확인했습니다")
            c1, c2 = st.columns(2)
            if c1.button("전체 승인", type="primary", disabled=not confirm):
                ok, errors = R.bulk(R.ids_matching(pid, **filters), "approve")
                flash("success", f"{ok}건 승인, {len(errors)}건 건너뜀")
                for _, msg in errors[:5]:
                    flash("warning", msg)
                st.rerun()
            if c2.button("전체 거절", disabled=not confirm):
                ok, _ = R.bulk(R.ids_matching(pid, **filters), "reject")
                flash("success", f"{ok}건 거절")
                st.rerun()


# ------------------------------------------------------------
# 카드: 종류별 편집 폼
# ------------------------------------------------------------

def form_fields(p: dict) -> dict:
    """종류별 입력 위젯을 그리고, 입력값 dict 를 반환한다."""
    pl, key = p["payload"], p["id"]
    k = p["kind"]
    if k == "SCHEMA_TYPE":
        st.caption(f"{pl['kind']} 타입" + (f" · {pl.get('from_types')} → {pl.get('to_types')}" if pl["kind"] == "EDGE" else ""))
        return {
            "name": st.text_input("이름", pl["name"], key=f"name::{key}",
                                  help="NODE는 PascalCase(예: Technology), EDGE는 UPPER_SNAKE(예: HAS_CONCEPT)"),
            "description": st.text_area("설명", pl.get("description", ""), key=f"desc::{key}", height=70),
        }
    if k == "ENTITY":
        c = st.columns(2)
        values = {
            "name": c[0].text_input("이름", pl["name"], key=f"name::{key}"),
            "aliases": [a.strip() for a in c[1].text_input(
                "별칭 (쉼표 구분)", ", ".join(pl.get("aliases", [])), key=f"alias::{key}").split(",") if a.strip()],
            "description": st.text_area("설명", pl.get("description", ""), key=f"desc::{key}", height=70),
        }
        cands = R.merge_candidates(p["targets"][0]["id"]) if p["targets"] else []
        options = [None] + [c["id"] for c in cands]
        names = {c["id"]: f"{c['name']} [{c['type']}] {STATUS_BADGE.get(c['status'], '')} · 유사도 {c['score']:.1f}" for c in cands}
        merge = st.selectbox("기존 엔티티와 병합", options, format_func=lambda i: NO_MERGE if i is None else names[i],
                             key=f"merge::{key}", help="병합하면 근거 청크와 별칭이 선택한 엔티티로 옮겨집니다.")
        if merge:
            values = {"merge_into": merge}
        return values
    if k == "RELATION":
        st.markdown(f"**시작** {entity_label(pl['from'])}")
        opts = edge_types if pl["type"] in edge_types else [pl["type"], *edge_types]
        rtype = st.selectbox("관계 타입", opts, index=opts.index(pl["type"]), key=f"rtype::{key}")
        st.markdown(f"**끝** {entity_label(pl['to'])}")
        if pl.get("evidence_text"):
            st.caption("원본 근거: " + " / ".join(pl["evidence_text"]))
        return {"type": rtype}
    if k == "FILE_CLASSIFICATION":
        c = st.columns(3)
        cat_codes, ph_codes, se_codes = list(CATEGORY), list(PHASE), list(SENSITIVITY)
        return {
            "title": st.text_input("제목", pl.get("title", ""), key=f"title::{key}"),
            "category": c[0].selectbox("자료 종류", cat_codes, index=cat_codes.index(pl.get("category", "ETC")),
                                       format_func=lambda x: f"{x} · {CATEGORY[x]}", key=f"cat::{key}"),
            "phase": c[1].selectbox("단계", ph_codes, index=ph_codes.index(pl.get("phase") or "PRE"),
                                    format_func=lambda x: PHASE[x], key=f"ph::{key}"),
            "sensitivity": c[2].selectbox("보안등급", se_codes, index=se_codes.index(pl.get("sensitivity", "INTERNAL")),
                                          format_func=lambda x: SENSITIVITY[x], key=f"se::{key}"),
        }
    if k == "CONTEXT_NOTE":
        return {"context_note": st.text_area("맥락 설명", pl.get("context_note", ""), key=f"note::{key}", height=100)}
    st.json(pl)
    return {}


def render_evidence(p: dict) -> None:
    chunks = p.get("evidence_chunks") or []
    if not chunks:
        st.caption("근거 청크 없음")
        return
    for e in R.evidence(chunks, limit=3):
        st.markdown(f"**{e['document']}** · `{e['locator']}`" + (f" · {e['section']}" if e.get("section") else ""))
        st.text(e["text"][:500] + ("…" if len(e["text"]) > 500 else ""))
    if len(chunks) > 3:
        st.caption(f"외 {len(chunks) - 3}개 청크")


def render_card(p: dict) -> None:
    with st.container(border=True):
        head = st.columns([0.4, 8, 1.6])
        if p["status"] == "pending":
            head[0].checkbox("선택", key=f"sel::{p['id']}", label_visibility="collapsed")
        head[1].markdown(f"`{R.KIND_LABELS[p['kind']]}` {summary(p)}")
        head[2].markdown(f"{STATUS_BADGE.get(p['status'], p['status'])} · {p.get('confidence', 0):.2f}")

        with st.expander("상세 · 결정", expanded=False):
            st.caption(p.get("rationale", ""))
            tab_decide, tab_evidence = st.tabs(["결정", f"근거 ({len(p.get('evidence_chunks') or [])})"])
            with tab_evidence:
                render_evidence(p)
            with tab_decide:
                if p["status"] != "pending":
                    st.write(f"{p.get('decided_by') or ''} · {(p.get('decided_at') or '')[:19]}")
                    if p.get("decision_note"):
                        st.write(f"메모: {p['decision_note']}")
                    if p.get("final_payload") and p["final_payload"] != p["payload"]:
                        st.json(decision_diff(p["payload"], p["final_payload"]))
                    return
                with st.form(f"form::{p['id']}", border=False):
                    values = form_fields(p)
                    note = st.text_input("메모 (선택)", key=f"memo::{p['id']}")
                    c = st.columns([1, 1, 4])
                    approve = c[0].form_submit_button("승인", type="primary")
                    reject = c[1].form_submit_button("거절")
                if approve:
                    edits = diff(p["payload"], values)
                    run_action(R.approve, p["id"], edits=edits or None, note=note,
                               success=("수정 후 승인" if edits else "승인") + f": {summary(p)}")
                if reject:
                    run_action(R.reject, p["id"], note=note, success=f"거절: {summary(p)}")


def decision_diff(before: dict, after: dict) -> dict:
    return {k: {"제안": before.get(k), "확정": v} for k, v in after.items() if before.get(k) != v}


if not items:
    st.success("조건에 맞는 항목이 없습니다.")
for p in items:
    render_card(p)
