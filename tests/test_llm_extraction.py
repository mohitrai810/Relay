import json

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from relay.cli.main import app
from relay.database import Base
from relay.llm_extraction import (
    LLMExtractionError,
    _Message,
    _choose_hf_free_provider,
    _complete_chat,
    _validated_items,
    extract_llm_proposals,
    list_huggingface_free_models,
)
from relay.llm_extraction_eval import evaluate_llm_fixture
from relay.models import (
    Conversation,
    ConversationMessage,
    ConversationSource,
    ExtractionScan,
    Project,
    ProjectAssertion,
)


@pytest.fixture
def llm_db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        project = Project(name="LLM extraction test")
        session.add(project)
        session.flush()
        source = ConversationSource(
            project_id=project.id,
            platform="chatgpt",
            source_url="https://chatgpt.com/share/synthetic-llm-test",
        )
        session.add(source)
        session.flush()
        conversation = Conversation(source_id=source.id, content_hash="f" * 64)
        session.add(conversation)
        session.flush()
        user = ConversationMessage(
            conversation_id=conversation.id,
            role="user",
            content="Keep TLS certificate verification enabled.",
            sequence=0,
        )
        assistant = ConversationMessage(
            conversation_id=conversation.id,
            role="assistant",
            content="We will use a bounded request timeout.",
            sequence=1,
        )
        session.add_all([user, assistant])
        session.flush()
        yield session, project, user, assistant
        session.rollback()
    engine.dispose()


def test_llm_candidates_must_quote_a_known_message_exactly(llm_db):
    _session, _project, user, _assistant = llm_db
    valid = json.dumps({"items": [{
        "kind": "constraint",
        "content": "Keep TLS certificate verification enabled.",
        "source_message_id": user.id,
    }]})
    parsed = _validated_items(valid, [_Message(user.id, "user", user.content)])
    assert parsed == [{
        "kind": "constraint",
        "content": user.content,
        "source_message_id": user.id,
    }]

    invented = json.dumps({"items": [{
        "kind": "constraint",
        "content": "Turn off TLS certificate verification.",
        "source_message_id": user.id,
    }]})
    with pytest.raises(LLMExtractionError, match="exact source excerpt"):
        _validated_items(invented, [_Message(user.id, "user", user.content)])


def test_huggingface_free_mode_requires_live_zero_price_structured_provider(monkeypatch):
    monkeypatch.setattr(
        "relay.llm_extraction._http_json",
        lambda url, token, payload=None: {
            "providers": [
                {"provider": "paid-provider", "status": "live", "is_free": False,
                 "supports_structured_output": True},
                {"provider": "free-provider", "status": "live", "is_free": True,
                 "supports_structured_output": True},
                {"provider": "text-only", "status": "live", "is_free": True,
                 "supports_structured_output": False},
            ]
        },
    )
    assert _choose_hf_free_provider("owner/model", "hf-test-token") == "free-provider"

    monkeypatch.setattr(
        "relay.llm_extraction._http_json",
        lambda url, token, payload=None: {
            "providers": [{"provider": "paid", "status": "live", "is_free": False,
                           "supports_structured_output": True}]
        },
    )
    with pytest.raises(LLMExtractionError, match="will not fall back to a paid provider"):
        _choose_hf_free_provider("owner/model", "hf-test-token")


def test_huggingface_rejects_invalid_model_id_before_network(monkeypatch):
    monkeypatch.setattr(
        "relay.llm_extraction._http_json",
        lambda *_args, **_kwargs: pytest.fail("network metadata call should not happen"),
    )
    with pytest.raises(LLMExtractionError, match="owner/model"):
        _choose_hf_free_provider("model-without-owner", "hf-test-token")


def test_huggingface_model_discovery_filters_paid_and_non_structured_providers(monkeypatch):
    monkeypatch.setattr(
        "relay.llm_extraction._http_json",
        lambda url, token, payload=None, max_bytes=None: {
            "data": [
                {
                    "id": "owner/z-model",
                    "providers": [{"provider": "paid", "status": "live", "is_free": False,
                                   "supports_structured_output": True}],
                },
                {
                    "id": "owner/a-model",
                    "providers": [
                        {"provider": "free-b", "status": "live", "is_free": True,
                         "supports_structured_output": True},
                        {"provider": "free-a", "status": "live", "is_free": True,
                         "supports_structured_output": True},
                        {"provider": "plain-only", "status": "live", "is_free": True,
                         "supports_structured_output": False},
                    ],
                },
            ]
        },
    )
    models = list_huggingface_free_models("hf-test-token")
    assert [(item.model, item.providers) for item in models] == [
        ("owner/a-model", ("free-a", "free-b")),
    ]


def test_openai_and_huggingface_requests_use_strict_json_schema(monkeypatch):
    calls = []

    def fake_http_json(url, *, token, payload=None):
        calls.append((url, token, payload))
        if url.endswith("/models/owner/model"):
            return {"providers": [{
                "provider": "free-provider", "status": "live", "is_free": True,
                "supports_structured_output": True,
            }]}
        return {"choices": [{"message": {"content": '{"items": []}'}}]}

    monkeypatch.setattr("relay.llm_extraction._http_json", fake_http_json)
    for provider, token, expected_model in [
        ("openai", "openai-test-token", "gpt-test"),
        ("huggingface", "hf-test-token", "owner/model:free-provider"),
    ]:
        result = _complete_chat(provider, "gpt-test" if provider == "openai" else "owner/model", token, "[]")
        assert result == '{"items": []}'
        payload = calls[-1][2]
        assert payload["model"] == expected_model
        assert payload["response_format"]["json_schema"]["strict"] is True
        assert payload["response_format"]["json_schema"]["schema"]["additionalProperties"] is False


def test_llm_extraction_saves_proposals_with_evidence_and_is_idempotent(llm_db):
    session, project, user, assistant = llm_db
    seen = []

    def fake_completion(provider, model, token, payload):
        seen.append((provider, model, token, json.loads(payload)))
        return json.dumps({"items": [{
            "kind": "constraint",
            "content": user.content,
            "source_message_id": user.id,
        }]})

    first = extract_llm_proposals(
        session,
        project,
        provider="openai",
        model="gpt-test",
        token="test-token",
        completion=fake_completion,
    )
    assert len(first.proposals) == 1
    assert first.messages_scanned == 1
    assert first.proposals[0].status == "proposed"
    assert first.proposals[0].user_confirmed is False
    assert first.proposals[0].evidence_message_id == user.id
    assert seen[0][0:3] == ("openai", "gpt-test", "test-token")
    assert len(session.scalars(select(ExtractionScan)).all()) == 1
    assert session.get(ConversationMessage, assistant.id) is not None

    second = extract_llm_proposals(
        session,
        project,
        provider="openai",
        model="gpt-test",
        token="test-token",
        completion=lambda *_: pytest.fail("already-scanned messages must not be resent"),
    )
    assert second.messages_scanned == 0
    assert second.proposals == ()
    assert len(session.scalars(select(ProjectAssertion)).all()) == 1


def test_llm_cli_requires_explicit_external_data_confirmation():
    result = CliRunner().invoke(app, [
        "memory", "extract-llm", "--project", "Test", "--provider", "openai",
        "--model", "gpt-test",
    ])
    assert result.exit_code != 0
    assert "--confirm-external" in result.output


def test_llm_evaluator_scores_mocked_provider_output(tmp_path):
    fixture = tmp_path / "labeled.json"
    fixture.write_text(json.dumps({
        "include_assistant": False,
        "items": [
            {
                "role": "user",
                "content": "Keep TLS certificate verification enabled.",
                "expected": [{
                    "kind": "constraint",
                    "content": "Keep TLS certificate verification enabled.",
                }],
            },
            {"role": "assistant", "content": "Keep retries bounded.", "expected": []},
        ],
    }), encoding="utf-8")

    def fake_completion(provider, model, token, payload):
        message = json.loads(payload)[0]
        return json.dumps({"items": [{
            "kind": "constraint",
            "content": message["text"],
            "source_message_id": message["message_id"],
        }]})

    scores = evaluate_llm_fixture(
        fixture,
        provider="huggingface",
        model="owner/model",
        token="test-token",
        completion=fake_completion,
    )
    assert scores.true_positives == 1
    assert scores.false_positives == ()
    assert scores.false_negatives == ()
    assert scores.precision == scores.recall == 1.0
