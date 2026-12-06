import json
from pathlib import Path

import pytest

from tools.evaluate_comparison import _emitted_evidence_references, evaluate_comparison, main


FIXTURE = Path(__file__).parent / "fixtures" / "comparison_eval_synthetic.json"


def test_synthetic_comparison_measures_same_labeled_task_and_budget():
    results = evaluate_comparison(FIXTURE)
    baseline = results["baseline"]
    relay = results["relay"]

    assert baseline.required_found == 1
    assert relay.required_found == 2
    assert baseline.unsupported_claims_present == 1
    assert relay.unsupported_claims_present == 0
    assert baseline.evidence_validity == 0.5
    assert relay.evidence_validity == 1.0
    assert baseline.budget_tokens == relay.budget_tokens == 4000
    assert baseline.within_budget is True
    assert relay.within_budget is True
    assert baseline.continuation_rating is None


def test_comparison_rejects_missing_baseline_or_relay(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text(
        json.dumps({"task": "sample", "outputs": {"relay": {"text": "x"}}}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="baseline and relay"):
        evaluate_comparison(path)


def test_evidence_parser_reads_relay_handoff_labels_and_markers():
    text = r"""Implementation evidence: src/relay/fetcher.py:24-38.
Validation evidence: pytest -q tests/test\_fetcher\_tls\_integration.py (local test CA).
Other source: [[evidence:README.md]]
"""

    assert _emitted_evidence_references(text) == (
        "README.md",
        "src/relay/fetcher.py:24-38",
        "pytest -q tests/test_fetcher_tls_integration.py (local test CA)",
    )


def test_comparison_cli_has_help(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["evaluate_comparison", "--help"])

    with pytest.raises(SystemExit) as error:
        main()

    assert error.value.code == 0
    assert "labeled fixture JSON file" in capsys.readouterr().out
