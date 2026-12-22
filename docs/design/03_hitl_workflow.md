# 03. HITL 워크플로우

## 전체 흐름

```
업로드 ──▶ 00_inbox 저장, Source(status=inbox) 생성, content_hash 중복 검사
   │
   ├─(1) 분류 제안 [Claude: extract]
   │     FILE_CLASSIFICATION: 프로젝트 / category / phase / sensitivity / 정규화 파일명
   │     CONTEXT_NOTE: 맥락 설명 초안
   ▼
✋ HITL #1  분류·맥락 확인  ──승인──▶ 폴더 이동, Source(status=approved), Phase 연결
   │
   ├─(2) 파싱·청킹 → Chunk 생성 + 임베딩 (자동)
   │
   ├─(3) 스키마 제안 [Claude: extract]   ※ 기존 스키마로 표현할 수 없는 개념이 있을 때만
   ▼
✋ HITL #2  SCHEMA_TYPE: 승인 / 이름 변경 / 기존 타입과 병합 / 거절
   │
   ├─(4) 엔티티·관계 추출 [Claude: extract] — 승인된 스키마만 사용
   │     엔티티 병합 후보: fulltext + 임베딩 유사도로 기존 Entity 검색
   ▼
✋ HITL #3  ENTITY / RELATION / GLOBAL_LINK
   │        confidence ≥ 임계값이면서 ReviewRule에 해당하면 자동 승인
   ▼
그래프 반영 + AuditEvent
   │
   ├─(5) 브리프 갱신·인사이트 제안 [Claude: consult]
   ▼
✋ HITL #4  BRIEF_UPDATE / INSIGHT / PROMOTION
```

## Proposal 노드

```
(:Proposal {
  id, project_id,
  kind: "FILE_CLASSIFICATION" | "CONTEXT_NOTE" | "SCHEMA_TYPE" | "ENTITY" | "RELATION"
        | "GLOBAL_LINK" | "INSIGHT" | "BRIEF_UPDATE" | "PROMOTION",
  status: "pending" | "approved" | "edited" | "rejected" | "auto_approved",
  payload: "<JSON: LLM 제안 원본>",
  final_payload: "<JSON: 사용자가 수정해 확정한 값>",
  confidence, rationale,             // LLM이 제시한 근거
  evidence_chunks: [...],
  created_at, decided_at, decided_by, decision_note
})-[:TARGETS]->(Source | Entity | Project ...)
```

상태 전이:

```
pending ──승인──▶ approved ──▶ RESULTED_IN 노드 생성/갱신
   │ ──수정후승인─▶ edited    ──▶ (final_payload 기준으로 반영)
   │ ──거절──────▶ rejected  ──▶ 같은 제안이 다시 나오지 않도록 기록
   └ ─규칙일치───▶ auto_approved
```

- `payload`와 `final_payload`의 차이는 **나중에 프롬프트를 개선하는 데이터**가 된다.
  사용자가 자주 고치는 패턴을 few-shot 예시로 쓴다.

## 검토 피로를 줄이는 장치

| 장치 | 동작 |
|---|---|
| 신뢰도 임계값 | `confidence ≥ 0.85`인 ENTITY는 기본으로 체크된 상태로 묶어서 표시하고, 한 번에 승인 |
| 일괄 승인 | Source 단위, kind 단위로 전체 승인·전체 거절 |
| ReviewRule | 사용자가 "이 규칙 기억하기"를 누르면 생성. 예: `파일명에 '회의록' 포함 → category=MTG` |
| 우선순위 정렬 | SCHEMA_TYPE > FILE_CLASSIFICATION > 낮은 confidence 순서로 먼저 표시 |
| 변경 없을 때 생략 | 기존 스키마로 충분하면 HITL #2는 건너뜀 |

## 검토함 UI (Streamlit `3_Review.py`)

```
┌ 검토함 ─ 프로젝트: [Agentic AI 전략 ▼]  종류: [전체 ▼]  대기 23건 ─────────┐
│ ▸ 📁 FILE_CLASSIFICATION  20261221_RSH_AgenticAI시장동향_v1.pptx           │
│     category: RSH (0.92)  phase: ANALYSIS  sensitivity: INTERNAL             │
│     context: "외부 리서치 기관의 2026 Agentic AI 시장 전망 요약…"   [수정]   │
│     [✓ 승인] [✎ 수정 후 승인] [✗ 거절] [☐ 이 규칙 기억하기]                    │
│ ▸ 🧩 SCHEMA_TYPE  NODE "Vendor" — 근거 청크 7개 [보기]                        │
│     유사 타입: Company(_global) → [병합] [새 타입으로 승인]                     │
│ ▸ 🔗 ENTITY ×14  (confidence ≥ 0.85 12건 일괄 선택됨)        [선택 승인]      │
└──────────────────────────────────────────────────────────────────────────────┘
```
