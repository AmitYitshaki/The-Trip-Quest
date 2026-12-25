from unittest.mock import Mock

import pytest
from botocore.exceptions import ClientError, ProfileNotFound, ReadTimeoutError

from check_bedrock import Greeting
from trip_quest import llm
from trip_quest.config import Settings
from trip_quest.models import AgentDecision, BudgetBreakdown, CostSummary, DayPlan, FeasiblePlan, TravelModel


class MapReply(TravelModel):
    data: dict[str, int]


@pytest.fixture
def mocked_runtime(monkeypatch):
    runtime = Mock()
    monkeypatch.setattr(llm.boto3, "client", lambda *args, **kwargs: runtime)
    return llm.LLMClient(Settings("eu-north-1", "mock-model")), runtime


def response(text, *, reason="end_turn", input_tokens=10, output_tokens=5):
    return {
        "output": {"message": {"content": [{"text": text}]}},
        "stopReason": reason,
        "usage": {"inputTokens": input_tokens, "outputTokens": output_tokens, "totalTokens": input_tokens + output_tokens},
        "ResponseMetadata": {"RetryAttempts": 0},
    }


def aws_error(code, message):
    return ClientError({"Error": {"Code": code, "Message": message}}, "Converse")


@pytest.mark.parametrize("model, native", [
    (Greeting, True),
    (AgentDecision[DayPlan], True),
    (AgentDecision[FeasiblePlan], False),
    (AgentDecision[BudgetBreakdown], False),
    (AgentDecision[CostSummary], False),
])
def test_schema_preflight(model, native):
    assert (llm.bedrock_json_schema(model.model_json_schema()) is not None) == native


def test_schema_preflight_rejects_recursive_and_unsupported_schemas():
    node = {"type": "object", "properties": {"next": {"$ref": "#/$defs/Node"}}, "additionalProperties": False}
    assert llm.bedrock_json_schema({"$ref": "#/$defs/Node", "$defs": {"Node": node}}) is None
    assert llm.bedrock_json_schema({"$ref": "https://example.com/schema"}) is None
    assert llm.bedrock_json_schema({"type": "string", "pattern": "(?=foo)"}) is None
    assert llm.bedrock_json_schema({"type": "object", "properties": {"field": {"type": "string"}}}) is None


def test_native_schema_and_compact_context(mocked_runtime):
    client, runtime = mocked_runtime
    runtime.converse.return_value = response('{"message":"שלום"}')
    result = client.generate_structured("Return a greeting", {"language": "hebrew"}, Greeting)
    assert result.message == "שלום"
    call = runtime.converse.call_args.kwargs
    assert call["outputConfig"]["textFormat"]["type"] == "json_schema"
    assert call["messages"][0]["content"][0]["text"] == '{"language":"hebrew"}'
    assert client.call_records[0].outcome == "accepted"


def test_fenced_json_is_normalized_without_paid_retry(mocked_runtime):
    client, runtime = mocked_runtime
    runtime.converse.return_value = response('```json\r\n{"data":{"a":1}}\r\n```')
    result = client.generate_structured("Return JSON", {}, MapReply)
    assert result.data == {"a": 1}
    assert runtime.converse.call_count == 1
    assert "outputConfig" not in runtime.converse.call_args.kwargs
    assert client.call_records[0].outcome == "normalized"


def test_retry_records_usage_and_preserves_request_metadata(mocked_runtime):
    client, runtime = mocked_runtime
    context = llm.CallContext(scenario_id="s2", agent="budget", round=1, request_id="req-2")
    runtime.converse.side_effect = [response("invalid JSON"), response('{"message":"ok"}', output_tokens=7)]
    assert client.generate_structured("Return JSON", {}, Greeting, call_context=context).message == "ok"
    assert [(r.attempt, r.outcome, r.context) for r in client.call_records] == [
        (1, "invalid_response", context), (2, "accepted", context),
    ]
    assert client.reported_usage == {"inputTokens": 20, "outputTokens": 12, "totalTokens": 32}
    client.call_records[0].usage["totalTokens"] = 0
    assert client.reported_usage["totalTokens"] == 32
    retry_system = runtime.converse.call_args.kwargs["system"][0]["text"]
    assert "<root>: Invalid JSON" in retry_system and "invalid JSON" not in retry_system


def test_rejected_native_schema_falls_back_once(mocked_runtime):
    client, runtime = mocked_runtime
    runtime.converse.side_effect = [aws_error("ValidationException", "Schema is too complex"), response('{"message":"ok"}')]
    assert client.generate_structured("Return JSON", {}, Greeting).message == "ok"
    first, second = runtime.converse.call_args_list
    assert "outputConfig" in first.kwargs and "outputConfig" not in second.kwargs
    assert [record.outcome for record in client.call_records] == ["schema_rejected", "accepted"]


@pytest.mark.parametrize("code, message", [
    ("AccessDeniedException", "Access denied for schema request"),
    ("ValidationException", "maxTokens value exceeds the allowed limit"),
])
def test_unrelated_aws_error_does_not_trigger_schema_retry(mocked_runtime, code, message):
    client, runtime = mocked_runtime
    runtime.converse.side_effect = aws_error(code, message)
    with pytest.raises(llm.BedrockRequestError, match=code):
        client.generate_structured("Return JSON", {}, Greeting)
    assert runtime.converse.call_count == 1
    assert client.call_records[0].outcome == "api_error"


@pytest.mark.parametrize("reason", ["max_tokens", "content_filtered"])
def test_incomplete_response_is_recorded_without_retry(mocked_runtime, reason):
    client, runtime = mocked_runtime
    runtime.converse.return_value = response('{"message":', reason=reason)
    with pytest.raises(llm.InvalidModelResponse, match=reason):
        client.generate_structured("Return JSON", {}, Greeting)
    assert runtime.converse.call_count == 1
    assert client.call_records[0].stop_reason == reason
    assert client.call_records[0].outcome == "invalid_response"


def test_invalid_response_attempts_are_bounded(mocked_runtime):
    client, runtime = mocked_runtime
    runtime.converse.return_value = response('prefix\n```json\n{"message":"ok"}\n```')
    with pytest.raises(llm.InvalidModelResponse, match="twice"):
        client.generate_structured("Return JSON", {}, Greeting)
    assert runtime.converse.call_count == 2


def test_sdk_errors_are_redacted_and_recorded(mocked_runtime, monkeypatch):
    client, runtime = mocked_runtime
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "example-test-token")
    runtime.converse.side_effect = aws_error("AccessDeniedException", "Denied for example-test-token")
    with pytest.raises(llm.BedrockRequestError, match=r"Denied for \[redacted\]") as error:
        client.generate_text("Return JSON", {})
    assert "example-test-token" not in str(error.value)
    runtime.converse.side_effect = ReadTimeoutError(endpoint_url="https://example.com")
    with pytest.raises(llm.BedrockRequestError, match="ReadTimeoutError"):
        client.generate_text("Return JSON", {})
    assert [record.error_kind for record in client.call_records] == ["AccessDeniedException", "ReadTimeoutError"]


def test_sdk_client_initialization_has_controlled_error(monkeypatch):
    monkeypatch.setattr(llm.boto3, "client", Mock(side_effect=ProfileNotFound(profile="missing")))
    with pytest.raises(llm.BedrockRequestError, match="AWS client initialization failed: ProfileNotFound"):
        llm.LLMClient(Settings("eu-north-1", "mock-model"))
