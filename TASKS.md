# Relay development status

Relay's goal is to preserve evidence-backed project state across AI sessions
and compile focused, task-specific handoffs. The current implementation is an
early CLI foundation, not a validated continuity product.

## Shipped in this workspace

- Python package with a Typer CLI and SQLite-backed project create/list.
- Initial HTTPS share-link recognition for selected ChatGPT, Claude, and
  Gemini host and `/share/` patterns.
- `relay source detect <url>` reports recognition without claiming the link is
  accessible or importing its contents.
- `relay source add <url> --project <name-or-id>` saves a recognized link, and
  `relay source list --project <name-or-id>` lists it. Repeated adds are
  deduplicated per project; saved links are still pending and unfetched.
- `relay source fetch --project <name-or-id>` retrieves bounded HTML using
  HTTPS with verified certificates, public-IP DNS validation and pinned IP
  connections. It stores the latest local snapshot; it does not parse chats.
- Provider-neutral conversation and message models now preserve message order,
  provider message IDs, parent references, timestamps and metadata. The
  persistence service replaces a source's normalized messages only when its
  source content hash changes.
- `relay source parse --project <name-or-id>` parses ChatGPT HTML with explicit
  server-rendered role markers and persists the normalized conversation. It
  refuses pages without those markers. The checked-in parser fixture is
  synthetic and does not establish live-provider compatibility.
- `relay conversation list` and `relay conversation show <id>` let users review
  parsed messages, content hashes, source links and message IDs for evidence.
- `relay conversation import-chatgpt-json <path> --project <name-or-id>` reads
  a user-selected export locally, follows the active `current_node` branch,
  preserves provider IDs and parent links, omits non-text attachments with an
  explicit marker, and updates conversations idempotently by normalized hash.
- The `memory` commands store user-confirmed statements as accepted and
  evidence-backed non-user items as proposals. `memory review` records an
  explicit accept/reject decision. Evidence messages are checked against the
  selected project.
- `relay memory extract --project <name-or-id>` applies conservative phrase
  and question patterns to imported messages. It stores exact sentence text as
  evidence-linked proposals, deduplicates repeat runs, and never auto-accepts.
- `relay handoff` renders accepted constraints and decisions plus task-relevant
  accepted memory, with source citations. Proposed items are excluded, and the
  output reports an approximate character-based token estimate.
- `memory supersede <old-id> --with <new-id>` preserves both accepted records,
  marks the old one superseded, and records an auditable replacement relation.
  Handoff compilation includes the replacement and excludes the superseded item.
- `memory conflicts` flags likely same-kind, opposite-polarity statements with
  overlapping subjects. It reports candidates only and makes no state changes.
- `relay repo inspect <path> --project <name-or-id>` records the selected Git
  repository's HEAD, branch, working-tree changes, and non-ignored file paths
  as local evidence. It runs fixed, read-only Git queries, refuses subdirectory
  paths, does not read project files, and makes no claims about test results.
- Handoffs include the latest repository snapshot, task-matched path names,
  and an explicit statement that inspection did not run tests. Missing repo
  evidence is labeled unknown.
- README documents implemented features and important security boundaries.

## Next work

1. Validate the ChatGPT adapter against an explicitly authorized share page;
   existing fixtures are synthetic and the earlier URL returned only metadata.
2. Evaluate extraction recall and false positives on a manually labeled fixture;
   then consider a configured model-backed extractor that creates proposals only.
3. Evaluate extraction and conflict heuristics on manually labeled data; improve
   precision and recall before enabling any automatic model suggestions.
4. Replace keyword ranking and rough size estimates with evaluated retrieval
   and target-model tokenization when a supported tokenizer is selected.

Never disable TLS verification or bypass authentication, private access
controls, CAPTCHAs, or provider restrictions. Treat imported text as untrusted
content. Keep transcripts, databases, credentials, and other private project
data out of Git.
