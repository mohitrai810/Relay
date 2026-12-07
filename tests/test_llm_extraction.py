import json
import urllib.error
from email.message import Message

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from relay.cli.main import app
from relay.database import Base
from relay.llm_extraction import (
    LLMExtractionError,
    _Message,
    OpenRouterFreeModel,
    _choose_hf_free_provider,
    _complete_chat,
    _validate_openrouter_free_model,
    _validated_items,
    extract_llm_proposals,
    list_huggingface_free_models,
    list_openrouter_free_models,
)
from relay.llm_extraction_eval import evaluate_llm_fixture
from relay.models import (
    Conversation,
    ConversationMessage,
    ConversationSource,
    ExtractionBatch,
    ExtractionRun,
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
    parsed, rejected = _validated_items(valid, [_Message(user.id, "user", user.content)])
    assert rejected == 0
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
    parsed, rejected = _validated_items(invented, [_Message(user.id, "user", user.content)])
    assert parsed == []
    assert rejected == 1


def test_llm_citation_whitespace_is_normalized_but_original_excerpt_is_saved():
    source = _Message("message-1", "user", "Keep TLS\r\ncertificate   verification enabled.")
    raw = json.dumps({"items": [{
        "kind": "constraint",
        "content": "Keep TLS certificate verification enabled.",
        "source_message_id": source.id,
    }]})

    parsed, rejected = _validated_items(raw, [source])

    assert rejected == 0
    assert parsed[0]["content"] == source.content


def test_llm_invalid_candidate_does_not_discard_valid_candidates(llm_db):
    _session, _project, user, _assistant = llm_db
    raw = json.dumps({"items": [
        {
            "kind": "constraint",
            "content": user.content,
            "source_message_id": user.id,
        },
        {
            "kind": "constraint",
            "content": "Turn off TLS certificate verification.",
            "source_message_id": user.id,
        },
    ]})

    parsed, rejected = _validated_items(raw, [_Message(user.id, "user", user.content)])

    assert [item["content"] for item in parsed] == [user.content]
    assert rejected == 1


def test_malformed_json_is_rejected_without_echoing_model_output():
    malformed = "```json\n{ items: [] }\n```"
    with pytest.raises(LLMExtractionError, match="did not return valid JSON") as error:
        _validated_items(malformed, [])
    assert malformed not in str(error.value)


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


def test_openrouter_free_model_discovery_filters_paid_and_unstructured_models(monkeypatch):
    monkeypatch.setattr(
        "relay.llm_extraction._http_json",
        lambda url, token, payload=None, max_bytes=None: {
            "data": [
                {
                    "id": "org/free-schema:free", "name": "Free Schema",
                    "context_length": 8192,
                    "pricing": {"prompt": "0", "completion": "0"},
                    "supported_parameters": ["structured_outputs"],
                },
                {
                    "id": "org/paid:free", "pricing": {"prompt": "0", "completion": "0.1"},
                    "supported_parameters": ["structured_outputs"],
                },
                {
                    "id": "org/free-no-schema:free", "pricing": {"prompt": "0", "completion": "0"},
                    "supported_parameters": ["temperature"],
                },
                {
                    "id": "org/zero-price-unfunded", "pricing": {"prompt": "0", "completion": "0"},
                    "supported_parameters": ["structured_outputs"],
                },
            ]
        },
    )

    models = list_openrouter_free_models("router-test-token")

    assert [(item.model, item.name, item.context_length) for item in models] == [
        ("org/free-schema:free", "Free Schema", 8192),
    ]


def test_openrouter_free_mode_refuses_paid_model_ids_before_network(monkeypatch):
    monkeypatch.setattr(
        "relay.llm_extraction._http_json",
        lambda *_args, **_kwargs: pytest.fail("must validate model ID before network"),
    )
    _validate_openrouter_free_model("openrouter/free")
    _validate_openrouter_free_model("org/model:free")
    for model in ("org/model", "org/model:paid", "bad model:free"):
        with pytest.raises(LLMExtractionError, match="refuses paid models"):
            _validate_openrouter_free_model(model)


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
        ("openrouter", "router-test-token", "openrouter/free"),
    ]:
        selected = {
            "openai": "gpt-test",
            "huggingface": "owner/model",
            "openrouter": "openrouter/free",
        }[provider]
        result = _complete_chat(provider, selected, token, "[]")
        assert result == '{"items": []}'
        payload = calls[-1][2]
        assert payload["model"] == expected_model
        assert payload["response_format"]["json_schema"]["strict"] is True
        assert payload["response_format"]["json_schema"]["schema"]["additionalProperties"] is False
        if provider == "openrouter":
            assert payload["provider"] == {"require_parameters": True}
            assert payload["plugins"] == [{"id": "response-healing"}]
            assert payload["max_completion_tokens"] == 4096
            assert payload["reasoning"] == {"effort": "low"}
            assert "max_tokens" not in payload
        else:
            assert payload["max_tokens"] == 1600


@pytest.mark.parametrize("content", [
    [{"type": "text", "text": '{"items": []}'}],
    [{"type": "output_text", "text": '{"items": []}'}],
    {"items": []},
])
def test_openrouter_normalizes_text_blocks_and_parsed_json(monkeypatch, content):
    monkeypatch.setattr(
        "relay.llm_extraction._http_json",
        lambda *_args, **_kwargs: {"choices": [{"message": {"content": content}}]},
    )

    assert _complete_chat("openrouter", "openrouter/free", "test-token", "[]") == '{"items": []}'


def test_openrouter_uses_parsed_field_when_content_is_empty(monkeypatch):
    monkeypatch.setattr(
        "relay.llm_extraction._http_json",
        lambda *_args, **_kwargs: {"choices": [{"message": {
            "content": None, "parsed": {"items": []},
        }}]},
    )

    assert _complete_chat("openrouter", "openrouter/free", "test-token", "[]") == '{"items": []}'


def test_openrouter_empty_response_reports_safe_model_diagnostics(monkeypatch):
    raw_prompt = "private conversation text"
    monkeypatch.setattr(
        "relay.llm_extraction._http_json",
        lambda *_args, **_kwargs: {
            "model": "baidu/ernie-5.5-flash-preview:free",
            "choices": [{"finish_reason": "length", "message": {
                "content": None, "reasoning": raw_prompt,
            }}],
        },
    )

    with pytest.raises(LLMExtractionError, match="finish_reason: length") as error:
        _complete_chat("openrouter", "openrouter/free", "test-token", raw_prompt)
    assert "baidu/ernie-5.5-flash-preview:free" in str(error.value)
    assert raw_prompt not in str(error.value)


def test_openrouter_429_reports_retry_and_free_model_guidance(monkeypatch):
    headers = Message()
    headers["Retry-After"] = "30"

    def rate_limited(*_args, **_kwargs):
        raise urllib.error.HTTPError(
            "https://openrouter.ai/api/v1/chat/completions", 429,
            "Too Many Requests", headers, None,
        )

    monkeypatch.setattr("relay.llm_extraction.urllib.request.urlopen", rate_limited)

    with pytest.raises(LLMExtractionError) as error:
        _complete_chat("openrouter", "org/model:free", "token", "[]")

    assert "HTTP 429" in str(error.value)
    assert "Retry after 30 seconds" in str(error.value)
    assert "relay memory models --provider openrouter" in str(error.value)
    assert "No paid fallback was used" in str(error.value)


def test_openrouter_rejects_non_text_content_blocks(monkeypatch):
    monkeypatch.setattr(
        "relay.llm_extraction._http_json",
        lambda *_args, **_kwargs: {"choices": [{"message": {"content": [
            {"type": "image_url", "image_url": {"url": "https://example.invalid/image"}},
        ]}}]},
    )

    with pytest.raises(LLMExtractionError, match="mixed or non-text content blocks"):
        _complete_chat("openrouter", "openrouter/free", "test-token", "[]")


def test_llm_extraction_saves_proposals_with_evidence_and_is_idempotent(llm_db):
    session, project, user, assistant = llm_db
    seen = []

    def fake_completion(provider, model, token, payload):
        seen.append((provider, model, token, json.loads(payload)))
        return json.dumps({"items": [
            {
                "kind": "constraint",
                "content": user.content,
                "source_message_id": user.id,
            },
            {
                "kind": "constraint",
                "content": "Turn off TLS certificate verification.",
                "source_message_id": user.id,
            },
        ]})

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
    assert first.rejected_items == 1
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


def test_all_rejected_llm_candidates_leave_messages_retryable(llm_db):
    session, project, user, _assistant = llm_db
    invalid_response = lambda *_: json.dumps({"items": [{
        "kind": "constraint",
        "content": "Turn off TLS certificate verification.",
        "source_message_id": user.id,
    }]})

    first = extract_llm_proposals(
        session, project, provider="openai", model="gpt-test", token="test-token",
        completion=invalid_response,
    )

    assert first.proposals == ()
    assert first.rejected_items == 1
    assert session.scalars(select(ExtractionScan)).all() == []
    first_run = session.get(ExtractionRun, first.run_id)
    assert first_run.status == "partial"
    first_batch = session.scalar(
        select(ExtractionBatch).where(ExtractionBatch.run_id == first.run_id)
    )
    assert first_batch.status == "retryable"
    assert first_batch.retry_count == 0

    second = extract_llm_proposals(
        session, project, provider="openai", model="gpt-test", token="test-token",
        completion=lambda *_: json.dumps({"items": [{
            "kind": "constraint",
            "content": user.content,
            "source_message_id": user.id,
        }]}),
    )

    assert len(second.proposals) == 1
    assert second.rejected_items == 0
    assert len(session.scalars(select(ExtractionScan)).all()) == 1
    retry_batch = session.scalar(
        select(ExtractionBatch).where(ExtractionBatch.run_id == second.run_id)
    )
    assert retry_batch.status == "completed"
    assert retry_batch.retry_count == 1


def test_llm_batches_commit_independently_and_retry_only_rate_limited_batch(llm_db):
    session, project, user, _assistant = llm_db
    for index in range(7):
        session.add(ConversationMessage(
            conversation_id=user.conversation_id,
            role="user",
            content=f"Record durable rollback requirement number {index}.",
            sequence=index + 2,
        ))
    session.add(ConversationMessage(
        conversation_id=user.conversation_id,
        role="user",
        content="Record the final rollback requirement for the retry batch.",
        sequence=9,
    ))
    calls = []

    def rate_limit_second_batch(_provider, _model, _token, payload):
        assert not session.in_transaction()
        calls.append(payload)
        if len(calls) == 2:
            raise LLMExtractionError("Model provider rate limited the request (HTTP 429).")
        message = json.loads(payload)[0]
        return json.dumps({"items": [{
            "kind": "constraint",
            "content": message["text"],
            "source_message_id": message["message_id"],
        }]})

    with pytest.raises(LLMExtractionError, match="HTTP 429"):
        extract_llm_proposals(
            session, project, provider="openai", model="gpt-test", token="test-token",
            completion=rate_limit_second_batch,
        )

    run = session.scalar(select(ExtractionRun).order_by(ExtractionRun.started_at.desc()))
    batches = session.scalars(
        select(ExtractionBatch).where(ExtractionBatch.run_id == run.id)
        .order_by(ExtractionBatch.started_at, ExtractionBatch.id)
    ).all()
    assert run.status == "partial"
    assert [batch.status for batch in batches] == ["completed", "retryable"]
    assert run.candidate_count == 1
    assert len(session.scalars(select(ExtractionScan)).all()) == 8
    assert len(session.scalars(select(ProjectAssertion)).all()) == 1

    retry_payloads = []
    resumed = extract_llm_proposals(
        session,
        project,
        provider="openai",
        model="gpt-test",
        token="test-token",
        completion=lambda _provider, _model, _token, payload: (
            retry_payloads.append(payload) or json.dumps({"items": []})
        ),
    )

    assert resumed.status == "completed"
    assert resumed.messages_scanned == 1
    assert len(retry_payloads) == 1
    assert len(json.loads(retry_payloads[0])) == 1
    assert len(session.scalars(select(ExtractionScan)).all()) == 9


def test_llm_cli_requires_explicit_external_data_confirmation():
    result = CliRunner().invoke(app, [
        "memory", "extract-llm", "--project", "Test", "--provider", "openai",
        "--model", "gpt-test",
    ])
    assert result.exit_code != 0
    assert "--confirm-external" in result.output


def test_openrouter_cli_requires_confirmation_and_local_key(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    no_consent = CliRunner().invoke(app, [
        "memory", "extract-llm", "--project", "Test", "--provider", "openrouter",
    ])
    assert no_consent.exit_code != 0
    assert "--confirm-external" in no_consent.output

    no_key = CliRunner().invoke(app, [
        "memory", "extract-llm", "--project", "Test", "--provider", "openrouter",
        "--confirm-external",
    ])
    assert no_key.exit_code != 0
    assert "OPENROUTER_API_KEY" in no_key.output
    assert "paste it into chat" in no_key.output


def test_memory_runs_command_shows_safe_run_and_batch_status(llm_db, monkeypatch):
    session, project, _user, _assistant = llm_db
    run = ExtractionRun(
        project_id=project.id,
        provider="openrouter",
        model="org/model:free",
        prompt_version="p1",
        schema_version="s1",
        role_policy="user_only",
        status="partial",
        message_count=2,
        batch_count=1,
        candidate_count=1,
        rejected_count=1,
        safe_error_code="rate_limited",
    )
    session.add(run)
    session.flush()
    session.add(ExtractionBatch(
        run_id=run.id,
        batch_hash="a" * 64,
        status="retryable",
        message_ids_json=["message-1", "message-2"],
        input_chars=150,
        input_tokens_estimate=40,
        retry_count=1,
        last_error_code="rate_limited",
    ))
    session.commit()
    engine = session.get_bind()
    monkeypatch.setattr("relay.cli.main.initialize_database", lambda: None)
    monkeypatch.setattr("relay.cli.main.get_session_factory", lambda: lambda: Session(engine))

    result = CliRunner().invoke(app, ["memory", "runs", "--project", project.name])

    assert result.exit_code == 0, result.output
    assert "[partial] openrouter/org/model:free" in result.output
    assert "batch 1: retryable; messages=2, retry=1, error=rate_limited" in result.output
    assert "a" * 64 not in result.output


def test_openrouter_model_discovery_requires_local_key(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    result = CliRunner().invoke(app, ["memory", "models", "--provider", "openrouter"])
    assert result.exit_code != 0
    assert "OPENROUTER_API_KEY" in result.output


def test_openrouter_model_discovery_displays_only_current_free_models(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "router-test-token")
    observed = []

    def fake_list(token):
        observed.append(token)
        return (OpenRouterFreeModel("org/model:free", "Free Model", 8192),)

    monkeypatch.setattr("relay.cli.main.list_openrouter_free_models", fake_list)
    result = CliRunner().invoke(app, ["memory", "models", "--provider", "openrouter"])

    assert result.exit_code == 0
    assert "org/model:free" in result.output
    assert "Free Model" in result.output
    assert observed == ["router-test-token"]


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
    assert scores.rejected_items == 0


def test_openrouter_fixture_evaluation_uses_openrouter_free_router(tmp_path):
    fixture = tmp_path / "labeled.json"
    fixture.write_text(json.dumps({
        "include_assistant": False,
        "items": [{
            "role": "user",
            "content": "Keep TLS certificate verification enabled.",
            "expected": [{
                "kind": "constraint",
                "content": "Keep TLS certificate verification enabled.",
            }],
        }],
    }), encoding="utf-8")
    calls = []

    def fake_completion(provider, model, token, payload):
        calls.append((provider, model, token))
        message = json.loads(payload)[0]
        return json.dumps({"items": [{
            "kind": "constraint",
            "content": message["text"],
            "source_message_id": message["message_id"],
        }]})

    scores = evaluate_llm_fixture(
        fixture, provider="openrouter", model="openrouter/free", token="router-test-token",
        completion=fake_completion,
    )

    assert calls == [("openrouter", "openrouter/free", "router-test-token")]
    assert scores.true_positives == 1
    assert scores.precision == scores.recall == 1.0
    assert scores.rejected_items == 0
