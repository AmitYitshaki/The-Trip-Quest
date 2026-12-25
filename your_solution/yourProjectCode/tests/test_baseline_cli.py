import hashlib
import json
import os
import sys
from unittest.mock import Mock, patch

import pytest

from main import main
from trip_quest import baseline, config, llm
from trip_quest.baseline import SingleTravelAgent, build_baseline_context
from trip_quest.baseline_validation import validate_saved_runs
from trip_quest.repository import TravelRepository


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture
def baseline_client():
    client = Mock(spec=llm.LLMClient)
    client.settings = config.Settings("eu-north-1", "mock-model")
    client.generate_text.return_value = llm.TextResponse(
        '```json\r\n{"test":"שלום"}\r\n```\n', "mock-model", "end_turn", {"totalTokens": 17},
    )
    return client


def test_baseline_writes_exact_raw_response_and_replay_metadata(tmp_path, baseline_client):
    repository = TravelRepository()
    scenario = repository.load_scenario("s2")
    agent = SingleTravelAgent(baseline_client, repository, tmp_path, max_tokens=123)
    first, second = agent.run(scenario), agent.run(scenario)
    assert first.raw_response_path != second.raw_response_path
    assert first.raw_response_path.read_bytes() == first.response.text.encode("utf-8")
    details = load_json(first.run_details_path)
    assert details["status"] == "completed" and details["aws_region"] == "eu-north-1"
    assert details["raw_response_sha256"] == hashlib.sha256(first.raw_response_path.read_bytes()).hexdigest()
    assert details["context"] == build_baseline_context(scenario, repository)
    arguments = baseline_client.generate_text.call_args.kwargs
    assert arguments["max_tokens"] == 123 and arguments["call_context"].scenario_id == "s2"


def test_unwritable_run_location_fails_before_api_call(tmp_path, baseline_client):
    not_a_directory = tmp_path / "file"
    not_a_directory.write_text("occupied", encoding="utf-8")
    repository = TravelRepository()
    agent = SingleTravelAgent(baseline_client, repository, not_a_directory)
    with pytest.raises(OSError):
        agent.run(repository.load_scenario("s2"))
    baseline_client.generate_text.assert_not_called()


def test_failed_model_call_keeps_request_with_failure_status(tmp_path, baseline_client):
    baseline_client.generate_text.side_effect = llm.BedrockRequestError("Mock request failed")
    repository = TravelRepository()
    with pytest.raises(llm.BedrockRequestError):
        SingleTravelAgent(baseline_client, repository, tmp_path).run(repository.load_scenario("s3"))
    details_path = next(tmp_path.glob("*/run.json"))
    assert load_json(details_path)["status"] == "model_failed"
    assert not (details_path.parent / "response.txt").exists()


def test_raw_write_failure_keeps_usage_and_failure_status(tmp_path, baseline_client, monkeypatch):
    write_atomically = baseline.write_atomically

    def fail_raw_file(path, content):
        if path.name == "response.txt":
            raise PermissionError("Mock write failure")
        write_atomically(path, content)

    monkeypatch.setattr(baseline, "write_atomically", fail_raw_file)
    repository = TravelRepository()
    with pytest.raises(PermissionError):
        SingleTravelAgent(baseline_client, repository, tmp_path).run(repository.load_scenario("s2"))
    details = load_json(next(tmp_path.glob("*/run.json")))
    assert details["status"] == "write_failed"
    assert details["usage"] == {"totalTokens": 17}
    assert not list(tmp_path.glob("*/response.txt"))


def test_replay_reproduces_all_historical_reports():
    runs = sorted(path.parent for path in config.BASELINE_RUNS_DIR.glob("*/validation.json"))
    assert len(runs) == 4
    assert validate_saved_runs(runs) == [load_json(path / "validation.json") for path in runs]
    repository = TravelRepository()
    for run in runs:
        metadata = load_json(run / "run.json")
        assert metadata["instructions"] == baseline.BASELINE_INSTRUCTIONS
        assert metadata["context"] == build_baseline_context(repository.load_scenario(metadata["scenario_id"]), repository)


def test_cli_replay_runs_without_aws(monkeypatch, capsys):
    def unexpected_aws_call(*args, **kwargs):
        pytest.fail("Offline replay must not construct an AWS client")

    monkeypatch.setattr(llm.boto3, "client", unexpected_aws_call)
    monkeypatch.setattr(sys, "argv", ["main.py", "baseline-validate"])
    assert main() == 0
    output = json.loads(capsys.readouterr().out)
    assert {item["report"]["scenario_id"] for item in output} == {"s2", "s3"}
    assert sorted(len(item["report"]["official_fact_check"]["failures"]) for item in output) == [0, 0, 25, 38]


def test_cli_rejects_invalid_token_cap_before_creating_client(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["main.py", "baseline", "--scenario", "s2", "--max-tokens", "0"])
    with pytest.raises(SystemExit) as error:
        main()
    assert error.value.code == 2
    assert "expected a positive integer" in capsys.readouterr().err


def test_cli_handles_invalid_scenario_data(monkeypatch, capsys):
    monkeypatch.setattr(TravelRepository, "load_scenario", Mock(side_effect=ValueError("bad scenario data")))
    monkeypatch.setattr(sys, "argv", ["main.py", "inspect", "--scenario", "s2"])
    assert main() == 1
    assert "inspect failed: bad scenario data" in capsys.readouterr().out


def test_environment_precedence_and_key_rotation(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    env_file = tmp_path / ".env"
    env_file.write_text("AWS_REGION=eu-north-1\nBEDROCK_MODEL_ID=mock\nAWS_BEARER_TOKEN_BEDROCK=test-first\n", encoding="utf-8")
    with patch.dict(os.environ, {"AWS_REGION": "eu-west-1"}, clear=True):
        assert config.load_settings().aws_region == "eu-west-1"
        env_file.write_text("AWS_REGION=eu-north-1\nBEDROCK_MODEL_ID=mock\nAWS_BEARER_TOKEN_BEDROCK=test-second\n", encoding="utf-8")
        config.load_settings()
        assert os.environ["AWS_BEARER_TOKEN_BEDROCK"] == "test-first"
    with patch.dict(os.environ, {}, clear=True):
        config.load_settings()
        assert os.environ["AWS_BEARER_TOKEN_BEDROCK"] == "test-second"


def test_standard_aws_credentials_can_replace_the_bearer_token(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PROJECT_DIR", tmp_path)
    (tmp_path / ".env").write_text("AWS_REGION=eu-north-1\nBEDROCK_MODEL_ID=mock\n", encoding="utf-8")
    with patch.dict(os.environ, {"AWS_ACCESS_KEY_ID": "key", "AWS_SECRET_ACCESS_KEY": "secret"}, clear=True):
        assert config.load_settings().model_id == "mock"
    with patch.dict(os.environ, {"AWS_PROFILE": "dev"}, clear=True):
        assert config.load_settings().model_id == "mock"
    with patch.dict(os.environ, {}, clear=True), pytest.raises(ValueError, match="AWS_BEARER_TOKEN_BEDROCK"):
        config.load_settings()
