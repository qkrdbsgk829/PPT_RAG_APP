# 01. 업로드 자료 분류 체계

정의 파일: [config/source_taxonomy.yaml](../../config/source_taxonomy.yaml). YAML을 고치면 분류 체계가 바뀐다.

## 분류 4축

업로드 파일 하나는 서로 독립인 4개 축으로 분류된다.

| 축 | 결정 방식 | 용도 |
|---|---|---|
| **format** (형식) | 확장자로 자동 판별 | 파서·청킹 방식 |
| **category** (자료 종류) | LLM 제안 → HITL 확정 | 저장 폴더, 그래프 연결 |
| **phase** (단계) | LLM 제안 → HITL 확정 | 정보의 시점, 진척 추적 |
| **sensitivity** (보안등급) | 기본값 INTERNAL → HITL 확정 | 다른 프로젝트로 승격할 수 있는지 |

### format — 처리 우선순위와 청킹

| 순위 | 형식 | 파서 | 청크 단위 | 위치 표기(locator) | Vision |
|---|---|---|---|---|---|
| 1 | PPTX | python-pptx | 슬라이드 (+노트) | `slide:12` | 도식 슬라이드는 렌더링 이미지 설명을 추가 |
| 2 | XLSX/CSV | openpyxl·pandas | 헤더 + N행 블록, 시트 요약 1개 | `sheet:WBS!A1:H40` | – |
| 3 | DOCX | python-docx | Heading 계층 섹션 | `heading:2. 현황>2.1 조직` | – |
| 4 | PDF | 텍스트 추출 / Claude PDF 입력 | 페이지 | `page:7` | 텍스트가 거의 없는 페이지는 자동 |
| 5 | IMAGE | Claude Vision | 이미지 1장 | `image` | 필수 (OCR + 도식 설명) |

XLSX는 RAG 청크 외에, **표 구조 자체를 엔티티로 추출**하는 것도 검토한다.
예를 들어 WBS 시트는 행이 Task가 되고, 이슈 관리대장은 행이 Issue가 된다.
이 매핑은 시트 단위 SCHEMA_TYPE 제안으로 HITL 검토를 거친다.

### category — 자료 종류

| 코드 | 이름 | 예시 | 기본 폴더 | 기본 단계 |
|---|---|---|---|---|
| REQ | 요구사항·RFP | RFP, 과업지시서, 요구사항 정의서 | 01_brief | 착수 전 |
| REF | 배경·참고자료 | 고객 현황자료, 기존 보고서 | 01_brief | 착수 전 |
| RSH | 시장·경쟁 조사 | 산업 리포트, 벤치마킹, 기사 | 02_research | 현황 분석 |
| TEC | 기술 자료 | 백서, 솔루션 소개서, 아키텍처 | 02_research | 현황 분석 |
| DAT | 데이터·수치 | 원천 데이터, KPI, 설문 결과 | 02_research | 현황 분석 |
| PLN | 계획·일정 | WBS, 일정표, 이슈/리스크 대장 | 03_working | 착수 전 |
| WIP | 작업 초안 | 분석·설계 산출물 초안 | 03_working | 설계·전략 |
| MTG | 회의록·인터뷰 | 회의록, 인터뷰, 화이트보드 사진 | 04_meetings | 현재 단계 |
| DLV | 최종 산출물 | 최종/중간 보고서, 제안서 | 05_deliverables | 현재 단계 |
| ETC | 기타 | – | 00_inbox | – |

### phase — 단계

`PRE 착수 전 → ANALYSIS 현황 분석 → DESIGN 설계·전략 → EXECUTE 실행·구축 → CLOSE 종료·회고`

### sensitivity — 보안등급

| 코드 | Global 승격 |
|---|---|
| PUBLIC | 가능 |
| INTERNAL | 가능 (고객명·수치 일반화를 검토한 뒤) |
| CONFIDENTIAL | 불가 |

## 폴더 구조

```
workspace/
├── _global/reusable_insights/        승격된 인사이트 export
└── projects/{project_id}/
    ├── 00_inbox/                     분류 대기 (업로드 직후)
    ├── 01_brief/  02_research/  03_working/  04_meetings/  05_deliverables/
    ├── 99_archive/                   새 버전으로 대체된 파일
    └── .derived/{source_id}/         파싱 결과·청크·슬라이드 이미지 (재생성 가능)
```

- 파일명 규칙: `{YYYYMMDD}_{category}_{title}_v{N}.{ext}` (예: `20261221_RSH_AgenticAI시장동향_v1.pptx`)
- 원래 파일명은 `Source.original_name`에 보존한다.
- **진짜 분류는 Neo4j `Source` 노드가 갖고, 폴더는 그 분류를 보기 좋게 반영한 것이다.**
  재분류하면 파일이 이동하고 `AuditEvent`가 남는다.
- 같은 `content_hash`를 가진 파일이 다시 올라오면 중복으로 경고한다.
  제목이 비슷하면 "새 버전인가요?"를 제안하고, 승인하면 `SUPERSEDES` 관계를 만들고 이전 버전은 `99_archive`로 옮긴다.

## Context Note — "이 파일의 맥락"

모든 Source에는 사람이 읽을 수 있는 `context_note`가 있다. LLM이 초안을 쓰고 사용자가 확정한다.

> 예시: "고객사 A의 AI 서비스 추진 방안 1차 보고(2026-11) 자료. 경쟁사 비교(슬라이드 8~14)는
> 외부 리포트 인용이므로 수치 재검증이 필요함. 최종안은 DLV v2로 대체됨."

이 메모는 검색할 때 청크와 함께 Claude에게 전달되어 답변의 맥락 판단에 쓰인다.
