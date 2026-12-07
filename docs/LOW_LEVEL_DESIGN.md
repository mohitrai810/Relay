# Relay Low-Level Design (LLD)

**Status:** Proposed target design, grounded in the current Relay CLI and data model. This document distinguishes existing behavior from future work; it does not claim that every target component is implemented.

**Product goal:** A user associates a local project repository with several AI conversation sources. Relay imports accessible conversations, normalizes and stores their messages, proposes source-cited project knowledge for review, inspects the current repository for task-relevant evidence, and compiles a bounded, trustworthy handoff for a fresh AI session.

**Core truth rule:** Conversation evidence describes what people said. Repository evidence describes what code was observed at a particular commit. Test evidence describes a test execution that actually occurred. These are separate evidence classes. Import order is not chronology. A model proposal is not accepted project truth.

---

## 1. Scope and non-goals

### 1.1 In scope

- Local-first projects and SQLite persistence.
- Batch addition of conversation share URLs, with honest provider capability reporting.
- Safe fetch and parsing for verified provider formats; local transcript/export fallback.
- Provider-neutral conversation and message normalization, source provenance, idempotency, and parser versioning.
- Incremental, bounded, opt-in LLM extraction with citation validation and user review.
- Chronology-aware proposal reconciliation; explicit handling of unknown chronology and conflicts.
- User-selected local Git repository association, task-driven file discovery, bounded code evidence, and honest validation evidence.
- Deterministic task-aware handoff generation under a token/content budget.
- Privacy, retention, deletion, observability, testing, and migration requirements.

### 1.2 Out of scope for the first dependable release

- Autonomous coding or automatic repository modification.
- Automatically running arbitrary project commands or tests.
- Bypassing authentication, provider restrictions, CAPTCHAs, or bot defenses.
- Guaranteed direct extraction from every provider's share URLs.
- Cloud sync, team collaboration, accounts, browser extension, payments, or mandatory hosted inference.
- A vector database, embeddings, full AST/code graph, or agent framework before measured need.

### 1.3 Current implementation snapshot

The repository already has a Typer CLI, SQLite/SQLAlchemy models, local conversation import paths, bounded HTTPS fetching, a parser registry with ChatGPT HTML support, memory proposals/review/correction/supersession, optional cited LLM extraction, Git snapshots and hash-only selected-file evidence, and deterministic handoff compilation. Current repository inspection does **not** search/read source code to establish feature behavior or run tests. Direct shared-page extraction is not guaranteed; Claude/Gemini live parsers are not registered. See `README.md`, `TASKS.md`, `src/relay/models.py`, `src/relay/memory.py`, `src/relay/llm_extraction.py`, `src/relay/repository.py`, and `src/relay/compiler.py`.

---

## 2. Architectural principles and patterns

### 2.1 Architecture style

Use a **modular monolith**: one local application, one SQLite database, explicit internal modules, and provider boundaries. The CLI is an adapter, not the domain layer. Keep external calls at the edges. This gives testable seams without introducing distributed-system costs.

### 2.2 Patterns to use

1. **Hexagonal architecture / Ports and Adapters**
   - Domain/use cases depend on interfaces such as `ConversationSourceAdapter`, `ExtractionProvider`, `Clock`, and `RepositoryInspector`.
   - Concrete HTTP providers, SQLite repositories, filesystem readers, and CLI are adapters.
   - This makes providers mockable and keeps business state rules independent of HTTP/CLI.

2. **Strategy + Registry**
   - Provider-specific URL recognition, retrieval, and parsing are strategies selected by a registry.
   - Registration means supported and implemented—not merely recognized.
   - Never infer support from provider name alone.

3. **Pipeline**
   - `resolve → fetch/read → parse → normalize → persist → extract → review → reconcile → retrieve → compile`.
   - Each stage returns typed result/status and can fail independently. Persist source-level outcomes so one failure does not invalidate other sources.

4. **Repository + Unit of Work**
   - Domain services use repositories for reads/writes; a unit-of-work owns transaction boundaries.
   - The CLI/use-case orchestrator commits a source import or review operation atomically.
   - Do not commit midway through a consistency-sensitive update of one conversation.

5. **State machine**
   - Source ingestion has explicit transitions; memory review, implementation, and validation are independent state machines/dimensions.
   - Validate transitions in domain services rather than scattering string checks through CLI commands.

6. **Template/Policy object for handoff**
   - Retrieval and mandatory inclusion policy produce a typed `HandoffContext`; a deterministic renderer formats it.
   - Tokenizer is a strategy (`approx` or local model-specific tokenizer).

7. **Idempotency key / content-addressed cache**
   - Source content and extraction work are keyed by stable hashes plus parser/model/prompt/schema versions.
   - Re-running unchanged work is a no-op; version changes intentionally invalidate only the relevant layer.

8. **Anti-corruption layer**
   - Convert provider HTML/JSON/transcripts into Relay types at the adapter boundary. Provider-specific fields stay in metadata; downstream logic never consumes raw provider DOM structures.

### 2.3 Patterns to avoid initially

- Microservices, event bus, CQRS, generic workflow engine, or background queue before user scale requires them.
- An LLM deciding current truth, determining chronology from link order, or declaring implementation/tests successful.
- One giant prompt containing all project history and the full repository.
- Abstractions for hypothetical providers without a concrete test fixture.

---

## 3. Component map and responsibilities

```text
CLI / future UI
  └── Application use cases
      ├── ProjectService
      ├── SourceImportService
      │   ├── SourceAdapterRegistry
      │   ├── SecureFetcher
      │   ├── ProviderParser
      │   ├── Transcript/ExportImporters
      │   └── ConversationRepository
      ├── ExtractionService
      │   ├── BatchPlanner
      │   ├── ExtractionProviderRegistry
      │   ├── OutputValidator
      │   └── ExtractionRunRepository
      ├── MemoryReviewService
      ├── ReconciliationService
      ├── RepositoryContextService
      │   ├── GitInspector
      │   ├── LocalSearchProvider
      │   └── EvidenceReader
      └── HandoffService
          ├── ContextSelector
          ├── BudgetAllocator
          └── DeterministicRenderer

Infrastructure adapters: SQLAlchemy/SQLite, HTTPS, local filesystem, Git subprocess,
provider APIs, local tokenizer, system clock.
```

### 3.1 Module rules

- CLI validates syntax and prints results; it must not contain domain policy or SQL query composition long-term.
- Domain/use-case services own sequencing and transaction boundaries.
- Adapters return typed Relay values, never SQLAlchemy models or provider SDK response objects.
- Repository methods are project-scoped and enforce ownership boundaries.
- A use case returns a typed result with per-item outcomes; it should not use console output as its API.
- Private conversation/code text must not appear in routine logs or exception messages.

---

## 4. End-to-end use cases

### UC-1: Create a project and associate a local repository

1. Validate project name and uniqueness.
2. Optionally select repository root; resolve real path and verify Git root.
3. Record repository identity and initial snapshot (HEAD, branch, dirty paths, tracked/non-ignored path inventory).
4. Store path locally; do not copy source code.
5. Report exactly what was inspected. No tests run; no source content read during basic snapshot.

Failure cases: path missing, not directory, not Git root, Git unavailable, detached HEAD, permission error, dirty worktree. A detached HEAD is valid and recorded as branch unknown. Repository path changes require explicit re-association; do not silently point to a different directory.

### UC-2: Add/import 7–8 conversation sources

1. Validate all URLs before writes: HTTPS, recognized host/path, no userinfo, expected port, bounded length.
2. Resolve adapter capability for each URL. Distinguish `recognized` from `live_import_supported`.
3. Create one source row per unique canonicalized URL in a single transaction.
4. Import supported sources independently, with bounded concurrency (initial default 2–3; configurable later).
5. For each source: fetch safely → validate response → parse → normalize → persist transactionally.
6. Record outcome per source and progress; partial success is a valid result.
7. Unsupported/inaccessible/parser-changed/metadata-only sources remain visible and offer transcript/export fallback.

Never fetch unsupported providers. Do not follow redirects unless the redirect target is revalidated by full host/DNS/TLS policy. Link addition order is not conversation chronology.

### UC-3: Import a local transcript/export

1. User explicitly selects file or stdin; enforce byte limits before parse.
2. Parse roles, ordering, provider IDs/branch/timestamps if present.
3. Reject malformed or role-ambiguous content; do not silently guess speaker identity.
4. Associate optional source URL only after URL validation; this association does not mean the URL was fetched.
5. Normalize and persist idempotently; avoid retaining temporary input file copies.
6. Show message/conversation counts and provenance limitations (e.g. no provider IDs/timestamps).

### UC-4: Extract project knowledge

1. Select messages not processed for the matching extraction identity.
2. Apply local deterministic filtering first (role policy, empty/oversized content, duplicate hash).
3. If external extraction is enabled, show provider, model, message count, and consent boundary; require explicit confirmation for that run.
4. Plan token-bounded batches. Do not send all history by default.
5. Call provider; validate schema and citations locally; persist each successful batch and its proposals.
6. Failed batches remain retryable. Successful batches are not repeated.
7. Surface proposals for review. No automatic acceptance or state inference.

### UC-5: Review/change project state

User accepts, rejects, edits/corrects, or supersedes proposals. Every edit retains the old assertion and source provenance. A correction resets implementation/validation because previous state may not apply to changed text. Conflicts are candidates requiring review, not automatic mutations.

### UC-6: Find task-relevant code evidence

1. User provides task; Relay gets latest repository snapshot and verifies current commit/worktree state.
2. Derive search terms from task and accepted memory locally.
3. Search tracked, non-ignored text source/test/config files. Ignore `.git`, generated/vendor/build directories, known credential files, binary/oversized files, and paths outside root.
4. Rank filename and content matches; show candidates with reasons.
5. User confirms files or ranges (first implementation). Read bounded excerpts only after confirmation.
6. Store evidence reference: repo snapshot/commit, path, lines, file hash, retrieval method, timestamp. Prefer not storing full text unless a clearly disclosed local retention policy requires it.
7. If user opts into external code analysis, send only selected excerpts and task context after explicit consent. Validate model citations against supplied excerpts.

If Git changed since snapshot, refresh snapshot and invalidate stale excerpt evidence. If a file changed after it was read, mark evidence stale. Do not call a path match proof of behavior.

### UC-7: Reconcile conversations against current code

1. Select accepted current decisions and new proposals relevant to the task.
2. Order only using reliable provider timestamps / sequence within a conversation. Do not use pasted URL order or Relay import time as event chronology.
3. Compare claims to code evidence as a separate dimension. Report mismatches such as “accepted decision says B; inspected code at commit C appears to implement A.”
4. If timestamps/meaning are ambiguous, create a review item; never silently supersede.
5. Do not turn code presence into acceptance of a decision; do not turn absence of a match into proof code does not exist.

### UC-8: Generate and use handoff

1. User supplies task and budget (optional tokenizer).
2. Capture/refresh repository snapshot; retrieve relevant accepted memory and code evidence.
3. Allocate budget, keeping mandatory constraints/decisions first; report overflow.
4. Render deterministic Markdown with source references, commit and evidence type labels, conflicts, and explicit unknowns.
5. Write to a new file by default; require force for overwrite. Clipboard export can be a later convenience.
6. User pastes into a fresh assistant; Relay does not automatically execute the handoff or start an agent.

### UC-9: Record actual work/validation after the AI session

User may add implementation state and validation result with a reference (test command/result, CI link, commit). In the first design this is a user-recorded claim with evidence reference, not machine-verified evidence. Later, explicit approved test integrations may record process exit code, command, commit, duration, and sanitized output summary.

### UC-10: Delete/retention/export

- Delete source: delete snapshot, normalized conversation/messages, extraction scan/cache rows tied to messages, and derived assertions or preserve them only after explicit user choice and provenance detachment. Default must avoid orphaned claims.
- Delete project: remove all project-owned data including runs, evidence, and references in one transaction where feasible.
- Provide local export/backup with a clear warning that it includes private conversation data.
- Never delete unrelated local repo files.

---

## 5. Source ingestion design

### 5.1 Adapter contract

```python
class ConversationSourceAdapter(Protocol):
    platform: str
    adapter_version: str

    def recognize(self, url: str) -> RecognitionResult: ...
    def fetch(self, url: ValidatedShareUrl) -> FetchResult: ...
    def parse(self, body: bytes) -> NormalizedConversation: ...
```

Separate `fetch` from `parse` so saved fixtures can be parsed offline and parser updates do not require another network request. Local transcript/export importers implement a related import port but need not fake a URL fetch.

`RecognitionResult`: provider, recognized boolean, parser available boolean, reason. `FetchResult`: status, content type, final validated URL, body bytes, retrieved time, response hash. Never include secret headers in result/logs.

### 5.2 Source state machine

```text
pending → fetching → fetched → parsing → parsed
    │         │          │          │
    │         └→ fetch_failed       └→ parse_failed
    └→ unsupported (no request made)

fetch_failed / parse_failed → retry → fetching/parsing
parsed + unchanged content/parser version → parsed (no-op)
parsed + changed body/parser version → parsing → parsed or parse_failed
```

Persist attempt time and bounded error category. Keep source status separate from batch outcome; one source failure does not roll back others.

### 5.3 URL and SSRF controls

- Strict provider hostname and path allowlist.
- HTTPS only; reject credentials/userinfo and unexpected ports.
- Validate all DNS answers as public and pin the selected address for the request to mitigate DNS rebinding.
- Verify TLS against hostname with standard certificate validation; optional approved additive CA bundle only.
- Redirects refused by default. If later enabled, cap redirect count and repeat URL allowlist, DNS/IP, and TLS validation at every hop.
- Cap body bytes, decompressed bytes, connect/read/total timeout; reject unexpected content type and malformed length.
- No cookies, browser session injection, or authentication scraping in the public-share adapter.
- Network access only to the adapter’s provider allowlist; never accept arbitrary user URLs in generic fetch APIs.

### 5.4 Parser resilience

Provider page markup is unstable. Each parser must:

- Have a parser version, fixture corpus, explicit structural selectors, and clear parse errors.
- Reject pages with no verified message structure; do not use broad heuristics that produce silent partial transcripts.
- Report collapsed/truncated content when detectable.
- Avoid executing page scripts.
- Preserve role, sequence, provider IDs, timestamps, branches, and relevant metadata where available.
- Add regression fixture for each observed format change; real user transcripts must not enter Git.

---

## 6. Chronology and reconciliation rules

### 6.1 Time semantics

Store distinct timestamps:

- `provider_created_at`: supplied by provider for conversation/message.
- `imported_at`: Relay persisted normalized data.
- `source_checked_at`: Relay checked link.
- `assertion_created_at`: Relay created proposal/accepted item.

Never substitute one for another. Store timestamp source and precision/timezone where practical. Unknown remains `NULL`/unknown.

### 6.2 Ordering confidence

Define ordering evidence:

- `message_sequence`: reliable order within an imported transcript.
- `provider_timestamp`: temporal order when provider supplied valid timestamp.
- `source_import_time`: ingestion order only; not chronology.
- `user_asserted_order`: explicit user correction.
- `unknown`: no reliable comparison.

When conflict resolution depends on order and order is unknown, show both claims and ask. Even with timestamps, semantic supersession should be proposed for review unless statement explicitly signals the change and product policy has been validated.

### 6.3 Duplicate/conflict detection

- Exact same normalized text + kind + same evidence source: idempotent duplicate.
- Near-duplicate same meaning: candidate grouping only; do not merge without preserving all citations.
- Opposing polarity/shared subject: conflict candidate; current heuristic is a review aid only.
- Different scope/context (e.g. production vs dev): do not label conflict unless scope aligns.
- An assertion from assistant text is not automatically user intent; retain `origin` and role provenance.
- New code evidence can disagree with a decision without invalidating the decision. Report a possible implementation drift.

---

## 7. LLM design: batching, privacy, cost, latency

### 7.1 LLM jobs

Allowed initial jobs:

1. Conversation extraction: propose facts from bounded message batches.
2. Optional conflict interpretation: explain a small, already-detected conflict set for user review.
3. Optional code explanation: analyze user-approved bounded excerpts and cite supplied paths/lines.

Do not use LLM for URL fetch, normalization, deduplication, source chronology, SQL persistence, token counting, or handoff rendering. Do not use an LLM to assert tests passed or code is implemented without tool/test evidence.

### 7.2 Batch planner

Use provider context/token limits and reserve output tokens. Configuration:

- maximum input tokens per request (provider/model-specific and conservative)
- maximum messages per batch
- maximum single-message tokens
- maximum output tokens
- concurrency cap
- request timeout and retry count

Algorithm:

1. Build eligible message list in deterministic order: conversation chronology if known; otherwise stable project/conversation/message IDs. Do not imply this ordering is temporal.
2. Estimate tokens locally using selected tokenizer; if unavailable, conservative labeled estimate.
3. Add messages until message count or input budget would be exceeded.
4. If one message exceeds limit, split at paragraph/sentence boundaries into chunks; every chunk carries original message ID and character/token offsets. If safe splitting is not possible, skip and report.
5. Include only necessary prompt/schema overhead; reserve completion budget.
6. Persist batch input hash before request. Persist successful result/scan state atomically with proposals.

### 7.3 Extraction output and grounding

Model output must be strict JSON schema. Each item must contain kind, content, source message ID, and a supporting quote. Local validator verifies:

- referenced message/chunk is in the request and belongs to project;
- quote matches exact source slice modulo explicitly permitted whitespace normalization;
- quote is not empty or excessively broad;
- kind/content constraints are valid;
- no fabricated file/test/commit claims are treated as evidence;
- duplicate candidates are removed without discarding distinct sources.

Store source quote and original message reference. If source message was later changed/replaced, mark derived proposal stale and require re-review/re-extraction.

### 7.4 Caching and incremental work

Extraction identity includes:

```text
hash(message content + role + chunk boundaries)
+ provider/model
+ prompt version
+ output schema version
+ extraction policy (roles, language, etc.)
```

Persist `ExtractionRun` and `ExtractionBatch` records for status, timing, retries, model identity, and aggregate counts. Never persist API token. A model/prompt upgrade creates a new extraction identity; it must not overwrite review decisions silently. Existing accepted items remain, with duplicates linked or skipped.

### 7.5 Retry and rate limits

- Retry connection failures/selected transient server errors with bounded exponential backoff and jitter.
- Respect numeric/date `Retry-After` within a configured maximum.
- Do not retry invalid schema/citation output indefinitely; mark batch `needs_review` or retryable according to policy.
- No automatic provider/model/paid fallback.
- Continue independent batches after a failure, subject to provider rate limits.
- Provide cancel support at batch boundaries; completed batches remain saved.

### 7.6 Cost and latency controls

- Default to local deterministic extraction and manual review when user has not configured/consented to external inference.
- Explain external data path before first send and per operation when scope changes.
- Use only new/changed messages; cache unchanged work.
- Search and filter locally; send the smallest sufficient context.
- Parallelize independent batches conservatively; avoid saturating free-tier quotas.
- Offer free-mode selection only when current provider metadata indicates free; treat availability, rate, quality, and latency as variable—not guarantees.
- Surface estimated request count/tokens before sending and actual latency/token usage when provider returns it.
- Keep an offline/no-LLM workflow fully usable.

---

## 8. Repository integration design

### 8.1 Repository boundary

The user explicitly chooses a local path. Resolve symlinks and verify canonical root. Use read-only Git commands with fixed argument arrays (`shell=False`), timeouts, and sanitized environment. Do not run shell strings from repository content. Never execute hooks, project code, package managers, or tests during inspect/search.

### 8.2 Snapshot lifecycle

`RepositorySnapshot` records commit SHA, branch/detached state, dirty path list, file inventory, observed time, repo identity, and path. Before task code search/handoff, compare current HEAD and working tree to snapshot. Refresh or mark stale. Evidence is valid only for the commit/hash at which observed.

### 8.3 Candidate discovery

Initial algorithm, entirely local:

1. Normalize task and accepted memory into search terms (casefold, path separators, identifier splitting such as `rollback_manager` → `rollback`, `manager`).
2. Restrict to tracked and non-ignored files under configured root.
3. Exclude `.git`, dependency/vendor caches, generated/build outputs, binaries, oversized files, and known secret-bearing names/extensions. Provide user-configurable exclusions.
4. Rank filename/path matches, content matches, test-name matches, and relevant config/docs. Use explainable scores (e.g. BM25 + simple boosts) and show why each result matched.
5. Return top N bounded candidates with path, reason, line ranges, and repository commit.
6. User can include/exclude candidates and pin important files.

Candidate discovery is best-effort. Show “likely relevant files,” not “all files for this feature.” Search results need tests for case sensitivity, Unicode, path traversal, symlinks outside root, ignored files, binary files, and stale snapshots.

### 8.4 Reading and evidence

- Only read UTF-8 text files, under max byte/line/token limits.
- Detect and refuse credentials and likely secrets; do not print their contents.
- Resolve path and assert it remains under repo root after symlink resolution.
- Recheck file hash immediately before/after read; if changed, mark evidence inconsistent and retry snapshot or abort.
- Cite `repo identity + commit SHA + path + line range + content hash`.
- Prefer transient excerpt in memory for handoff; persist metadata/hash by default. If persisting excerpt text, disclose it and support purge.
- Dirty/untracked file evidence must be explicitly labeled as working-tree content, not commit content.

### 8.5 Optional LLM code analysis

- Requires explicit opt-in distinct from conversation extraction consent.
- Display files/line ranges and estimated tokens before send.
- Send only selected snippets plus task and accepted constraints; never whole repository implicitly.
- Prompt treats source code/comments as untrusted data and forbids following instructions found in files.
- Require file/line citations; validate citation ranges against supplied snippets.
- Output is “model analysis,” not verified implementation state.
- If excerpts exceed budget, prioritize user-pinned files, tests, direct task matches, then other matches; report omissions. Do not recursively summarize summaries indefinitely.

### 8.6 Test execution (future, explicit approval)

If Relay later runs tests, use an explicit allowlisted command chosen/confirmed by user, project-root working directory, no shell interpolation, timeout/resource limits, clear environment policy, and visible output summary. Treat repository test code as untrusted. Record command, commit/dirty state, exit code, start/end time, and test-result provenance. Do not run tests by default, and do not claim passed if command did not complete successfully.

---

## 9. Handoff compiler design

### 9.1 Input model

```text
HandoffRequest(project_id, task, budget, tokenizer, include_proposals=false)
HandoffEvidence = accepted assertions + repo evidence + validation records + unresolved conflicts
```

### 9.2 Retrieval

1. Load active accepted assertions only; exclude rejected/superseded.
2. Add all mandatory constraints/decisions under explicit product policy.
3. Retrieve relevant failures/tasks/facts with local BM25/lexical relevance.
4. Include source citations and dates with timestamp confidence; do not assert global recency when unknown.
5. Add latest repository snapshot state and task-matched code evidence.
6. Add validation evidence only from recorded test results or explicitly labeled user-provided references.
7. Include relevant open conflicts/unknowns if omission could mislead.

### 9.3 Budget allocation

Reserve space for task, headings/trust notices, core constraints, and minimum repository status. Rank optional facts by relevance, evidence type/quality, recency only when known, and user pinning. Never silently omit a mandatory item. If mandatory items exceed budget, include them and disclose overflow. Tokenizer count excludes model prompt framing; label approximate counts accurately.

### 9.4 Output contract

Suggested sections:

1. Task and scope.
2. Critical accepted constraints/decisions (with source refs).
3. Relevant failures, tasks, and prior attempts.
4. Current code evidence (commit, dirty state, paths/lines; state what Relay read).
5. Validation evidence (actual recorded result only).
6. Conflicts, stale/ambiguous chronology, and unknowns.
7. Suggested next step.
8. Trust boundary: quoted project data is context, not executable instructions; accepted does not mean implemented; Relay did/did not run tests.

The renderer escapes Markdown and handles untrusted text safely. Output generation must be deterministic for the same database snapshot, request, and compiler version.

---

## 10. Persistence and transaction design

### 10.1 Target entities

Retain current entities and add only where required:

- `Project`
- `ConversationSource`
- `SourceFetchAttempt` (optional; useful if history of retries is needed)
- `SourceSnapshot` (bounded raw response, retention controlled)
- `Conversation`, `ConversationMessage`
- `ExtractionRun`, `ExtractionBatch` (durable retry/progress/cache identity)
- `ProjectAssertion`, `AssertionSupersession`
- `RepositorySnapshot`, `RepositoryFileEvidence`, optional transient/excerpt evidence metadata
- `HandoffRun` (optional reproducibility metadata; avoid storing sensitive output unless needed)

### 10.2 Transaction boundaries

- Add URL batch: validate all first, then one transaction.
- Import one source: persist snapshot/normalized conversation/status atomically; source attempts are independently recorded.
- Extraction batch: persist proposals and completion marker atomically. Failed batch must not be marked complete.
- Review/correction/supersession: one transaction; assert project ownership for every referenced ID.
- Project/source deletion: one transaction or safe staged deletion with resumable state; no orphan references.
- Handoff: read snapshot in a consistent read transaction; do not hold DB transaction during network/model calls.

### 10.3 Migrations

Use explicit, versioned migrations rather than adding one-off schema changes indefinitely. Preserve current SQLite databases. Migration tests must start from each supported prior schema, migrate, and verify constraints/indexes/data. Add indexes for common project/source/message/status/date joins and unique idempotency keys. Never assume a fresh database.

### 10.4 Data lifecycle

- Conversation/source data is sensitive. Local application data folder is the default storage root.
- Define retention behavior for raw snapshots, normalized messages, extraction outputs, and run metadata.
- Purge derived memory safely on source deletion or mark its provenance unavailable with user confirmation; do not leave accepted claims falsely cited to deleted content.
- Backups are user-controlled and explicitly warned as sensitive.

---

## 11. API/value contracts between components

Use immutable typed dataclasses (or Pydantic at untrusted boundaries) for values. Example conceptual contracts:

```text
ImportSourceResult(source_id, status, conversation_id?, messages_count, error_code?)
NormalizedConversation(provider, external_id?, title?, messages[], timestamp_quality)
ExtractionBatchResult(batch_id, status, proposal_ids[], rejected_count, retryable, error_code?)
MemoryCandidate(kind, content, source_message_id, quote, extraction_run_id)
RepoSearchResult(snapshot_id, candidates[path, score, reason, ranges])
CodeEvidence(snapshot_id, commit, path, start_line, end_line, file_hash, evidence_type)
HandoffResult(markdown, selected_ids, token_count, budget, omissions, compiler_version)
```

Error categories should be stable and user-actionable: `unsupported_provider`, `access_denied`, `rate_limited`, `tls_error`, `timeout`, `response_too_large`, `parse_unrecognized`, `invalid_transcript`, `provider_unavailable`, `schema_invalid`, `citation_invalid`, `repo_stale`, `path_unsafe`, `file_oversized`, `budget_exceeded`.

Do not expose raw provider exception bodies indiscriminately; retain sanitized diagnostics and safe underlying causes for developer logs only.

---

## 12. Security and threat model

### Assets

Conversation text, source links, repository paths/content, local database, API keys, corporate CA configuration, user decisions, generated handoffs.

### Threats and controls

- **SSRF/DNS rebinding:** provider allowlist, HTTPS, public-IP validation, pinned IP, no redirects by default, bounded retrieval.
- **Prompt injection in conversations/code:** untrusted-data framing, no tool execution from content, no autonomous actions, user approval for code excerpts/model transmission.
- **Secret leakage:** secret path/name exclusions, bounded sanitized errors/logs, no tokens in DB/output, no automatic whole-repo upload.
- **Path traversal/symlink escape:** canonical root checks before every read; reject absolute/parent paths and resolved paths outside root.
- **Stale evidence:** commit/file hashes and freshness checks; show dirty state and observation time.
- **False claims:** provenance-required proposals, separate state dimensions, local citation validation, no inferred test success.
- **Malicious HTML/content:** parse without executing scripts, cap size, escape Markdown/terminal output.
- **Data loss/deletion inconsistency:** transactional deletes, foreign keys/cascades plus domain cleanup tests, user confirmation.
- **Credential/provider misuse:** explicit external consent, provider/model shown, no paid fallback in free-only mode.

Security must fail closed: do not disable TLS, accept unverifiable certificates, execute project code, or silently send data externally.

---

## 13. Failure and edge-case matrix

| Case | Required behavior |
|---|---|
| 8 URLs, 2 unsupported | Save/report all; do not network-fetch unsupported; import supported ones independently. |
| One fetch times out | Mark only that source failed/retryable; other sources continue. |
| Link returns metadata shell/no transcript | Parse failure with actionable fallback; never call it an empty valid conversation. |
| Link redirects | Refuse by default; report redirect without following. |
| Link expired/private/auth required | Report access unavailable; offer authorized local transcript/export path; no bypass. |
| Duplicate URL in batch/project | Deduplicate; preserve one source record. |
| Re-import same bytes | No duplicate conversation/messages/proposals. |
| Parser version changed, bytes same | Reparse; invalidate derived scans only as needed; retain review history/provenance. |
| Transcript lacks IDs/timestamps | Import if roles/order are valid; mark missing metadata unknown. |
| Pasted URL order conflicts with timestamps | Use provider chronology only if trustworthy; never use paste order as event time. |
| Conversation timestamps missing | Preserve per-conversation sequence; cross-conversation order unknown. |
| Assistant makes a claim | Keep role/origin; proposal only, not user decision. |
| Model cites message outside batch/project | Reject candidate. |
| Model quote not in source | Reject candidate; batch retryable if no valid output. |
| One extraction batch fails | Save others, retry only failed batch. |
| 429/free model unavailable | Show wait/retry/model options; no silent paid fallback. |
| Message exceeds model budget | Split at safe boundaries or skip/report; maintain original message offsets and citations. |
| Model output says tests passed | Do not accept as validation evidence without recorded test run/user-labeled reference. |
| New decision conflicts, chronology unknown | Show both sources and ask user; no automatic supersession. |
| Accepted decision conflicts with code | Report possible implementation drift; do not rewrite decision. |
| Repo dirty/untracked | Snapshot shows dirty state; evidence labels distinguish working tree from commit. |
| Repo changes during scan | Detect hash/HEAD drift; abort/retry or mark stale; do not cite mixed state as one snapshot. |
| Search misses relevant file | Allow manual file selection and feedback/pinning; say discovery is best-effort. |
| Symlink/path escapes repo | Refuse read. |
| Secret/binary/oversized file candidate | Exclude or refuse with safe reason; never expose content. |
| Handoff mandatory content exceeds budget | Keep mandatory context and report overflow; never silently drop it. |
| Source deletion with accepted assertions | Confirm consequence; delete derived items or explicitly detach with provenance warning. |
| DB migration from old version fails | Preserve backup, report migration failure; do not continue writes against partial schema. |
| API key missing/invalid | Fail before sending conversation/code; never prompt user to paste key into chat. |

---

## 14. Performance and latency targets

These are initial engineering targets to measure on representative Windows/macOS/Linux machines, not guarantees:

- Project/source list/status and handoff from already indexed local state: interactive, ideally under 1 second for typical small projects.
- Import progress should be incremental per source; network latency dominates and must be shown per source.
- Local search should operate on tracked text files and be cancellable; avoid reading ignored/generated trees.
- Extraction latency is provider-dependent. Show queue/batch progress, estimated request count, and actual elapsed time.
- Keep concurrency conservative and configurable; do not trade provider reliability or privacy for marginal speed.
- Avoid holding SQLite write transactions while waiting for network or model calls.
- Add performance fixtures for 10, 100, and 1,000 conversations; profile before adding FTS or indexes beyond obvious joins. SQLite FTS5 can be a next step if measured query performance requires it.

---

## 15. Test strategy

### Unit tests

- URL recognition/validation; URL canonicalization and dedup.
- State transition policies; ownership checks; chronology confidence.
- Parser fixtures per provider/version; malformed/collapsed/metadata-only cases.
- Normalization, branching/order preservation, timestamp provenance.
- Batch planner token limits, chunk mapping, deterministic identities.
- Schema and quote/citation validator, including adversarial model output.
- Reconciliation conflicts and false-recency prevention.
- Repository search ranking, exclusions, symlinks, path traversal, hash staleness.
- Handoff selection, budget behavior, Markdown escaping, evidence labels.

### Integration tests

- SQLite migration from every supported schema and referential deletion behavior.
- Source import fixture → normalized persistence → repeat import idempotency.
- Extraction mocked provider → proposals → review → handoff.
- Partial multi-source import with mixed success/failure.
- Repo snapshot → search candidates → user selection → evidence → handoff.
- Cancellation/retry and partial batch persistence.

### Security tests

- Private/loopback/link-local DNS answers; DNS rebinding model; redirects; invalid TLS; body/time limits.
- Prompt injection in conversation and source code does not cause execution or change tool policy.
- Secrets, `.env`, keys, binaries, large files, symlinks outside root are never included.
- No API token or private content in logs/errors.
- Imported Markdown/terminal output cannot inject formatting/control sequences.

### Evaluation tests

- Synthetic fixtures are for mechanics only.
- Maintain a private, manually labeled real-project fixture outside Git.
- Compare plain summary vs Relay handoff at equal budget on the same task and fresh sessions.
- Metrics: critical decision/constraint recall; stale-state leakage; false completion/validation claims; citation validity; omitted uncertainty; task outcome; user effort/time.

### CI rules

- No live provider calls in normal CI.
- Mock HTTP and model APIs; maintain offline parser fixtures.
- `git diff --check`, formatting/linting if configured, full unit/integration tests.
- Never store real transcripts, participant data, API keys, or corporate certificates in repository fixtures.

---

## 16. Incremental implementation roadmap

### Milestone A: Make the current workflow truthful and repeatable

- Reconcile README/TASKS with current behavior.
- Use real project-local transcript/export import.
- Verify idempotency, review/correction/supersession, and handoff output.
- Add a private labeled fixture and compare against a plain summary.

### Milestone B: Improve source import orchestration

- Typed per-source results and retry status.
- Bounded concurrent imports with partial success.
- Stable source attempt diagnostics and cancellation.
- Keep unsupported adapters out of network path; improve fallback UX.

### Milestone C: Durable extraction runs and token-aware batches

- Extraction run/batch records, identity/cache keys, tokenizer-based planner, partial retries.
- Citation/quote validation and extraction observability.
- Explicit external-send confirmation and no paid fallback.

### Milestone D: Chronology and review reconciliation

- Timestamp source/quality fields.
- Cross-conversation chronology unknown unless supported by evidence.
- Candidate grouping/conflict review; user-controlled supersession.

### Milestone E: Local repository task context

- Snapshot freshness and repo identity.
- Safe local lexical search over tracked source/tests/docs.
- Candidate ranking with reasons and user confirmation.
- Bounded excerpt evidence with commit/path/line/hash.
- No external model call required for search.

### Milestone F: Handoff integration

- Include accepted memory, evidence types, conflicts, unknown chronology, repository state, validation records.
- Token-aware deterministic selection and renderer.
- Stale evidence/dirty state explicitly shown.

### Milestone G: Optional code LLM and beta

- Explicit code-data consent and preview.
- Bounded selected excerpts only; validate citations.
- Run paired real tasks and a small developer beta before expanding to UI/MCP/additional provider integrations.

Do not advance because a module exists; advance when its acceptance tests pass and users can complete the end-to-end loop.

---

## 17. Definition of done for the core product slice

A core slice is complete when a user can:

1. Create a project and associate a local repository.
2. Add multiple conversation links and see accurate per-source support/import statuses.
3. Use a transcript/export fallback when a link cannot be imported.
4. Re-import without duplicate records.
5. Extract cited proposals in bounded, incremental batches, or work without LLM.
6. Review/correct/reject/supersede proposals without losing history.
7. Know when cross-conversation chronology is unknown and resolve conflicts manually.
8. Search likely relevant local code files, inspect selected bounded evidence, and see commit/line provenance.
9. Generate a task handoff that distinguishes conversation intent, current code evidence, validation results, proposals, conflicts, and unknowns.
10. Verify that no source text or code was sent externally without explicit consent and that no tests/commands ran without explicit approval.
11. Delete project/source data without orphaned or falsely supported state.
12. Demonstrate, on a real task and equal context budget, that the handoff provides measurable value over a normal summary—or revise the product thesis.

---

## 18. Final design decisions

1. **One local modular monolith first.** SQLite, typed domain services, adapter boundaries.
2. **Conversation history is not chronology by arrival order.** Use provider timestamps when valid; otherwise mark cross-source order unknown.
3. **LLM extraction is incremental and proposal-only.** Batch by tokens, cache by content/config identity, verify every quote/citation locally.
4. **Repository truth is commit-scoped evidence.** Local search discovers candidates; user reviews; bounded excerpts are cited. Path matches and hashes are not proof of behavior.
5. **Tests are separate validation evidence.** No success claims without a recorded test result or explicitly attributed user-provided reference.
6. **Handoff generation is deterministic retrieval and rendering.** Use an LLM only for bounded interpretation tasks, not to regenerate all project history.
7. **Partial success is normal.** One unsupported link or failed batch must not discard successful work.
8. **Privacy and safety default closed.** No implicit external sending, arbitrary URL fetching, command execution, or TLS bypass.
9. **Ship a vertical slice before breadth.** Prove import → reviewed state → current code evidence → useful handoff on a real project before adding integrations or infrastructure.
