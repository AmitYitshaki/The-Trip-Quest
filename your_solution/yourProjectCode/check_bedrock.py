"""Send a small request to verify the configured Bedrock model."""

from trip_quest.llm import BedrockRequestError, InvalidModelResponse, LLMClient
from trip_quest.models import TravelModel


class Greeting(TravelModel):
    message: str


def main() -> int:
    try:
        client = LLMClient()
        result = client.generate_structured(
            instructions="Respond in the requested JSON format.",
            context='Return exactly {"message": "שלום"}.',
            response_model=Greeting,
            max_tokens=64,
        )
    except (ValueError, BedrockRequestError, InvalidModelResponse) as error:
        print(f"Bedrock connection check failed: {error}")
        return 1

    if result.message != "שלום":
        print("Bedrock responded, but the JSON did not match the expected result.")
        return 1

    print(result.model_dump_json())
    print("Bedrock connection successful.")
    print("Token usage:", client.reported_usage)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
