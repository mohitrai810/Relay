from tools.evaluate_handoff import evaluate_fixture


def test_synthetic_handoff_retains_required_state_within_4000_token_budget():
    metrics = evaluate_fixture()

    assert metrics.true_positives == 4
    assert metrics.false_positives == 0
    assert metrics.false_negatives == 0
    assert metrics.precision == 1.0
    assert metrics.recall == 1.0
    assert metrics.within_budget is True
