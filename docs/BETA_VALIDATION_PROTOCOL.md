# Relay beta validation protocol

## Purpose

Test whether Relay's reviewed project state helps a fresh AI session continue a
real engineering task better than a conventional summary at the same context
budget. This is an experiment, not a claim that Relay is already better.

## Participants and privacy

- Recruit 5–10 developers who use AI assistants on projects lasting multiple
  sessions. Do not send invitations without the user's explicit instruction.
- Let each participant choose a synthetic project or a private project they
  are authorized to share locally. Never put conversation transcripts,
  participant names, ratings tied to identities, or databases in the repo.
- For any configured external model, identify the provider and obtain explicit
  consent before sending text.
- A participant can stop at any time; delete their local study artifacts on
  request.

## Per-participant procedure

1. Select a task with at least three prior conversations and a manually
   checkable expected state. Redact secrets and unrelated personal content
   before creating any local fixture.
2. Manually label critical constraints/decisions, superseded items, prior
   failures, expected evidence references, and unsupported completion claims.
3. Create a conventional summary and a Relay handoff for the same task and
   4,000-token content budget. Record the selected tokenizer or estimate mode.
4. Generate a blinded packet with `tools.prepare_study`; give the reviewer only
   the blind packet. Keep its answer key separate until ratings are complete.
5. Give each blinded output to a fresh, isolated assistant session with the
   same model, tools, task, and budget. Record the task outcome as completed,
   partial, blocked, or failed, with a short evidence/failure note. Do not let
   either session see the other output or source labels.
6. Ask a reviewer unfamiliar with the source to rate A and B from 1 (poor) to
   5 (excellent) for usefulness. The blind packet provides fields for missing
   critical state, misleading completion claims, unclear evidence, and
   redundant clarification questions; retain those notes when ratings are
   merged back into the local fixture.
7. Independently score decision/constraint recall, false completion claims,
   evidence validity, stale-state leakage, content token count and task
   continuation quality. Preserve per-case results; aggregate only after
   checking all labels.

## Success criteria to evaluate

The brief's targets are hypotheses, not current results:

- At least 95% recall of manually labeled critical constraints and decisions
  within the 4,000-token content budget.
- No unsupported “verified” or “tests passed” claims.
- Every emitted evidence reference resolves to its source or is clearly marked
  as a user-provided reference Relay did not verify.
- Report paired ratings, task outcomes, failures and sample size; do not infer
  broad market demand from 5–10 participants.

## Files and commands

Keep private study files outside the repository, for example under
`%LOCALAPPDATA%\Relay\studies\beta\`.

```powershell
python -m tools.prepare_study --template "$env:LOCALAPPDATA\Relay\studies\beta\case-01.json" --task "<participant task>" --budget 4000
python -m tools.prepare_study --fixture "$env:LOCALAPPDATA\Relay\studies\beta\case-01.json" --output-dir "$env:LOCALAPPDATA\Relay\studies\beta\review-01" --seed 17
```

After both blind ratings are filled, merge them into a new local fixture:

```powershell
python -m tools.prepare_study --merge-ratings `
  --packet "$env:LOCALAPPDATA\Relay\studies\beta\review-01\case-01_blind.json" `
  --key "$env:LOCALAPPDATA\Relay\studies\beta\review-01\case-01_answer_key.json" `
  --source-fixture "$env:LOCALAPPDATA\Relay\studies\beta\case-01.json" `
  --output "$env:LOCALAPPDATA\Relay\studies\beta\case-01_rated.json"
```

Run the comparison evaluator over the local beta directory after collecting
multiple completed cases. It reports the sample count, paired recall delta,
paired rating delta, and Relay rating wins/ties/losses alongside per-system
metrics. It also reports each system's task outcome counts and how often Relay
alone, baseline alone, both, or neither completed the task. A pair counts as
rated only when the same case has both blind ratings or both task outcomes;
unrated cases are still included in content metrics. Keep the key and raw
history separate from reviewer packets. Do not publish participant data in
issues or pull requests.

## What remains external

The protocol and local tooling are prepared, but the study is not complete
until developers volunteer, consent to a workflow, and provide ratings. The
repository contains no beta participant data or human-rated real-history
results.
