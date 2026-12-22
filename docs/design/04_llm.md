# 04. LLM 구성 (Claude)

모든 LLM 호출은 [core/llm.py](../../core/llm.py)를 거친다. 설정은 [core/config.py](../../core/config.py)에 있다.

## 모델과 역할

기본 모델은 **Claude Opus 5.5 (`claude-opus-5-5`)**이다. 역할마다 모델을 바꾸지 않고 **effort**(추론 깊이)로 비용과 속도를 조절한다.

| task | 용도 | effort | max_tokens |
|---|---|---|---|
| `route` | 질문 오케스트레이션, 검색 판정, 질문 재작성, 웹검색 계획 | low | 16k |
| `extract` | 파일 분류, 스키마 제안, 엔티티·관계 추출 | medium | 32k |
| `answer` | RAG 답변, 웹 결과 분석 | medium | 32k |
| `consult` | 컨설턴트 분석, 인사이트, 브리프 갱신 | high | 64k |

환경변수로 역할별로 바꿀 수 있다.

```
LLM_MODEL=claude-opus-5-5             # 전체 기본값
LLM_MODEL_EXTRACT=claude-haiku-5-5    # 예: 대량 추출 비용이 부담될 때
LLM_EFFORT_CONSULT=xhigh              # 예: 분석 깊이를 더 높일 때
```

## 적용된 Claude API 설정

- **Thinking:** Opus 5.5는 항상 adaptive thinking을 쓴다. `thinking` 파라미터를 보내지 않고 `output_config.effort`로만 깊이를 조절한다.
- **스트리밍:** 모든 호출을 `messages.stream(...).get_final_message()`로 처리해서, 출력이 길어도 타임아웃이 나지 않게 했다.
- **거절 처리(fallback):** `server-side-fallback-2026-07-01` beta와 `fallbacks="default"`를 켰다.
  모델이 정책상 거절하면 서버가 대체 모델로 자동 재시도한다. 끄려면 `LLM_FALLBACKS=off`.
  체인 전체가 거절하면 `chat()`은 안내 문구를, `chat_json()`은 fallback 값을 반환한다.
- **JSON:** `chat_json()`이 "JSON만 출력" 지시를 덧붙이고, 코드블록이나 앞뒤 설명문이 섞여 있어도 JSON 부분만 뽑아낸다.
  P2의 엔티티 추출부터는 Structured Outputs(`output_config.format`)로 스키마를 강제할 예정이다.
- 사용하지 않는 기능: `temperature`(Opus 5.5에서 400 오류), 강제 `tool_choice`(400 오류), assistant prefill(400 오류).

## 이미지·PDF 입력 (P1~P3)

`chat(system, user=[content blocks])` 형태로 Claude Vision과 PDF 입력을 그대로 쓴다.

```python
chat(SYSTEM, [
    {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": b64}},
    {"type": "text", "text": "이 슬라이드의 도식을 구조적으로 설명하라"},
], task="extract")
```

## 임베딩

Claude에는 임베딩 API가 없어서 OpenAI `text-embedding-3-small`(1536차원)을 계속 쓴다.
다른 모델로 바꾸면 `EMBEDDING_DIM`을 맞추고, 벡터 인덱스를 다시 만든 뒤 재임베딩해야 한다.

## 인증

- 로컬: `ant auth login` (Claude Console 브라우저 로그인, 키 불필요). 또는 `.env`에 `ANTHROPIC_API_KEY`
- 배포: 배포 환경의 secrets에 `ANTHROPIC_API_KEY`
