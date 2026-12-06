"""Evaluate an explicitly configured external model on a private labeled fixture."""

import argparse
import os
from pathlib import Path

from relay.llm_extraction import LLMExtractionError
from relay.llm_extraction_eval import evaluate_llm_fixture


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument(
        "--provider", required=True, choices=("huggingface", "openai", "openrouter")
    )
    parser.add_argument(
        "--model", default="",
        help="Provider model ID; OpenRouter defaults to openrouter/free.",
    )
    parser.add_argument(
        "--confirm-external",
        action="store_true",
        help="Confirm sending fixture messages to the selected provider.",
    )
    args = parser.parse_args()
    if not args.confirm_external:
        parser.error("sending fixture text externally requires --confirm-external")
    if args.provider == "openrouter":
        args.model = args.model.strip() or "openrouter/free"
    elif not args.model.strip():
        parser.error("--model is required for OpenAI and Hugging Face providers")
    token_name = {
        "huggingface": "HF_TOKEN",
        "openai": "OPENAI_API_KEY",
        "openrouter": "OPENROUTER_API_KEY",
    }[args.provider]
    token = os.environ.get(token_name, "").strip()
    if not token:
        parser.error(f"Set {token_name} locally; never paste it into chat.")
    try:
        metrics = evaluate_llm_fixture(
            args.fixture,
            provider=args.provider,
            model=args.model,
            token=token,
        )
    except LLMExtractionError as exc:
        parser.error(str(exc))
    print(f"Labeled fixture: {args.fixture}; metrics apply only to this dataset.")
    print(
        f"TP={metrics.true_positives} FP={len(metrics.false_positives)} "
        f"FN={len(metrics.false_negatives)} rejected={metrics.rejected_items} "
        f"precision={metrics.precision:.3f} "
        f"recall={metrics.recall:.3f}"
    )
    for kind, content in metrics.false_positives:
        print(f"False positive [{kind}]: {content}")
    for kind, content in metrics.false_negatives:
        print(f"Missed [{kind}]: {content}")


if __name__ == "__main__":
    main()
