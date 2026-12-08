# Handoff: MigratoExportTest

> E2E verification artifact. The synthesis step used a local test double; no live OpenRouter request was made.

## Task

Build a customer-run Migrato CLI with semantic field transformation and validation

## Project goal

Build a reliable schema-aware migration CLI that routes deterministic fields to code and semantic fields to the specialized model, then validates and records changes for recovery.

## Current decisions (conversation evidence)

- The user wants Migrato to be a customer-run CLI that reads source data, creates target fields, validates the mapping, and retains old/new values for recovery.
  - Evidence: [Build Migrato Backend, user bbb214c8-9dc2-45b4-8e0f-10ddc0ed75e3](chatgpt-export://conversation/6b067689-a294-83ee-940a-e7403c831819) (source time `2026-11-25T06:03:59Z`; Relay import `2026-12-08T18:37:15Z`; time quality: provider_timestamp); exact quote: ‘I want thinking that make it like a cli tool customer can run it in terminal and we can do like when read a column from database give it to llm and generate the output column with ’

## Prior failures

- A prior conversation reported a held-out accuracy regression tied to amount formats; treat it as historical reported evidence and reproduce it before relying on it.
  - Evidence: [Build Migrato Backend, assistant eb0266b3-6b5c-4a14-88cf-941e7ae619d3](chatgpt-export://conversation/6b067689-a294-83ee-940a-e7403c831819) (source time `2026-11-25T05:48:01Z`; Relay import `2026-12-08T18:37:15Z`; time quality: provider_timestamp); exact quote: ‘hybrid validation score (89.75%) fell to 79.88% on the held-out test because the amount parser missed unseen formats. So the product should be bu’

## Observed code

- The current transformer handles claim_amount deterministically; other fields return a null value and are labeled for the SLM route. This excerpt does not show a model invocation or output validation.
  - Evidence: repository excerpt `0a197c80-d3a3-466c-85f4-4c95362db617`; exact quote: ‘"value": None,
        "route": "slm"’

## Validation evidence

No verified evidence supplied.

## Next steps

- Define a migration plan contract: source field, target field, target type, allowed values, and route.
- Implement one semantic field end to end: call the fine-tuned model, validate type and allowed values, and fail closed on invalid output.
- Add preview and a small fixture-backed migration run before adding checkpointed writes and encrypted before/after recovery records.

## Unknowns

- No live model inference was run in this test.
- The repository has no test suite in its checked-out tree; only Python syntax compilation and the saved-prediction hybrid evaluator were run.
- The evaluator consumes precomputed SLM predictions; it does not exercise a fresh Qwen inference call.
## Test run performed for this artifact

- Relay end-to-end CLI path: repository inspection, local search, selected code excerpts, ranked conversation retrieval, citation validation, and Markdown file writing passed.
- Synthesis provider: local test double. No OpenRouter request was sent.
- Migrato source syntax check: `compileall` passed.
- Existing hybrid evaluator: `718/800 (89.75%)`; it read saved LoRA predictions, not a fresh model inference. Field accuracy included `condition 66/100` and `claim_amount 100/100`.

---
Estimated size: 953 tokens (approximate character-based estimate, not a model tokenizer); requested budget: 4000.
