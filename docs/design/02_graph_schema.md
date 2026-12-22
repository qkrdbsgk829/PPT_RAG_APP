# 02. 그래프 스키마 (Neo4j)

- 정의: [config/core_schema.yaml](../../config/core_schema.yaml)
- 제약조건·인덱스: [core/graph/schema.cypher](../../core/graph/schema.cypher)
- 생성 명령: `python -m scripts.init_neo4j_schema`

## 두 계층

| 계층 | 누가 정하나 | 예 |
|---|---|---|
| **Core 스키마** | 시스템이 고정 | Project, Source, Chunk, Entity, Insight, Proposal … |
| **Domain 스키마** | 프로젝트마다 LLM이 제안하고 HITL로 확정 (`SchemaType` 노드) | Technology, UseCase, Vendor, KPI / ENABLES, COMPETES_WITH |

기존 PPT1~3에서 문서마다 `Keyword`/`Detail`/`SubTopic`이 제각각 생긴 문제는,
Domain 스키마를 승인된 SchemaType으로만 만들게 해서 해결한다.

## Core 그래프

```
(Project)─HAS_PHASE─▶(Phase)
    │                    ▲
 HAS_SOURCE           IN_PHASE
    ▼                    │
(Source)─────────────────┘──HAS_CHUNK─▶(Chunk)─NEXT─▶(Chunk)
    │  ▲                                  │
SUPERSEDES                             MENTIONS
    ▼  │                                  ▼
(Source v1)                          (Entity:Technology)─[도메인 관계]─▶(Entity:Vendor)
                                          │
                                     INSTANCE_OF
                                          ▼
(Insight)─DERIVED_FROM─▶(Chunk|Entity)  (GlobalConcept)  ◀─REUSES─(다른 Project)
(Decision)─ABOUT─▶(Entity)

(Project)─DEFINES_TYPE─▶(SchemaType)
(Proposal)─TARGETS─▶(대상)   (Proposal)─RESULTED_IN─▶(생성된 노드)
```

## 모델링 규칙

1. **모든 노드에 `project_id`**를 둔다. 프로젝트 공통 계층은 `_global`.
   검색은 `project_id IN [$pid, '_global']` 같은 범위 필터로 한다.
2. **도메인 엔티티는 `:Entity` 라벨 + `type` 속성이 기본이다.** 승인된 SchemaType 이름은 보조 라벨로도 붙인다
   (`:Entity:Technology`). 그래서 라벨이 늘어나도 Entity 공통 인덱스 하나로 조회할 수 있다.
3. **도메인 관계 타입은 승인된 SchemaType(kind=EDGE)에 있는 이름만 쓴다.**
   Cypher는 라벨·관계 타입을 파라미터로 받지 못하므로, `neo4j_client.safe_label / safe_rel_type`으로
   형식을 검증한 다음 쿼리에 넣는다.
4. **근거(provenance)는 필수다.** 엔티티는 `MENTIONS`로, 인사이트는 `DERIVED_FROM`으로 반드시 Chunk와 연결한다.
   근거 없는 지식은 승인할 수 없다.
5. **이력을 남긴다.** 정보가 바뀌면 덮어쓰지 않는다. 새 노드나 버전을 만들고(`SUPERSEDES`, `status: superseded`),
   변경 내용은 `AuditEvent`에 기록한다.
6. **검색은 `status = 'approved'`만** 기본으로 쓴다. proposed 상태를 포함할지는 UI에서 선택한다.

## SchemaType (스키마 레지스트리)

```
(:SchemaType {
  id: "proj-a:NODE:Technology:v1",
  project_id: "proj-a",            // 또는 "_global" (여러 프로젝트가 공유)
  kind: "NODE" | "EDGE",
  name: "Technology",              // EDGE는 "ENABLES" 형식
  description: "AI/IT 기술 또는 기술 요소",
  properties: '["maturity","vendor"]',
  from_types / to_types: [...],    // EDGE 전용: 허용되는 양 끝 노드 타입
  examples: '["LLM","RAG"]',
  version: 1, status: "approved"
})
```

- 새 프로젝트를 만들면 `_global` SchemaType과 유사 프로젝트의 SchemaType을 **시작 스키마로 추천**한다.
- 프로젝트에서 검증된 타입은 `PROMOTION` 제안을 거쳐 `_global`로 올릴 수 있다.

## 기존 데이터 마이그레이션 (P0)

| 기존 | 신규 |
|---|---|
| `:GraphNode {type:"Document"}` | `:Source` (project = `legacy-ppt`) |
| `Page` / `Section` | Chunk 메타데이터(locator)로 흡수 |
| `Topic` / `SubTopic` | `:Entity:Topic` (SchemaType 승인 필요) |
| `Keyword` / `Detail` | `:Entity:Concept` 후보 → 병합 검토 |
| `RELATED_TO {relation}` | `MENTIONS` 또는 도메인 관계 |
| `chunks.json` + 임베딩 JSON | `:Chunk {embedding}` + 벡터 인덱스 |

마이그레이션 결과도 `Proposal`로 생성해서, 처음 HITL을 시험해보는 데이터셋으로 쓴다.
