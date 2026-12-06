# Relay competitive research snapshot

**Date:** 6 December 2026  
**Evidence level:** public repository documentation review. No competitor was
installed or run for this snapshot. Feature descriptions below are claims from
each project's published materials, not independently verified behavior.

## What the comparison says

Continuity and cross-agent memory are active categories, so Relay should not
claim that local storage, handoffs, MCP, conversation import, or Git context are
unique. The clearer product question is whether reviewed, evidence-linked
project state produces a more trustworthy task handoff than a general memory
store or plain summary at the same context budget. That claim needs a
same-project user study.

## Published workflow comparison

| Product | Published first-use path and inputs | Published retrieval or output | Trust and provenance signals | Open question for hands-on validation |
| --- | --- | --- | --- | --- |
| [FlowState](https://github.com/dialectforge/FlowState) | Install a local MCP server using `uvx` or connect a client; users ask the agent to read and write project memory. | A startup brief, todos, decisions, problems, lessons and search through MCP. | README describes local SQLite, user review for suggestions, hard rules and attributed writes. | How much setup is needed for the user's chosen clients, and how well does its brief preserve task-specific evidence at a fixed budget? |
| [Vault](https://github.com/rhkrohan/vault) | Clone, create a Python environment, install requirements, then ingest Claude Code JSONL, ChatGPT export or Markdown. Synthetic data can run offline. | Scoped `ask` results and four MCP tools, backed by SQLite/FTS5 and a budget packer. | README describes hard project scopes, supersession, injection logs and a deterministic offline provider. It says ChatGPT and Claude web chats use exports rather than account scraping. | Does the offline rule-based path capture useful state on messy real conversations? How clear is the hosted versus local data boundary in setup? |
| [Handoff Memory](https://github.com/yuangyong/handoff-memory) | Install with `uv` or `pipx`; optionally add global save/resume skills, then initialize or save a project. | Versioned Markdown/JSON handoffs and drift-aware resume output. | README describes local files, no model or cloud requirement by default, read-only recovery and secret-pattern checks. | How much discipline is required to save useful handoffs, and how do they compare with maintained conversation-derived project state? |
| [ChatMem](https://github.com/Rimagination/ChatMem) | Download the desktop app; choose a local history source and project, then configure agent integrations. | Browse/search/reopen histories, low-token recall, checkpoints, handoffs and MCP access. | README describes recoverable deleted conversations and separation between startup rules, wiki context, checkpoints and handoffs. | Which local histories are detected reliably on Windows, and can a new agent retrieve the exact decision and source quickly? |
| [ArcRift](https://github.com/Eshaan-Nair/ArcRift) | Published positioning centers on browser capture plus a native MCP server and desktop setup. | Shared memory from browser conversations to coding agents, using a local SQLite knowledge graph. | Repository describes a local-first SQLite graph; this review did not inspect isolation tests or run its capture flow. | What controls govern capture scope, deletion and cross-project isolation? How often does browser capture need repair as provider UIs change? |

## Product implications for Relay

1. Keep provenance and state distinctions visible in every handoff: user-
   confirmed constraint, proposed extraction, repository fingerprint, and
   validation evidence must remain distinguishable.
2. Make manual transcript import easy and honest when a public share page does
   not expose transcript content. A share URL alone is not an API guarantee.
3. Keep task retrieval and output budgets measurable. BM25 and tokenizer
   support exist, but broader real-project evaluation is needed.
4. Explain the local storage boundary and the exact point at which an optional
   model provider receives text. LLM extraction is opt-in, requires explicit
   send confirmation, and stores results as reviewable proposals.
5. Treat competitor onboarding and output quality as questions to test, not
   conclusions from README claims or repository popularity.

## Hands-on teardown protocol

Run the same test with each available product and Relay. Record product
version/commit, OS, install time, setup actions, source inputs, network calls,
and any unavailable step. Do not upload private conversations to a hosted
service; use the same synthetic fixture unless a participant explicitly
authorizes a private local-only run.

**Shared project fixture:** a multi-conversation project with one accepted
constraint, one changed decision with its superseded value, one prior failure,
one proposed but unreviewed claim, two file references with different evidence
quality, and one task-specific next step.

**Shared task:** “Implement rollback safety without repeating the failed
approach.” Give each product the same history and a 4,000-token context budget.
Ask a fresh session to identify the current decision, preserve the constraint,
avoid the failed approach, cite evidence, and state what is unknown.

**Record:** required-item recall, unsupported completion claims, evidence
resolution, stale-state leakage, output token count, setup time, clarification
questions, and a blinded 1–5 usefulness rating. Keep participant data outside
Git and report sample size with every aggregate.

## Sources

- FlowState: <https://github.com/dialectforge/FlowState>
- Vault: <https://github.com/rhkrohan/vault>
- Handoff Memory: <https://github.com/yuangyong/handoff-memory/blob/main/README.en.md>
- ChatMem: <https://github.com/Rimagination/ChatMem>
- ArcRift: <https://github.com/Eshaan-Nair/ArcRift>
