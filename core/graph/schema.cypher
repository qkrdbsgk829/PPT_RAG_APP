// ============================================================
// Core Graph Schema (v1)  —  scripts/init_neo4j_schema.py 가 실행
// 모든 문장은 IF NOT EXISTS 이므로 여러 번 실행해도 안전하다.
// {{EMBEDDING_DIM}} 은 실행 시 config 값으로 치환된다.
// ------------------------------------------------------------
// 공통 속성 규칙 (모든 노드/관계)
//   id            : 문자열 고유키
//   project_id    : 소속 프로젝트 ("_global" = 프로젝트 공통 계층)
//   status        : proposed | approved | rejected | superseded
//   created_by    : llm | human | system
//   confidence    : 0.0 ~ 1.0 (LLM 생성 시)
//   created_at / updated_at : datetime
//   schema_version: 생성 당시 스키마 버전
// ============================================================

// ---------- 1. 프로젝트 골격 ----------
CREATE CONSTRAINT project_id IF NOT EXISTS FOR (n:Project) REQUIRE n.id IS UNIQUE;
CREATE CONSTRAINT phase_id   IF NOT EXISTS FOR (n:Phase)   REQUIRE n.id IS UNIQUE;

// ---------- 2. 원천 자료 ----------
CREATE CONSTRAINT source_id  IF NOT EXISTS FOR (n:Source) REQUIRE n.id IS UNIQUE;
CREATE CONSTRAINT chunk_id   IF NOT EXISTS FOR (n:Chunk)  REQUIRE n.id IS UNIQUE;
CREATE INDEX source_project  IF NOT EXISTS FOR (n:Source) ON (n.project_id, n.category);
CREATE INDEX source_hash     IF NOT EXISTS FOR (n:Source) ON (n.content_hash);   // 중복 업로드 탐지
CREATE INDEX chunk_project   IF NOT EXISTS FOR (n:Chunk)  ON (n.project_id);

// ---------- 3. 지식 ----------
CREATE CONSTRAINT entity_id   IF NOT EXISTS FOR (n:Entity)        REQUIRE n.id IS UNIQUE;
CREATE CONSTRAINT concept_id  IF NOT EXISTS FOR (n:GlobalConcept) REQUIRE n.id IS UNIQUE;
CREATE CONSTRAINT insight_id  IF NOT EXISTS FOR (n:Insight)       REQUIRE n.id IS UNIQUE;
CREATE CONSTRAINT decision_id IF NOT EXISTS FOR (n:Decision)      REQUIRE n.id IS UNIQUE;
CREATE INDEX entity_project   IF NOT EXISTS FOR (n:Entity)  ON (n.project_id, n.type, n.status);
CREATE INDEX insight_project  IF NOT EXISTS FOR (n:Insight) ON (n.project_id, n.status);

// ---------- 4. HITL / 메타 관리 ----------
CREATE CONSTRAINT schematype_id IF NOT EXISTS FOR (n:SchemaType) REQUIRE n.id IS UNIQUE;
CREATE CONSTRAINT proposal_id   IF NOT EXISTS FOR (n:Proposal)   REQUIRE n.id IS UNIQUE;
CREATE CONSTRAINT rule_id       IF NOT EXISTS FOR (n:ReviewRule) REQUIRE n.id IS UNIQUE;
CREATE CONSTRAINT audit_id      IF NOT EXISTS FOR (n:AuditEvent) REQUIRE n.id IS UNIQUE;
CREATE INDEX schematype_scope   IF NOT EXISTS FOR (n:SchemaType) ON (n.project_id, n.kind, n.status);
CREATE INDEX proposal_queue     IF NOT EXISTS FOR (n:Proposal)   ON (n.project_id, n.status, n.kind);

// ---------- 5. 검색 인덱스 ----------
CREATE FULLTEXT INDEX entity_name_ft IF NOT EXISTS
  FOR (n:Entity|GlobalConcept) ON EACH [n.name, n.aliases_text, n.description];

CREATE FULLTEXT INDEX chunk_text_ft IF NOT EXISTS
  FOR (n:Chunk) ON EACH [n.text];

CREATE VECTOR INDEX chunk_embedding IF NOT EXISTS
  FOR (n:Chunk) ON (n.embedding)
  OPTIONS {indexConfig: {
    `vector.dimensions`: {{EMBEDDING_DIM}},
    `vector.similarity_function`: 'cosine'
  }};
