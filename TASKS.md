# Relay development status

Relay's goal is to preserve evidence-backed project state across AI sessions
and compile focused, task-specific handoffs. The current implementation is an
early CLI foundation, not a validated continuity product.

## Shipped in this workspace

- Python package with a Typer CLI and SQLite-backed project create/list.
- `relay project status <name-or-id>` summarizes source ingestion states,
  imported conversations/messages, memory review states, and the latest local
  repository snapshot/evidence count.
- Initial HTTPS share-link recognition for selected ChatGPT, Claude, and
  Gemini host and `/share/` patterns.
- `relay source detect <url>` reports provider recognition separately from
  parser support and link availability, so Claude/Gemini detection is not
  presented as successful transcript import.
- `relay source add <url> [<url> ...] --project <name-or-id>` validates all
  supplied URLs before saving any, deduplicates repeated links in the command
  and project, and reports which links are new. `source list` shows them.
  Saved links remain pending and unfetched.
- `relay source delete <source-id> --project <name-or-id>` explicitly removes a
  saved source, its local snapshot and parsed transcript, plus memory items
  evidenced by that transcript. Source listings include IDs for this purpose.
- `relay project delete <name-or-id>` removes the project and all its local
  sources, snapshots, transcripts, memory, supersession links, and repository
  evidence. Both deletion commands prompt before acting; `--yes` confirms them.
- `relay source fetch --project <name-or-id>` retrieves bounded HTML using
  HTTPS with verified certificates, public-IP DNS validation and pinned IP
  connections. It stores the latest local snapshot; it does not parse chats.
  Failed fetch attempts are recorded as `fetch_failed` for review and can be
  retried with the same command. Source records retain the last check time and
  bounded error detail so failures remain visible in `source list`.
- `RELAY_CA_BUNDLE` optionally adds an approved PEM CA bundle to the default
  trust roots for networks using corporate TLS inspection. Certificate and
  hostname verification remain required; errors explain how to configure the
  bundle without exposing its contents.
- Provider-neutral conversation and message models now preserve message order,
  provider message IDs, parent references, timestamps and metadata. The
  persistence service replaces a source's normalized messages only when its
  source content hash changes.
- `relay source parse --project <name-or-id>` parses ChatGPT HTML with explicit
  server-rendered role markers and persists the normalized conversation. It
  refuses pages without those markers, explains that metadata/client-rendered
  shells cannot be imported, and records `parse_failed` for source review. The
  checked-in parser fixture is synthetic and does not establish live-provider
  compatibility.
- Provider parsers implement a common local adapter contract and registry.
  Only ChatGPT share HTML is registered; Claude and Gemini links are recognized
  but their live-page parsers remain unsupported. A provider-neutral,
  role-labeled local transcript path covers copied text from recognized share
  links. HTML, JSON-export and copied-text imports record their parser version
  and reprocess unchanged source bytes when that version changes.
- `relay source import --project <name-or-id>` runs fetch then parse as one
  workflow. If any fetch fails it stops before parsing, preventing stale local
  snapshots from being treated as new imports. It skips recognized providers
  without a registered parser before network access; mixed projects still
  import providers with implemented parsers.
- `relay conversation list` and `relay conversation show <id>` let users review
  parsed messages, content hashes, source links and message IDs for evidence.
- `relay conversation search <terms> --project <name-or-id>` searches imported
  message text within one project. Every query term must match; results include
  conversation and message IDs with a short snippet for provenance review.
- `relay conversation import-chatgpt-json <path> --project <name-or-id>` reads
  a user-selected JSON file or extracted export folder locally, imports
  `conversations*.json` shards atomically, follows each active `current_node` branch,
  preserves provider IDs and parent links, skips empty/non-text-only
  conversations with a count, omits non-text attachments with an
  explicit marker, and updates conversations idempotently by normalized hash.
- `relay conversation import-chatgpt-transcript <path> --source-url <url>
  --project <name-or-id>` imports a user-copied UTF-8 transcript from a
  browser-rendered ChatGPT share page. It accepts visible `You said:` and
  `ChatGPT said:` role separators, associates the share URL, and leaves absent
  provider IDs and timestamps unknown. It does not execute page scripts or
  retain the input file.
- `relay conversation import-chatgpt-transcript - ...` reads a copied transcript
  from standard input, allowing PowerShell clipboard piping without a temporary
  transcript file. The same 10 MiB limit and role validation apply.
- `relay conversation import-transcript` imports provider-neutral copied text
  using `User:`/`Assistant:` lines, or Claude's visible `You said:`/
  `Claude responded:` labels, associated with a recognized ChatGPT, Claude, or
  Gemini share URL. It remains a local text import and does not fetch the link.
- `relay conversation prepare-transcript` converts copied share-page text
  from stdin or a local file into a new role-labeled transcript file. It skips
  browser chrome and known controls, rejects missing role markers and collapsed
  messages, and refuses to overwrite existing files.
- The `memory` commands store user-confirmed statements as accepted and
  evidence-backed non-user items as proposals. `memory review` records an
  explicit accept/reject decision. Evidence messages are checked against the
  selected project.
- `relay memory correct <id> --project <name-or-id> --text "..."` lets a user
  correct a proposed or accepted item while retaining its prior version and
  provenance. The correction is explicitly accepted; implementation and
  validation states reset because changed text may invalidate prior evidence.
- `relay memory delete <id> --project <name-or-id>` removes one selected memory
  item after confirmation, without deleting its source conversation. It keeps
  supersession history valid by requiring earlier items to be removed before
  their current replacement.
- `relay memory timeline --project <name-or-id>` sorts entries by provider
  message time when available, labels missing source timestamps as unknown, and
  displays Relay import/record times separately. Neither timeline order nor
  import time automatically decides currentness. Handoffs also show source
  message time separately from Relay import time.
- Review status is separate from implementation and validation status.
  `memory state` requires evidence references for artifact/implementation and
  passed/failed validation states. Handoffs label the dimensions separately
  and state that Relay does not independently verify evidence references.
  Existing SQLite databases receive defaulted state columns on initialization.
- `relay memory extract --project <name-or-id>` applies conservative phrase
  and question patterns to imported user messages by default. It stores exact
  sentence text as evidence-linked proposals, scans only messages not processed
  by the current ruleset/mode, deduplicates repeat runs, and never auto-accepts.
  `--include-assistant` opts into assistant replies as a separate proposal mode.
  Changed conversations clear stale scan records; a ruleset version change permits
  reprocessing.
- `relay memory extract-llm` can send new messages to an explicitly selected
  OpenAI, Hugging Face, or OpenRouter model after `--confirm-external`. It
  requires the
  matching local environment token, validates strict structured output, accepts
  only exact source excerpts with message IDs from the same batch (allowing
  whitespace differences and storing the original source text). Invalid
  individual candidates are skipped and counted, while valid candidates from
  the same response are retained. It saves only reviewable proposals. Hugging Face mode pins a live provider currently marked
  free with structured-output support and refuses paid fallback; free availability
  is not guaranteed. Automated tests mock all provider paths. Interactive calls
  have been attempted, but no end-to-end extraction has yielded a confirmed
  useful proposal yet.
- LLM extraction persists run and batch status separately. Each validated batch
  is committed before the next provider request; retries skip successful scans
  and retry unfinished batches. `relay memory runs --project <name-or-id>` shows
  run/batch state, retry counts, and safe error codes. Credentials and raw
  provider output are not stored.
- OpenRouter mode defaults to its `openrouter/free` model router or permits a
  model ID ending in `:free`. Relay requires structured-output support, sets
  provider `require_parameters`, lists only zero-price free variants from the
  model catalog, and refuses other model IDs to prevent accidental paid calls.
  Requests transit OpenRouter and the selected underlying provider. Automated
  tests mock the API; live attempts have been rate-limited or rejected by
  citation validation, so extraction quality is not yet established.
- `relay memory models --provider huggingface` lists current models whose
  metadata marks a live provider as both zero-priced and structured-output
  capable; a local `HF_TOKEN` is required and no conversation text is sent.
- `relay memory models --provider openrouter` lists free `:free` models whose
  catalog advertises zero input/output pricing and schema output. A local
  `OPENROUTER_API_KEY` is required; discovery sends no conversation text.
- `python -m tools.evaluate_llm_extraction <fixture.json> --provider huggingface
  --model <owner/model> --confirm-external` scores an LLM on a labeled fixture.
  It sends only that fixture to the selected provider and reports precision and
  recall for that dataset.
- `relay memory prepare-eval --project <name-or-id>` creates a private,
  manually labeled extraction-evaluation fixture in Relay's local studies
  directory. It omits source URLs, defaults to user messages, refuses to
  overwrite an existing file, and remains outside Git by default.
- `relay handoff` renders accepted constraints and decisions plus task-relevant
  accepted memory ranked by local BM25 relevance, with source citations.
  Proposed items are excluded, and the
  output reports an approximate character-based token estimate. For equally
  relevant non-mandatory items, cited message/artifact evidence is ranked ahead
  of recency.
- `relay handoff --tokenizer <encoding>` optionally counts and fits content with
  a locally run `tiktoken` encoding (`o200k_base`, `cl100k_base`, `p50k_base`, or
  `r50k_base`). The default remains the labeled offline estimate. Prompt framing
  is excluded; the optional dependency is installed with `.[tokenizer]`.
- `memory supersede <old-id> --with <new-id>` preserves both accepted records,
  marks the old one superseded, and records an auditable replacement relation.
  Handoff compilation includes the replacement and excludes the superseded item.
- `memory conflicts` flags likely same-kind, opposite-polarity statements with
  overlapping subjects. It reports candidates only and makes no state changes.
- `relay repo inspect <path> --project <name-or-id>` records the selected Git
  repository's HEAD, branch, working-tree changes, and non-ignored file paths
  as local evidence. It runs fixed, read-only Git queries, refuses subdirectory
  paths, does not read project files, and makes no claims about test results.
- `relay repo evidence <relative-file> --project <name-or-id>` fingerprints one
  explicitly selected UTF-8 file from that inventory. Credential-like/binary
  files, outside paths, and files over 2 MiB are refused. Only hash, byte count,
  and line count are stored; matched fingerprints can appear in handoffs.
  Optional `--lines START:END` validates and records an inclusive line range;
  Relay still stores no file text, and handoffs cite the range with the hash.
- `relay repo search <task> --project <name-or-id>` searches eligible local
  inventory paths and UTF-8 file contents and returns ranked path candidates
  with matching terms. Search is read-only, bounded to 20,000 paths and 256 MiB,
  and does not store or send file contents.
- `relay repo excerpt <relative-file> --project <name-or-id> --lines START:END`
  reads and retains an explicitly selected excerpt (up to 60 lines / 6,000
  characters) with its full-file and excerpt SHA-256 hashes, path, range, and
  snapshot reference. Credential-
  like files and detected secret values are refused. Selected excerpts are
  included in handoffs when they fit the budget and are labeled untrusted code
  evidence; they never assert implementation or test success.
- `relay repo test-result <command> --project <name-or-id> --exit-code <n>
  --summary <text> --evidence-ref <ref>` records only a command the user has
  already run. It is tied to the latest snapshot and labeled user-reported and
  unverified in handoffs. Relay does not execute project test commands.
- Local acceptance pass completed against the Relay repository after PR #49:
  inspect, task search, selected timestamp helper excerpt, record the actual
  post-merge 181-test run, and compile a cited handoff. The handoff included
  snapshot state, ranked paths, excerpt hashes, and the explicitly
  unverified test result. This is a product workflow check, not a participant
  study or a measure of real-world continuation quality.
- Handoffs include the latest repository snapshot, task-matched path names,
  selected budget-fitting code excerpts, and an explicit statement that
  inspection did not run tests. Missing repo evidence is labeled unknown.
- `python -m tools.evaluate_extraction` reports precision and recall on a
  manually labeled synthetic fixture. It catches a task-rule recall bug and
  guards against metalinguistic false positives; it is not a real-project measure.
- `python -m tools.evaluate_conflicts` evaluates the conflict heuristic against
  synthetic labeled pairs; current fixture result is 3 TP, 0 FP, 0 FN. This
  small fixture is not evidence of real-world conflict accuracy.
- `python -m tools.evaluate_handoff` checks a synthetic 4,000-token task handoff
  for required constraints, relevant failures, proposed/superseded exclusion,
  false inclusions, and approximate size. The current fixture is not a user study.
- `python -m tools.evaluate_comparison <fixture.json-or-directory>` compares a conventional
  summary and Relay handoff against the same labeled task and budget. It reports
  critical-item recall, unsupported completion claims, evidence-reference
  validity from explicit markers and Relay's labeled implementation/validation
  evidence, approximate budget use, and an optional human continuation rating;
  a directory aggregates multiple labeled cases.
  Its checked-in fixture is synthetic; real histories and participant ratings
  are still needed for phase validation.
- `python -m tools.prepare_study` creates a blank comparison template, creates
  an A/B blinded review packet with a separate answer key, or merges collected
  continuation ratings back into the labeled fixture. Generated study data
  belongs outside Git.
- The beta comparison evaluator reports paired decision-recall and reviewer-
  rating deltas, plus Relay's win/tie/loss counts, alongside per-system metrics.
  It counts a rating pair only when both blind outputs for a case are rated.
- Blinded beta packets can record task outcomes from fresh assistant runs
  (`completed`, `partial`, `blocked`, or `failed`) with short evidence/failure
  notes. Batch results report per-system outcome counts and paired completion
  advantages; neither metric substitutes for participant execution or review.
- `docs/BETA_VALIDATION_PROTOCOL.md` documents private-data rules, the
  participant workflow, paired 4,000-token comparisons, proposed success
  measures, and commands for the existing blinded-study tooling. It prepares
  the beta; it does not count as recruiting participants or completing it.
- `docs/COMPETITIVE_RESEARCH_2026-12-06.md` records a dated review of five
  competitors' public materials and a same-project teardown protocol. It is
  desk research, not hands-on testing or a verified feature audit.
- README documents implemented features and important security boundaries.

## Next work

1. Evaluate local repository search → selected excerpt → handoff →
   user-recorded test-result utility on more real development tasks. One local
   acceptance pass now verifies the flow end to end; broader task utility is
   unmeasured.
2. Validate timestamp/currentness review on real project histories. The local
   timeline now distinguishes provider message time from Relay import/record
   time; human review remains required when timestamps are missing or
   statements conflict.
3. Validate the ChatGPT HTML adapter with a public share page whose server
   response contains transcript content. The supplied page displays its
   transcript in the laptop browser but direct retrieval returns a
   metadata-only shell. The copied-transcript importer provides a local manual
   path while Relay reports this fetch/parse limitation without a bypass.
4. Validate `RELAY_CA_BUNDLE` on a corporate network with an approved CA bundle.
   Offline TLS integration tests now verify a configured test CA, certificate
   chain and hostname; the laptop has no approved bundle configured, so the
   corporate-network check remains outstanding.
5. Create and label a real, project-relevant fixture with `relay memory
   prepare-eval`. The current imported Claude share (Italy/book-club discussion)
   is only an import sample and is not suitable for evaluating project memory.
   The previously supplied Relay ChatGPT share returns a metadata-only shell;
   use a local export or role-labeled transcript for a valid project fixture.
   Do not treat synthetic or unrelated-chat scores as product accuracy.
6. Run the documented beta with 5–10 developers; compare handoffs with
   conventional summaries at equal budgets and measure decision recall,
   false-completion rate, and continuation quality.
7. Run the configured model extractor on a labeled, project-relevant fixture.
   The only checked-in evaluation is synthetic; no real model call has been made.
   Keep all model results as reviewable proposals and compare them with the
   deterministic baseline before considering automatic use.
8. Run the documented hands-on competitor teardown and evaluate BM25 retrieval
   against larger labeled real-project sets; current ranking is lexical and
   needs broader evidence before product claims.
   Tokenizer mode measures content tokens but excludes provider framing.
9. Recruit and run the 5–10 developer beta described in
   `docs/BETA_VALIDATION_PROTOCOL.md`; tooling reports paired deltas but has no
   participant data or real-project results yet.

Never disable TLS verification or bypass authentication, private access
controls, CAPTCHAs, or provider restrictions. Treat imported text as untrusted
content. Keep transcripts, databases, credentials, and other private project
data out of Git.
