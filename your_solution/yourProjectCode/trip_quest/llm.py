"""Controlled, model-independent access to the Bedrock Converse API."""

import json
import os
from dataclasses import dataclass
from typing import Any, TypeVar

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from pydantic import BaseModel, ValidationError

from trip_quest.config import Settings, load_settings


DEFAULT_MAX_TOKENS = 4096
ResponseModel = TypeVar("ResponseModel", bound=BaseModel)


class BedrockRequestError(RuntimeError):
    """The model request failed at the AWS service or transport layer."""


class InvalidModelResponse(RuntimeError):
    """The model response could not be used for its required output format."""


@dataclass(frozen=True)
class TextResponse:
    text: str
    model_id: str
    stop_reason: str
    usage: dict[str, int]


def bedrock_json_schema(schema: dict[str, Any]) -> dict[str, Any] | None:
    """Convert a Pydantic schema to Bedrock's supported JSON Schema subset."""

    def convert(node: dict[str, Any]) -> dict[str, Any]:
        if "prefixItems" in node or "patternProperties" in node:
            raise ValueError("Unsupported array or mapping schema")
        if node.get("type") == "object" and node.get("additionalProperties", False) is not False:
            raise ValueError("Bedrock requires closed objects")

        result = {
            name: node[name]
            for name in ("type", "$ref", "enum", "const", "description", "format", "pattern", "required")
            if name in node
        }
        for name in ("properties", "$defs", "definitions"):
            if name in node:
                result[name] = {key: convert(value) for key, value in node[name].items()}
        if "items" in node:
            result["items"] = convert(node["items"])
        for name in ("anyOf", "allOf", "oneOf"):
            if name in node:
                result["anyOf" if name == "oneOf" else name] = [convert(value) for value in node[name]]
        if node.get("type") == "object":
            result["additionalProperties"] = False
        if node.get("minItems") in (0, 1):
            result["minItems"] = node["minItems"]
        return result

    try:
        return convert(schema)
    except ValueError:
        # Dynamic mappings still work with prompt-based JSON and local validation.
        return None


class LLMClient:
    def __init__(self, settings: Settings | None = None):
        self.settings = settings or load_settings()
        self.client = boto3.client(
            "bedrock-runtime",
            region_name=self.settings.aws_region,
            config=Config(
                connect_timeout=10,
                read_timeout=120,
                retries={"mode": "standard", "total_max_attempts": 2},
            ),
        )
        self.reported_usage = {"inputTokens": 0, "outputTokens": 0, "totalTokens": 0}

    def generate_text(
        self, instructions: str, context: str | dict | list, max_tokens: int = DEFAULT_MAX_TOKENS
    ) -> TextResponse:
        return self._invoke(instructions, context, max_tokens)

    def generate_structured(
        self,
        instructions: str,
        context: str | dict | list,
        response_model: type[ResponseModel],
        max_tokens: int = DEFAULT_MAX_TOKENS,
    ) -> ResponseModel:
        schema = response_model.model_json_schema()
        native_schema = bedrock_json_schema(schema)
        output_config = None
        if native_schema is not None:
            output_config = {
                "textFormat": {
                    "type": "json_schema",
                    "structure": {
                        "jsonSchema": {
                            "name": "structured_response",
                            "schema": json.dumps(native_schema, ensure_ascii=False),
                        }
                    },
                }
            }
        else:
            instructions += (
                "\nReturn a single JSON value without Markdown that conforms to this JSON Schema:\n"
                + json.dumps(schema, ensure_ascii=False)
            )

        for attempt in range(2):
            response = self._invoke(instructions, context, max_tokens, output_config)
            if response.stop_reason != "end_turn":
                raise InvalidModelResponse(f"Model response stopped: {response.stop_reason}")
            try:
                return response_model.model_validate_json(response.text)
            except ValidationError as error:
                if attempt == 1:
                    raise InvalidModelResponse("Model response failed JSON validation twice") from error
                invalid_fields = [".".join(map(str, issue["loc"])) for issue in error.errors()]
                instructions += "\nCorrect the JSON output. Invalid fields: " + ", ".join(invalid_fields)

        raise InvalidModelResponse("Model response failed JSON validation")

    def _invoke(
        self,
        instructions: str,
        context: str | dict | list,
        max_tokens: int,
        output_config: dict[str, Any] | None = None,
    ) -> TextResponse:
        if max_tokens <= 0:
            raise ValueError("max_tokens must be positive")
        context_text = context if isinstance(context, str) else json.dumps(context, ensure_ascii=False)
        request = {
            "modelId": self.settings.model_id,
            "messages": [{"role": "user", "content": [{"text": context_text}]}],
            "inferenceConfig": {"maxTokens": max_tokens},
        }
        if instructions:
            request["system"] = [{"text": instructions}]
        if output_config is not None:
            request["outputConfig"] = output_config

        try:
            response = self.client.converse(**request)
        except ClientError as error:
            details = error.response["Error"]
            message = details.get("Message", "")
            token = os.getenv("AWS_BEARER_TOKEN_BEDROCK")
            if token:
                message = message.replace(token, "[redacted]")
            raise BedrockRequestError(f"{details['Code']}: {message}") from None
        except BotoCoreError as error:
            raise BedrockRequestError(type(error).__name__) from None

        usage = response.get("usage", {})
        for name in self.reported_usage:
            self.reported_usage[name] += usage.get(name, 0)
        content = response.get("output", {}).get("message", {}).get("content", [])
        text = "".join(part.get("text", "") for part in content)
        return TextResponse(
            text=text,
            model_id=self.settings.model_id,
            stop_reason=response.get("stopReason", "unknown"),
            usage=usage,
        )
