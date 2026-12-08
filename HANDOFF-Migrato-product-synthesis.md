# Migrato — product goal and completion path

## Product goal

Build a developer-run, schema-aware data migration engine. A user describes a source schema, target schema, and mapping; Migrato reads records in bounded batches, routes each field to deterministic code or a specialized small language model, validates every transformed value, and writes only valid canonical records to the target. It must checkpoint progress, retry safely, and preserve a reviewable audit trail.

The core research question is whether a fine-tuned Qwen3-0.6B can handle semantic field mappings accurately and cheaply enough to be useful inside that runtime. Fine-tuning is one experiment in the product, not the product by itself.

## What the repo establishes today

The public README describes the hybrid architecture, synthetic three-domain dataset, separated template families, and reported model experiments. It lists the end-to-end runtime pieces as incomplete: schema-driven routing, dynamic validation, batched inference, fallback, checkpoint workers, target writes, and performance benchmarking. [Migrato README](https://github.com/mohitrai810/Migrato/blob/main/README.md) · [Engine README](https://github.com/mohitrai810/Migrato/blob/main/slm-migration-engine/README.md)

Source inspection supports that gap. `src/transformer.py` routes `claim_amount` to `normalize_amount`, but returns `None` with route `slm` for every other field. There is no semantic model invocation in that function yet. `src/amount_normalizer.py` parses a numeric substring and recognizes lakh/thousand suffixes; the README describes a prior `INR 2.5L → 2` failure and a later challenge-set fix, so the parser needs adversarial regression coverage around currency prefixes, decimals, signs, and ambiguous strings. [transformer.py](https://github.com/mohitrai810/Migrato/blob/main/slm-migration-engine/src/transformer.py) · [amount_normalizer.py](https://github.com/mohitrai810/Migrato/blob/main/slm-migration-engine/src/amount_normalizer.py)

The repo reports experimental results (including a validation/test gap for Hybrid V1). Treat those as existing project claims to reproduce from committed evaluation artifacts before using them as product performance promises.

## The end product workflow

1. User supplies a mapping spec: source/target schema, field rules, enum values, required fields, and null policy.
2. A dry run fingerprints inputs, estimates counts, validates the spec, and shows route decisions and sample transformations without writing target data.
3. A resumable reader streams records by stable key and checkpoints batches.
4. A router sends explicitly deterministic fields to tested normalizers and semantic fields to the selected SLM.
5. A validator checks type, allowed values, requiredness, business rules, and source provenance. Invalid/uncertain results go to a review/dead-letter queue; fallback is opt-in and budget-limited.
6. A writer uses idempotency keys and transactions, records per-record status, and can resume after interruption without duplicate writes.
7. A report shows read/transformed/written/rejected counts, route/model, errors, checkpoints, and audit evidence. Secrets and raw sensitive values are excluded from routine logs.

## Build order to finish the MVP

### P0 — define the runtime contract

Create a typed `MigrationSpec`, `TransformResult`, and `RecordResult`. Each field result carries value, route, confidence/uncertainty, validation errors, and evidence. Define behavior for missing fields, nulls, invalid enum values, and model timeouts before connecting a database.

### P1 — finish field transformation

Implement a real SLM adapter with local model loading, batched structured inference, bounded retries, timeout/error states, and model/version recorded in output. Replace the placeholder SLM route. Keep deterministic transforms separate and build frozen tests for the amount representation families that previously failed.

### P2 — validate and review

Validate transformed outputs against the target schema and allowed-value contracts. Invalid or uncertain results must not silently become canonical values. Add a JSONL dead-letter report with source record ID, field, route, error, and retry status; avoid logging full source records by default.

### P3 — run a safe local migration

Add CSV/JSONL source and JSONL target first, then checkpointed batches with stable record IDs, idempotent output, restart/resume tests, and failure injection. This proves the product loop without prematurely adding multiple databases.

### P4 — prove quality and performance

Reproduce the existing metrics, then evaluate deterministic-only, base SLM, fine-tuned SLM, and hybrid on the same frozen holdout. Report per-field accuracy, invalid-output rate, fallback/review rate, p50/p95 latency, throughput, and peak memory. Check leakage and challenge-set separation before claims.

### P5 — database adapters and release

After the file-based runtime is reliable, add one source/target database adapter, credentials from environment/secret storage, transactions, dry-run/rollback semantics, and a small end-to-end demo with a documented migration spec.

## First concrete implementation slice

Make one migration run end to end from `data/generated/test.jsonl` into a new JSONL target using an explicit spec for all seven fields. Initially route amount deterministically and semantic fields through the existing fine-tuned model artifact if it is present; otherwise return an explicit `model_unavailable` result. Validate enums/types, checkpoint every small batch, resume after injected failure, and emit a run report plus dead-letter file. Do not claim success when the SLM path is still a placeholder.

Acceptance: clean test run; one command runs dry-run and migration; interrupted run resumes without duplicate target rows; invalid outputs are quarantined; per-route counts reconcile to source count; the report records model/version and testable evidence; the frozen holdout score is reproducible.

## Conversation context used

The export contains a `Build Migrato Backend` thread (10 messages), `Review Migrato Project` (2 messages), and other ML/migration discussions. The project direction reflected in those records is a practical migration runtime around the hybrid transformation experiment. This handoff deliberately gives the current repository implementation precedence when describing what is actually built; discussion and README plans are not proof of implementation.

## Evidence and limitations

- Repository structure and README were inspected from the public `main` branch on 2026-12-09; no local checkout of Migrato was available in this workspace.
- Source inspection covered `transformer.py` and `amount_normalizer.py` only; the next coding session should inspect tests, training artifacts, dataset integrity scripts, and evaluation outputs before implementing P1.
- The 329-conversation export was imported into Relay's separate `MigratoExportTest` project (2,747 messages). Rule extraction proposed 532 items, which demonstrates why raw heuristic proposals must not be treated as project truth.
- No OpenRouter synthesis was run for this export in this environment. This is a repo-and-conversation synthesis with direct repository citations, not a claim that Relay's live LLM handoff produced it.
