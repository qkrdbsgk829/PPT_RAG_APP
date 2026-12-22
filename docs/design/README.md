# Project Knowledge Graph RAG — 설계 문서

프로젝트 단위로 자료를 모으고, HITL(사람 검토)로 확정한 지식만 Neo4j 그래프에 쌓아서
검색·인사이트·프로젝트 간 재사용에 활용하는 시스템이다.

| 문서 | 내용 |
|---|---|
| [01_source_taxonomy.md](01_source_taxonomy.md) | 업로드 자료 분류 체계 (형식·종류·단계·보안등급), 폴더 구조 |
| [02_graph_schema.md](02_graph_schema.md) | Neo4j Core 스키마 + 도메인 스키마(HITL로 확장) |
| [03_hitl_workflow.md](03_hitl_workflow.md) | 업로드 → 제안 → 검토 → 반영 흐름, Proposal 상태 머신 |
| [04_llm.md](04_llm.md) | Claude 모델 구성, 역할별 effort, 임베딩 |

## 확정된 결정 (2026-12-21)

| 항목 | 결정 |
|---|---|
| 저장소 | **Neo4j 단일 저장소.** 그래프뿐 아니라 메타데이터·검토함(Proposal)·스키마 레지스트리·감사 로그도 노드로 저장한다. 원본 파일만 파일시스템(`workspace/`)에 둔다. 운영은 Aura, 로컬 개발은 `docker-compose.yml` |
| 벡터 검색 | JSON 임베딩 파일 → Neo4j Vector Index (`chunk_embedding`)로 이전 |
| UI | Streamlit 유지 (멀티페이지로 확장) |
| LLM | Claude Opus 5.5 (`claude-opus-5-5`), 역할별 effort 분리 |
| 임베딩 | 로컬 모델(fastembed) 기본 — API 키 불필요, 문서가 PC 밖으로 나가지 않음 (2026-12-22 변경). OpenAI는 설정으로 선택 가능 (Claude는 임베딩 API가 없음) |
| 파일 형식 우선순위 | PPTX → XLSX → DOCX → PDF → IMAGE |

## 전체 구조

```
┌──────────────────── Streamlit (app/) ───────────────────────────────┐
│ 프로젝트 │ 업로드·Inbox │ 검토함 │ 스키마 │ 그래프 │ 채팅 │ 인사이트 │
└────┬──────────┬────────────┬────────┬────────┬───────┬──────────┘
┌────▼──────────▼────────────▼────────▼────────▼───────▼──────────┐
│ core/                                                           │
│  ingestion/  파서(pptx·xlsx·docx·pdf·image) + 청킹               │
│  organize/   프로젝트·카테고리·단계 분류 제안, 폴더 정리            │
│  extraction/ 스키마 제안, 엔티티·관계 추출, 엔티티 병합 후보        │
│  hitl/       Proposal 생성·승인·거절·병합, ReviewRule 자동승인     │
│  graph/      Neo4j 접근, 스키마 레지스트리                         │
│  retrieval/  벡터 + 풀텍스트 + 그래프 탐색 하이브리드               │
│  agents/     LangGraph RAG (현 rag_core.py 이전)                  │
│  insights/   브리프 갱신, 인사이트, Global 승격                    │
│  llm.py      Claude 호출 (모든 LLM 호출의 단일 진입점)              │
└────┬─────────────────────────────┬──────────────────────────────┘
┌────▼──────────────┐     ┌────────▼───────────────────────────────┐
│ workspace/        │     │ Neo4j                                  │
│  원본 파일         │     │  Project·Source·Chunk·Entity·Insight…  │
│  (프로젝트별 폴더)  │     │  Proposal·SchemaType·AuditEvent         │
└───────────────────┘     │  Vector / Fulltext Index               │
                          └────────────────────────────────────────┘
```

**핵심 원칙: 제안은 `Proposal`로, 확정만 지식 그래프로.**
LLM이 만든 모든 결과(분류, 컨텍스트 설명, 스키마, 엔티티, 인사이트)는 `status: proposed`로
시작하고, 사람이 승인하면 `approved`가 된다. 검색과 답변 생성은 기본적으로 `approved`만 사용한다.

## 코드 구조 (목표)

```
app.py               Streamlit 메인 (채팅)
pages/1_자료관리.py   ✅ 프로젝트 생성, 파일·폴더 업로드, 진행 메모, 폴더별 자료 정리·보관
pages/2_검토함.py     ✅ HITL 검토함 (승인·수정·거절·병합·일괄 처리)
core/
  config.py          ✅ 설정 (모델·Neo4j·경로)
  llm.py             ✅ Claude 래퍼
  embedding.py       ✅ 임베딩 (기본 로컬 fastembed, 선택 OpenAI)
  projects.py        ✅ 프로젝트 생성·단계 관리
  ingest/
    storage.py       ✅ workspace/{프로젝트}/{폴더} 저장·이동·파일명 정규화
    parsers.py       ✅ PPTX·XLSX/CSV·DOCX·PDF·MD 텍스트 추출 (이미지·스캔 PDF는 Vision 대기)
    classify.py      ✅ 분류 제안 (규칙 기반 → Claude 연결 후 보강)
    pipeline.py      ✅ 등록 → 중복·버전 확인 → 파싱·임베딩 → 분류 제안 → 승인 시 폴더 이동
  graph/
    schema.cypher    ✅ Core 제약조건·인덱스
    neo4j_client.py  ✅ 접속·라벨 검증
  hitl/review.py     ✅ Proposal 조회·승인·거절·병합 (순서 규칙: 스키마→엔티티→관계)
  retrieval/vector.py ✅ Neo4j 벡터 검색
  extraction/ agents/ insights/   (예정)
config/
  source_taxonomy.yaml ✅ 자료 분류 체계
  core_schema.yaml     ✅ Core 노드·관계 정의
scripts/
  init_neo4j_schema.py ✅ 스키마 생성
  migrate_legacy_ppt.py ✅ 기존 PPT1~3 데이터 → 새 스키마 (P0)
  reembed_chunks.py    ✅ 임베딩 모델 변경 시 전체 청크 재임베딩 + 벡터 인덱스 재생성
workspace/           업로드 원본 (git 제외)
```

## 로드맵

| 단계 | 범위 | 완료 기준 |
|---|---|---|
| **P0 기반** | ✅ config·Claude 전환·Core 스키마 / ✅ 기존 PPT 데이터 마이그레이션 (`scripts/migrate_legacy_ppt.py`) / ✅ 검색을 Neo4j 벡터 인덱스로 이전 (`core/retrieval/vector.py`, 실패 시 JSON으로 대체) | 기존 채팅 기능이 Neo4j 기반으로 동일하게 동작 — 실제 질문으로는 미검증 (Claude·OpenAI 키 필요) |
| **P1 업로드·정리** | ✅ 프로젝트 생성·폴더 구조 / ✅ 파일·폴더 업로드, 진행 메모 / ✅ PPTX·XLSX·DOCX·PDF·MD 파서 / ✅ Inbox·분류 제안(HITL #1, 규칙 기반) / ✅ 승인 시 폴더 이동·파일명 정규화 / ✅ 중복 차단·버전(SUPERSEDES)·보관 / Claude 분류 보강, 이미지·스캔 PDF Vision (키 연결 후) | 파일을 올리면 승인 후 올바른 폴더와 Source 노드가 생성 |
| **P2 HITL 그래프** | ✅ 검토함 UI·병합 후보 / 스키마 제안(HITL #2), 엔티티·관계 추출(HITL #3), ReviewRule | 사용자가 승인한 스키마로 그래프가 구축됨 |
| **P3 검색 고도화** | 하이브리드 검색, 프로젝트 범위 필터, DOCX·PDF·IMAGE 파서 | 프로젝트 범위 질의응답 |
| **P4 지식 재사용** | 브리프·인사이트·의사결정 관리, Global 승격, 유사 프로젝트 추천 | 새 프로젝트에서 과거 인사이트 추천 |
