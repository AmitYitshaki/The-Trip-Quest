"""Controlled, model-independent access to the Bedrock Converse API."""

import json
import os
import re
from dataclasses import dataclass, replace
from threading import Lock
from time import perf_counter
from typing import Any, TypeVar
from uuid import uuid4

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from pydantic import BaseModel, ValidationError

from trip_quest.config import Settings, load_settings


DEFAULT_MAX_TOKENS = 4096
MAX_STRUCTURED_ATTEMPTS = 2
ResponseModel = TypeVar("ResponseModel", bound=BaseModel)


class BedrockRequestError(RuntimeError):
    """The model request failed at the AWS service or transport layer."""

    def __init__(self, message: str, *, schema_rejected: bool = False):
        super().__init__(message)
        self.schema_rejected = schema_rejected


class InvalidModelResponse(RuntimeError):
    """The model response could not be used for its required output format."""


@dataclass(frozen=True)
class TextResponse:
    text: str
    model_id: str
    stop_reason: str
    usage: dict[str, int]
    call_id: str | None = None


@dataclass(frozen=True)
class CallContext:
    scenario_id: str | None = None
    agent: str | None = None
    round: int | None = None
    request_id: str | None = None


@dataclass(frozen=True)
class CallRecord:
    call_id: str
    context: CallContext | None
    attempt: int
    model_id: str
    max_tokens: int
    duration_ms: int
    outcome: str
    stop_reason: str | None
    usage: dict[str, int]
    sdk_retry_attempts: int = 0
    error_kind: str | None = None


SCHEMA_TYPES = {"object", "array", "string", "integer", "number", "boolean", "null"}
SCHEMA_FORMATS = {"date-time", "time", "date", "duration", "email", "hostname", "uri", "ipv4", "ipv6", "uuid"}
SCHEMA_FIELDS = {"type", "$ref", "enum", "const", "description", "format", "pattern", "required"}
SCHEMA_CHILDREN = {"properties", "$defs", "definitions", "items", "anyOf", "oneOf", "allOf", "additionalProperties"}
LOCAL_SCHEMA_FIELDS = {
    "title", "default", "examples", "$schema", "discriminator", "minimum", "maximum",
    "exclusiveMinimum", "exclusiveMaximum", "multipleOf", "minLength", "maxLength",
    "minItems", "maxItems", "uniqueItems", "minProperties", "maxProperties",
}


def bedrock_json_schema(schema: dict[str, Any]) -> dict[str, Any] | None:
    """Conservatively convert and check a Pydantic schema for native outputs."""

    def convert(node: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(node, dict) or set(node) - SCHEMA_FIELDS - LOCAL_SCHEMA_FIELDS - SCHEMA_CHILDREN:
            raise ValueError("Unsupported JSON Schema feature")
        types = node.get("type", [])
        types = [types] if isinstance(types, str) else types
        if any(kind not in SCHEMA_TYPES for kind in types):
            raise ValueError("Unsupported JSON type")
        if "object" in types and node.get("additionalProperties") is not False:
            raise ValueError("Bedrock requires closed objects")
        if "format" in node and node["format"] not in SCHEMA_FORMATS:
            raise ValueError("Unsupported string format")
        if "$ref" in node and not node["$ref"].startswith(("#/$defs/", "#/definitions/")):
            raise ValueError("Unsupported schema reference")
        if "pattern" in node and re.search(r"\(\?(?:[=!]|<[=!])|\\(?:[1-9]|k[<{])", node["pattern"]):
            raise ValueError("Unsupported pattern")
        if "oneOf" in node and "anyOf" in node:
            raise ValueError("Combined union schema")
        if "allOf" in node and len(node["allOf"]) != 1:
            raise ValueError("Complex intersection schema")

        result = {name: value for name, value in node.items() if name in SCHEMA_FIELDS}
        for name in ("properties", "$defs", "definitions"):
            if name in node:
                result[name] = {key: convert(value) for key, value in node[name].items()}
        if "items" in node:
            result["items"] = convert(node["items"])
        for name in ("anyOf", "allOf", "oneOf"):
            if name in node:
                result["anyOf" if name == "oneOf" else name] = [convert(value) for value in node[name]]
        if "object" in types:
            result["additionalProperties"] = False
        if node.get("minItems") in (0, 1):
            result["minItems"] = node["minItems"]
        if not (set(result) & {"type", "$ref", "enum", "const", "anyOf", "allOf"}):
            raise ValueError("Unconstrained schema")
        return result

    def check_limits(root: dict[str, Any]) -> None:
        optional_count = 0
        union_count = 0

        def resolve(reference: str) -> dict[str, Any]:
            target = root
            for part in reference[2:].split("/"):
                target = target[part.replace("~1", "/").replace("~0", "~")]
            return target

        def visit(node: dict[str, Any], active: frozenset[str]) -> None:
            nonlocal optional_count, union_count
            if "$ref" in node:
                reference = node["$ref"]
                if reference in active:
                    raise ValueError("Recursive schema")
                visit(resolve(reference), active | {reference})
            properties = node.get("properties", {})
            optional_count += len(properties.keys() - set(node.get("required", [])))
            for value in properties.values():
                if "$ref" in value:
                    referenced = resolve(value["$ref"])
                else:
                    referenced = value
                if "anyOf" in referenced or isinstance(referenced.get("type"), list):
                    union_count += 1
                visit(value, active)
            if optional_count > 12 or union_count > 16:
                raise ValueError("Schema exceeds Bedrock property limits")
            if "items" in node:
                visit(node["items"], active)
            for name in ("anyOf", "allOf"):
                for value in node.get(name, []):
                    visit(value, active)

        visit(root, frozenset())

    try:
        native = convert(schema)
        check_limits(native)
        return native
    except (ValueError, KeyError, TypeError, RecursionError):
        # Unsupported or overly complex schemas use prompt-based JSON and local validation.
        return None


def _request_error(error: ClientError, *, native_schema: bool = False) -> BedrockRequestError:
    details = error.response["Error"]
    message = details.get("Message", "")
    for name in ("AWS_BEARER_TOKEN_BEDROCK", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        secret = os.getenv(name)
        if secret:
            message = message.replace(secret, "[redacted]")
    code = details["Code"]
    lowered = message.lower()
    schema_error = (
        "schema" in lowered
        and any(phrase in lowered for phrase in ("invalid", "too complex", "unsupported", "not supported", "failed"))
    ) or "invalid regex in pattern field" in lowered or "grammar compilation" in lowered
    schema_rejected = native_schema and code == "ValidationException" and schema_error
    return BedrockRequestError(f"{code}: {message}", schema_rejected=schema_rejected)


class LLMClient:
    def __init__(self, settings: Settings | None = None):
        self.settings = settings or load_settings()
        try:
            self.client = boto3.client(
                "bedrock-runtime",
                region_name=self.settings.aws_region,
                config=Config(
                    connect_timeout=10,
                    read_timeout=120,
                    retries={"mode": "standard", "total_max_attempts": 2},
                ),
            )
        except ClientError as error:
            raise _request_error(error) from None
        except BotoCoreError as error:
            raise BedrockRequestError(f"AWS client initialization failed: {type(error).__name__}") from None
        self._records: dict[str, CallRecord] = {}
        self._records_lock = Lock()

    @property
    def call_records(self) -> tuple[CallRecord, ...]:
        with self._records_lock:
            return tuple(replace(record, usage=dict(record.usage)) for record in self._records.values())

    @property
    def reported_usage(self) -> dict[str, int]:
        with self._records_lock:
            return {
                name: sum(record.usage.get(name, 0) for record in self._records.values())
                for name in ("inputTokens", "outputTokens", "totalTokens")
            }

    def _save_record(self, record: CallRecord) -> None:
        with self._records_lock:
            self._records[record.call_id] = record

    def _record_outcome(self, response: TextResponse, outcome: str, error_kind: str | None = None) -> None:
        with self._records_lock:
            if response.call_id in self._records:
                record = self._records[response.call_id]
                self._records[record.call_id] = replace(record, outcome=outcome, error_kind=error_kind)

    def generate_text(
        self, instructions: str, context: str | dict | list, max_tokens: int = DEFAULT_MAX_TOKENS,
        *, call_context: CallContext | None = None,
    ) -> TextResponse:
        return self._invoke(instructions, context, max_tokens, call_context=call_context)

    def generate_structured(
        self,
        instructions: str,
        context: str | dict | list,
        response_model: type[ResponseModel],
        max_tokens: int = DEFAULT_MAX_TOKENS,
        *,
        call_context: CallContext | None = None,
    ) -> ResponseModel:
        schema = response_model.model_json_schema()
        native_schema = bedrock_json_schema(schema)
        context_text = context if isinstance(context, str) else json.dumps(
            context, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        )
        prompt_schema = (
            "\nReturn a single JSON value without Markdown that conforms to this JSON Schema:\n"
            + json.dumps(schema, ensure_ascii=False, separators=(",", ":"))
        )
        output_config = None
        if native_schema is not None:
            output_config = {
                "textFormat": {
                    "type": "json_schema",
                    "structure": {
                        "jsonSchema": {
                            "name": "structured_response",
                            "schema": json.dumps(native_schema, ensure_ascii=False, separators=(",", ":")),
                        }
                    },
                }
            }
        else:
            instructions += prompt_schema

        for attempt in range(1, MAX_STRUCTURED_ATTEMPTS + 1):
            try:
                response = self._invoke(
                    instructions, context_text, max_tokens, output_config,
                    call_context=call_context, attempt=attempt,
                )
            except BedrockRequestError as error:
                if error.schema_rejected and output_config is not None and attempt < MAX_STRUCTURED_ATTEMPTS:
                    output_config = None
                    instructions += prompt_schema
                    continue
                raise
            if response.stop_reason != "end_turn":
                self._record_outcome(response, "invalid_response", response.stop_reason)
                raise InvalidModelResponse(f"Model response stopped: {response.stop_reason}")
            fence = re.fullmatch(r"\s*```(?:json)?[ \t]*\r?\n(.*?)\r?\n```\s*", response.text, re.IGNORECASE | re.DOTALL)
            candidate = fence.group(1) if fence else response.text
            try:
                result = response_model.model_validate_json(candidate)
            except ValidationError as error:
                self._record_outcome(response, "invalid_response", "validation_error")
                if attempt == MAX_STRUCTURED_ATTEMPTS:
                    raise InvalidModelResponse("Model response failed JSON validation twice") from None
                issues = error.errors(include_input=False, include_url=False, include_context=False)
                corrections = [
                    f"{'.'.join(map(str, issue['loc'])) or '<root>'}: {issue['msg']}"
                    for issue in issues[:6]
                ]
                instructions += "\nCorrect the JSON output: " + "; ".join(corrections)
            else:
                self._record_outcome(response, "normalized" if fence else "accepted")
                return result

        raise InvalidModelResponse("Model response failed JSON validation")

    def _invoke(
        self,
        instructions: str,
        context: str | dict | list,
        max_tokens: int,
        output_config: dict[str, Any] | None = None,
        *,
        call_context: CallContext | None = None,
        attempt: int = 1,
    ) -> TextResponse:
        if type(max_tokens) is not int or max_tokens <= 0:
            raise ValueError("max_tokens must be a positive integer")
        context_text = context if isinstance(context, str) else json.dumps(context, ensure_ascii=False, allow_nan=False)
        request = {
            "modelId": self.settings.model_id,
            "messages": [{"role": "user", "content": [{"text": context_text}]}],
            "inferenceConfig": {"maxTokens": max_tokens},
        }
        if instructions:
            request["system"] = [{"text": instructions}]
        if output_config is not None:
            request["outputConfig"] = output_config

        call_id = uuid4().hex
        started = perf_counter()
        try:
            response = self.client.converse(**request)
        except ClientError as error:
            failure = _request_error(error, native_schema=output_config is not None)
            self._save_record(CallRecord(
                call_id, call_context, attempt, self.settings.model_id, max_tokens,
                round((perf_counter() - started) * 1000),
                "schema_rejected" if failure.schema_rejected else "api_error", None, {},
                error.response.get("ResponseMetadata", {}).get("RetryAttempts", 0),
                error.response["Error"]["Code"],
            ))
            raise failure from None
        except BotoCoreError as error:
            self._save_record(CallRecord(
                call_id, call_context, attempt, self.settings.model_id, max_tokens,
                round((perf_counter() - started) * 1000), "api_error", None, {},
                error_kind=type(error).__name__,
            ))
            raise BedrockRequestError(type(error).__name__) from None

        usage = dict(response.get("usage", {}))
        stop_reason = response.get("stopReason", "unknown")
        self._save_record(CallRecord(
            call_id, call_context, attempt, self.settings.model_id, max_tokens,
            round((perf_counter() - started) * 1000), "response", stop_reason, dict(usage),
            response.get("ResponseMetadata", {}).get("RetryAttempts", 0),
        ))
        content = response.get("output", {}).get("message", {}).get("content", [])
        text = "".join(part.get("text", "") for part in content)
        return TextResponse(
            text=text,
            model_id=self.settings.model_id,
            stop_reason=stop_reason,
            usage=usage,
            call_id=call_id,
        )
