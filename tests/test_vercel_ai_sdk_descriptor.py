import json
from pathlib import Path

from app.schemas import RelayPrepareRequest

DESCRIPTOR = Path(__file__).parents[1] / "docs" / "VERCEL_AI_SDK_TOOL.json"
DOCUMENTATION = Path(__file__).parents[1] / "docs" / "VERCEL_AI_SDK.md"


def test_descriptor_matches_relay_prepare_request_schema():
    descriptor = json.loads(DESCRIPTOR.read_text(encoding="utf-8"))
    api_schema = RelayPrepareRequest.model_json_schema()

    assert descriptor["name"] == "bridle_prepare_payment"
    assert descriptor["http"]["method"] == "POST"
    assert descriptor["http"]["path"] == "/relay/prepare"
    assert set(descriptor["inputSchema"]["required"]) == set(api_schema["required"])
    assert set(descriptor["inputSchema"]["properties"]) == set(api_schema["properties"])
    assert descriptor["inputSchema"]["additionalProperties"] is False


def test_descriptor_contains_no_secret_values():
    descriptor = json.loads(DESCRIPTOR.read_text(encoding="utf-8"))
    serialized = json.dumps(descriptor)

    assert "${BRIDLE_API_KEY}" in serialized
    assert "brdl_" not in serialized
    assert "S..." not in serialized
    assert "secret" not in serialized.lower().replace("unsigned soroban", "")


def test_documentation_snippet_uses_environment_api_key():
    documentation = DOCUMENTATION.read_text(encoding="utf-8")

    assert "export BRIDLE_BASE_URL=" in documentation
    assert "export BRIDLE_API_KEY=" in documentation
    assert '"X-API-Key": apiKey' in documentation
    assert "POST /relay/submit" not in documentation or "private key" in documentation
