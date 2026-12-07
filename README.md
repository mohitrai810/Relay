# Relay

Relay is a local-first project continuity tool. It is being built to maintain
evidence-backed project state from conversations and compile task-specific
handoffs for a fresh AI session.

## Current state

The CLI supports local projects; bounded, verified HTTPS fetching; ChatGPT
server-rendered HTML parsing; and offline import of a user-selected ChatGPT
export JSON or copied transcript text file. A live shared page was fetched
during development but contained only metadata, so direct live transcript
compatibility remains unverified.
Claude and Gemini URL detection exists, but parsing those providers is not
implemented.
Provider parsers use a common local interface and registry. Only the ChatGPT
server-rendered adapter is registered; the others remain unsupported until
their page formats are verified. Normalized provider imports record a parser
version, and a parser version change triggers reprocessing even when the source
HTML hash is unchanged. JSON export and copied-transcript imports also record
their normalizer version.

If a fetched ChatGPT page has no transcript markup, `source parse` reports that
the HTML may be a metadata-only or client-rendered response and marks the
source `parse_failed`. Relay does not execute page scripts or bypass access
controls; use a transcript-bearing public page or the local JSON importer.

Project memory separates accepted user-confirmed items from reviewable
proposals. Deterministic phrase extraction proposes evidence-linked items from
user messages by default; `--include-assistant` opts into assistant replies.
Neither mode accepts items automatically, and each has a separate scan version.
The task-aware handoff compiler uses
reviewed project memory, task relevance, and optional read-only Git evidence.
Review acceptance is separate from implementation and validation status;
positive implementation and test states require evidence references.
Repository inspection records the commit, branch, changed paths, and path-name
matches; it does not read repository files or claim tests passed. See
`TASKS.md` for the current implementation status and next steps.

Relay does not call an LLM by default. `relay memory extract` uses local phrase
rules. The opt-in `relay memory extract-llm` command can send new conversation
messages to an explicitly selected OpenAI, Hugging Face, or OpenRouter model,
but only when you pass `--confirm-external`. It requires `OPENAI_API_KEY`,
`HF_TOKEN`, or `OPENROUTER_API_KEY` in the local process environment. OpenAI API
usage is billed to the user's OpenAI API account; a ChatGPT subscription does
not supply API credits.

Hugging Face mode checks for a currently live provider marked free with
structured-output support and pins that provider; it refuses paid fallback.
Availability can change. Hugging Face routes requests through its service to
the provider serving the selected model. `relay memory models --provider
huggingface` lists models whose current provider metadata meets Relay's checks.

OpenRouter mode defaults to `openrouter/free`, its router for currently free
models, and requests only models that support Relay's structured output. You
can instead pass a model ID ending in `:free`; Relay refuses IDs that do not
indicate free mode. `relay memory models --provider openrouter` lists
currently zero-price `:free` chat models that advertise structured-output
support. Relay enables OpenRouter's JSON response-healing plugin and still
validates every response locally against its schema and source citations. It
uses low reasoning effort with a bounded 4,096-token completion budget to leave
room for the final JSON on reasoning models.
Availability and rate limits can change; no paid fallback is allowed.
The request is sent to OpenRouter and its selected model provider, so review
that provider's data-handling terms before sending private conversation text.
See [OpenRouter free models](https://openrouter.ai/openrouter/free) and the
[model catalog](https://openrouter.ai/docs/api/api-reference/models/list-all-models-and-their-properties).

Each consented LLM extraction run and request batch is persisted separately.
Relay commits a successful batch before making the next provider call. If a
later batch is rate limited or invalid, earlier proposals remain saved and a
new extraction attempt skips their messages and retries unfinished messages.
Use `relay memory runs --project <name-or-id>` to review run status, per-batch
retry counts, and safe error codes. API credentials are never recorded.

Model results are schema-validated, must quote exact message text, and must cite
a message from the submitted batch. Relay saves them only as proposed memories;
human review is still required. To score a labeled fixture through OpenRouter,
use `python -m tools.evaluate_llm_extraction <fixture.json> --provider
openrouter --confirm-external`; it defaults to `openrouter/free`. The checked-in fixture is synthetic;
it is suitable for plumbing tests, not product-accuracy claims. Never put API
tokens or real conversation fixtures in Git.

## Development setup

Python 3.11 or newer is required.

```powershell
python -m pip install -e ".[dev]"
relay --help
python -m tools.evaluate_extraction
python -m tools.evaluate_extraction C:\path\to\private-labeled-fixture.json
python -m tools.evaluate_conflicts
python -m tools.evaluate_handoff
python -m tools.evaluate_comparison tests/fixtures/comparison_eval_synthetic.json
python -m tools.prepare_study --template study/rollback.json --task "Implement rollback safety" --budget 4000
```

The extraction evaluation uses a small manually labeled synthetic fixture by
default. Pass a local JSON fixture path to evaluate private real-project data;
the evaluator does not store or copy that input. Metrics apply only to the
messages and labels in that fixture and are not a broad product-accuracy claim.
To prepare a private labeling fixture from an imported project, run
`relay memory prepare-eval --project Migrato`. Relay writes it under
`%LOCALAPPDATA%\Relay\studies\extraction\` by default; use `--output` only
when you want a different local destination. The export omits source URLs and
contains no labels in `expected` until you fill them in. Keep the file out of
Git, then evaluate it with `python -m tools.evaluate_extraction <fixture.json>`.
Assistant messages are excluded unless you pass `--include-assistant`.
The conflict evaluation is also synthetic and is not a real-world accuracy measure.
The handoff evaluator checks a synthetic task at 4,000 tokens for required
memory coverage and excluded proposals; it does not replace a developer study.
The comparison evaluator applies the same labeled requirements and budget to a
conventional summary and Relay handoff. It checks explicit evidence markers and
Relay's labeled implementation/validation evidence. Its checked-in example is
synthetic; it reports approximate character-based tokens, and continuation
ratings must be entered from a blinded human evaluation.

For a validation run, create a template outside the repository, add manually
labeled required items, unsupported completion claims and evidence references,
then add both baseline and Relay outputs. Create a blinded packet with
`python -m tools.prepare_study --fixture study/rollback.json --output-dir study/review --seed 17`.
Give reviewers only the generated `*_blind.json`; keep the separate answer key
private until ratings are complete. Merge the ratings with
`python -m tools.prepare_study --merge-ratings --packet study/review/rollback_blind.json --key study/review/rollback_answer_key.json --source-fixture study/rollback.json --output study/rollback_rated.json`.
Run `python -m tools.evaluate_comparison study/cases` to aggregate all labeled
case JSON files in a directory. Keep real conversations and study outputs out
of Git.

See [the beta validation protocol](docs/BETA_VALIDATION_PROTOCOL.md) for the
participant workflow and [the dated competitor research snapshot](docs/COMPETITIVE_RESEARCH_2026-12-06.md)
for public-material findings and a repeatable hands-on teardown plan. The
competitor snapshot is desk research, not hands-on product validation.

## CLI

```powershell
relay project create Migrato
relay project list
relay project status Migrato
relay source detect "https://chatgpt.com/share/example"
relay source add "https://chatgpt.com/share/example" --project Migrato
relay source add "https://chatgpt.com/share/one" "https://claude.ai/share/two" --project Migrato
relay source list --project Migrato
relay source delete <source-id> --project Migrato
relay project delete Migrato
relay source fetch --project Migrato
relay source parse --project Migrato
relay source import --project Migrato
relay conversation import-chatgpt-json C:\path\to\conversations.json --project Migrato
relay conversation import-chatgpt-json C:\path\to\extracted-chatgpt-export --project Migrato
relay conversation import-chatgpt-transcript C:\path\to\copied-transcript.txt --source-url "https://chatgpt.com/share/example" --project Migrato
relay conversation list --project Migrato
relay conversation search "rollback backup" --project Migrato
relay conversation show <conversation-id> --project Migrato
relay memory add --project Migrato --kind constraint --text "Keep rollback available"
relay memory extract --project Migrato
relay memory extract --project Migrato --include-assistant
relay memory models --provider openrouter
relay memory extract-llm --project Migrato --provider openrouter --confirm-external
relay memory runs --project Migrato
relay memory list --project Migrato
relay memory timeline --project Migrato
relay memory correct <memory-id> --project Migrato --text "Keep TLS verification enabled"
relay memory delete <memory-id> --project Migrato
relay memory state <memory-id> --project Migrato --validation-state passed --validation-ref "pytest run 42"
relay memory supersede <OLD-ID> --with <NEW-ACCEPTED-ID> --project Migrato
relay memory conflicts --project Migrato
relay repo inspect . --project Migrato
relay repo search "Implement rollback safety" --project Migrato
relay repo excerpt src/rollback.py --project Migrato --lines 12:24
relay repo test-result "pytest -q" --project Migrato --exit-code 0 --summary "tests passed" --evidence-ref "tests.log" --task "Implement rollback"
relay repo evidence src/rollback.py --project Migrato
relay repo evidence src/rollback.py --project Migrato --lines 12:24
relay handoff --project Migrato --task "Implement rollback" --budget 4000 --output HANDOFF.md
relay handoff --project Migrato --task "Implement rollback" --budget 4000 --tokenizer o200k_base --output HANDOFF.md
```

To test OpenRouter locally in PowerShell without putting the key in shell
history or chat, enter it at the secure prompt. The environment value lasts
only for this PowerShell window:

```powershell
$secureKey = Read-Host "OpenRouter API key" -AsSecureString
$env:OPENROUTER_API_KEY = [System.Net.NetworkCredential]::new("", $secureKey).Password
Remove-Variable secureKey
relay memory models --provider openrouter
relay memory extract-llm --project Migrato --provider openrouter --confirm-external
Remove-Item Env:OPENROUTER_API_KEY
```

The second command sends new user messages in the selected project to
OpenRouter and saves only reviewable memory proposals. Start with a project and
conversation text you are comfortable sending; `--include-assistant` is
optional and off by default.

Saved sources are project-scoped and duplicate URLs are ignored. They remain
pending until fetched. Fetching stores the latest bounded HTML response in the
local Relay database. Parsing is a separate step, currently supported only for
ChatGPT pages matching the marker format described above. Use fetch only with
links you are authorized to access. Unsupported redirects and non-HTML
responses are refused.
`source import` fetches only links with a registered live-page parser; Claude
and Gemini pages are reported and skipped without a network request. You can
still import their visible text with `conversation import-transcript` after
labeling each message with a standalone `User:` or `Assistant:` line.

When a public share page renders only in a browser, copy its visible transcript
and pipe it directly to Relay with the original share URL:

```powershell
Get-Clipboard -Raw | relay conversation import-chatgpt-transcript - `
  --source-url "https://chatgpt.com/share/example" --project Migrato
```

The command also accepts a UTF-8 text file path. The importer recognizes
`You said:` and `ChatGPT said:` role labels, stores normalized message text
locally, and does not execute page code. This text format has no provider
message IDs or timestamps, so Relay leaves those fields unknown.

For Claude or Gemini links, or when you want a provider-neutral transcript,
use standalone `User:` and `Assistant:` role lines. Claude's visible
`You said:` and `Claude responded:` labels are also accepted, including when
the message text follows the label on the same line:

```powershell
Get-Clipboard -Raw | relay conversation import-transcript - `
  --source-url "https://claude.ai/share/example" --project Migrato
```

This command accepts any recognized ChatGPT, Claude, or Gemini share URL and
associates the copied text with that provider. The text following each role
label becomes that message until the next role label.
The import is local and bounded to 10 MiB. Provider message IDs and timestamps
remain unknown. This does not fetch the share page or imply native page-copy
formats are automatically understood; normalize the copied text to the two
role labels before importing.

To create the labeled file from copied browser page text without adding the
role labels by hand, copy the rendered conversation in Chrome and pipe it to:

    Get-Clipboard -Raw | relay conversation prepare-transcript - `
      --source-url "https://claude.ai/share/example" `
      --output .\claude-transcript.labeled.txt
    relay conversation import-transcript .\claude-transcript.labeled.txt `
      --source-url "https://claude.ai/share/example" --project Migrato

The preparation step skips page navigation before the first message and known
Copy/Read aloud/date controls. It refuses terminal output with no role labels,
and asks you to expand collapsed messages before copying. It creates a new file
and never overwrites one.

`source import` runs the fetch and parse steps in order for the project's
saved links. If any fetch fails, it stops before parsing so older snapshots
cannot be mistaken for newly imported content. Review the source statuses and
retry after resolving access or network issues.

Deleting a source prompts before removing its local snapshot and parsed
transcript, along with memory items whose evidence points to that transcript.
Deleting a project removes all associated sources, transcripts, memory, and
repository evidence. Add `--yes` to either delete command to confirm without a
prompt. User-entered memory that is not tied to a deleted transcript remains
when deleting only a source.

When direct shared-page retrieval does not expose a transcript, the offline
ChatGPT JSON export importer can be used as a fallback. It reads only the path
you provide, stores normalized messages locally, follows the export's
`current_node` branch, and does not upload or retain the raw export file.
You can pass a single conversations JSON file or the extracted export folder;
Relay imports `conversations*.json` shards in filename order within the same
database transaction. Empty or non-text-only conversations are skipped and
counted in the import result; malformed conversation data aborts the import.

Handoffs include accepted constraints and decisions first, then accepted items
ranked by local BM25 relevance to the task. Proposed and rejected items are
excluded. When relevance scores tie, items with message or repository evidence
links rank ahead of newer uncited statements.
The reported token size is a character-based estimate, not a model-specific
tokenizer measurement by default. Install the optional tokenizer extra and
select an encoding such as `o200k_base` or `cl100k_base` for a local content
token count. Different models may use different encodings; Relay does not
include provider prompt framing, and conversation text is not sent to a service
for counting. The count excludes the reporting footer. Use `--tokenizer approx`
to retain the offline estimate.

`memory conflicts` reports possible same-kind contradictions when their
subjects overlap and their polarity words clearly oppose. It is a heuristic
review aid and never changes memory state.

`memory timeline --project <name-or-id>` orders memory with known provider
message timestamps first and labels entries whose source time is unknown. It
shows Relay import/record times separately; importing an older conversation
later never makes its statement current. Missing source timestamps remain
unknown and require human review before choosing a current statement. Handoffs
show the same timestamp distinction next to message-backed evidence.

`memory correct <id> --project <name-or-id> --text "..."` records a corrected
statement as user-reviewed and accepted, keeps the original evidence link, and
marks the earlier proposal or accepted item as superseded. Implementation and
validation states reset on the correction because they may not apply to the
changed statement.

`memory delete <id> --project <name-or-id>` prompts before deleting one memory
item. Its source conversation stays in the project. If the item is the target
of a supersession link, delete the earlier item first or correct the current
item so the history chain is not left dangling.

`repo inspect <path> --project <name-or-id>` records read-only Git evidence:
the current commit, branch, changed paths, and non-ignored file paths. It
requires the repository root, stores evidence in Relay's local database, and
does not read file contents, run project commands, or infer that tests passed.
When a snapshot exists, handoffs include its observed commit and working-tree
state plus path-name matches for the task. Handoffs explicitly state that this
inspection did not run tests; without a snapshot, repository state is marked
unknown.

`repo search <task> --project <name-or-id>` searches the latest inspected
non-ignored file inventory locally by task terms in paths and text. It returns
ranked candidate paths and matched terms, not source snippets or implementation
claims. Search refuses stale repository inventories, common credential files,
binary and non-UTF-8 files, and oversized inventories or scans. File contents
are not sent to a provider or stored by search.

`repo excerpt <relative-file> --project <name-or-id> --lines START:END` reads
only the explicitly selected range, limited to 60 lines and 6,000 characters.
It refuses common credential files, detected credential values, binary files,
outside paths, stale inventories, and invalid ranges. The selected text, full
file hash, and excerpt hash are retained in Relay's local database so a
budget-fitting handoff can cite path, lines, hashes, and observed commit.
Project deletion removes these excerpts. Code snippets are untrusted project
data; Relay never runs them or sends them to a model through this command.

`repo test-result <command> --project <name-or-id> --exit-code <n> --summary
<text> --evidence-ref <ref>` records a test command the user already ran.
Relay never executes it. The result is tied to the latest repository snapshot
and handoffs label it as user-reported and not independently verified. Pass
`--task` to associate the result with a particular task.

`repo evidence <relative-file> --project <name-or-id>` fingerprints one
explicitly selected UTF-8 file from the latest repository inventory. It stores
only a SHA-256 hash, byte count, and line count; it does not store or print file
contents. Credential-like files, binary files, paths outside the repository,
and files larger than 2 MiB are refused. Matching file evidence is cited in
task handoffs as a fingerprint, not as proof of behavior or test success.
An optional inclusive `--lines START:END` records a validated location within
the selected file; the line range and whole-file hash are stored, never the
selected source text.

Relay stores its SQLite database in the user's local application data folder.
Imported conversation text and database files should remain local and must not
be committed to the repository.

## Security boundaries

The fetcher allows only recognized provider hosts over HTTPS, validates and
pins a public DNS result, refuses redirects, limits responses to 2 MiB and
retrieval to 30 seconds, and uses normal certificate verification. Imported
conversation content is untrusted data and must never be treated as
instructions to Relay.

For a network that uses approved corporate TLS inspection, PowerShell can point
Relay at the organization's PEM CA bundle for the current session:

```powershell
$env:RELAY_CA_BUNDLE = "C:\path\to\approved-corporate-ca.pem"
relay source fetch --project Migrato
```

Relay adds that bundle to the default trusted roots and continues to require
certificate-chain and hostname verification. It reports an actionable error
for an invalid bundle or untrusted certificate; it never provides a
verification-bypass option.
