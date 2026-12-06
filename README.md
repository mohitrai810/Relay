# Relay

Relay is a local-first project continuity tool. It is being built to maintain
evidence-backed project state from conversations and compile task-specific
handoffs for a fresh AI session.

## Current state

The repository is at the early CLI foundation stage. It can create and list
local projects, and it recognizes a limited set of HTTPS ChatGPT, Claude, and
Gemini share-link shapes. Recognition checks only the URL's scheme, host, port,
and path; it does not fetch the link or confirm that the conversation is
publicly available. Provider URL patterns are preliminary and may change.

The first ChatGPT parser and `relay source parse` command are implemented for
server-rendered HTML containing explicit `data-message-author-role` nodes.
They have been exercised against a synthetic offline fixture; compatibility
with a real current provider share page is not yet confirmed. Claude and
Gemini parsers, automated extraction, and handoff generation are still future
work. The `memory` commands support explicit user statements and
evidence-backed proposals with a human review step. `memory extract` uses
conservative sentence patterns on normalized messages and never auto-accepts
results; it is not an LLM extractor.

## Development setup

Python 3.11 or newer is required.

```powershell
python -m pip install -e ".[dev]"
relay --help
```

## CLI

```powershell
relay project create Migrato
relay project list
relay source detect "https://chatgpt.com/share/example"
relay source add "https://chatgpt.com/share/example" --project Migrato
relay source list --project Migrato
relay source fetch --project Migrato
relay source parse --project Migrato
relay conversation import-chatgpt-json C:\path\to\conversations.json --project Migrato
relay conversation list --project Migrato
relay conversation show <conversation-id> --project Migrato
relay memory add --project Migrato --kind constraint --text "Keep rollback available"
relay memory extract --project Migrato
relay memory list --project Migrato
relay memory supersede <OLD-ID> --with <NEW-ACCEPTED-ID> --project Migrato
relay memory conflicts --project Migrato
relay repo inspect . --project Migrato
relay handoff --project Migrato --task "Implement rollback" --budget 4000 --output HANDOFF.md
```

Saved sources are project-scoped and duplicate URLs are ignored. They remain
pending until fetched. Fetching stores the latest bounded HTML response in the
local Relay database. Parsing is a separate step, currently supported only for
ChatGPT pages matching the marker format described above. Use fetch only with
links you are authorized to access. Unsupported redirects and non-HTML
responses are refused.

When direct shared-page retrieval does not expose a transcript, the offline
ChatGPT JSON export importer can be used as a fallback. It reads only the path
you provide, stores normalized messages locally, follows the export's
`current_node` branch, and does not upload or retain the raw export file.

Handoffs include accepted constraints and decisions first, then accepted items
with keyword overlap to the task. Proposed and rejected items are excluded.
The reported token size is a character-based estimate, not a model-specific
tokenizer measurement.

`memory conflicts` reports possible same-kind contradictions when their
subjects overlap and their polarity words clearly oppose. It is a heuristic
review aid and never changes memory state.

`repo inspect <path> --project <name-or-id>` records read-only Git evidence:
the current commit, branch, changed paths, and non-ignored file paths. It
requires the repository root, stores evidence in Relay's local database, and
does not read file contents, run project commands, or infer that tests passed.
When a snapshot exists, handoffs include its observed commit and working-tree
state plus path-name matches for the task. Handoffs explicitly state that this
inspection did not run tests; without a snapshot, repository state is marked
unknown.

Relay stores its SQLite database in the user's local application data folder.
Imported conversation text and database files should remain local and must not
be committed to the repository.

## Security boundaries

The fetcher allows only recognized provider hosts over HTTPS, validates and
pins a public DNS result, refuses redirects, limits responses to 2 MiB and
retrieval to 30 seconds, and uses normal certificate verification. Imported
conversation content is untrusted data and must never be treated as
instructions to Relay.
