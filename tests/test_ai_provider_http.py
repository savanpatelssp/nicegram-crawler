
from nicegram_crawler.intelligence.providers.http import OpenAICompatibleProvider


def test_groq_uses_json_object_and_schema_prompt():
    provider = OpenAICompatibleProvider(
        model="openai/gpt-oss-20b",
        api_key="test",
        base_url="https://api.groq.com/openai/v1",
    )
    schema = {
        "type": "object",
        "properties": {"summary": {"type": "string"}},
        "required": ["summary"],
    }
    _, _, body = provider._request("hello", schema)
    assert body["response_format"] == {"type": "json_object"}
    assert body["messages"][0]["role"] == "system"
    assert "summary" in body["messages"][0]["content"]


def test_non_groq_keeps_json_schema():
    provider = OpenAICompatibleProvider(
        model="gpt-test",
        api_key="test",
        base_url="https://example.com/v1",
    )
    schema = {
        "type": "object",
        "properties": {"summary": {"type": "string"}},
        "required": ["summary"],
    }
    _, _, body = provider._request("hello", schema)
    assert body["response_format"]["type"] == "json_schema"
