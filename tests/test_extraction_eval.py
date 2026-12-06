import json

import pytest

from tools.evaluate_extraction import evaluate_fixture


def test_synthetic_extraction_evaluation_baseline():
    metrics = evaluate_fixture()

    assert metrics.true_positives == 8
    assert metrics.false_positives == ()
    assert metrics.false_negatives == ()
    assert metrics.precision == 1.0
    assert metrics.recall == 1.0


def test_labeled_user_only_fixture_excludes_assistant_suggestions(tmp_path):
    path = tmp_path / "user_only.json"
    path.write_text(
        json.dumps(
            {
                "include_assistant": False,
                "items": [
                    {
                        "role": "user",
                        "content": "The request returned CERTIFICATE_VERIFY_FAILED.",
                        "expected": [
                            {
                                "kind": "failure",
                                "content": "The request returned CERTIFICATE_VERIFY_FAILED.",
                            }
                        ],
                    },
                    {
                        "role": "assistant",
                        "content": "We decided to replace the HTTP client.",
                        "expected": [],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    metrics = evaluate_fixture(path)

    assert metrics.true_positives == 1
    assert metrics.false_positives == ()
    assert metrics.false_negatives == ()


def test_labeled_fixture_requires_boolean_assistant_policy(tmp_path):
    path = tmp_path / "invalid_policy.json"
    path.write_text(
        json.dumps(
            {
                "include_assistant": "false",
                "items": [
                    {"role": "user", "content": "No candidate here.", "expected": []}
                ],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="include_assistant must be true or false"):
        evaluate_fixture(path)
