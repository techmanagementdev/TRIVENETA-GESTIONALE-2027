"""Unit tests for Plaud MCP response parsing (no network)."""

from app.services.plaud_mcp_client import extract_tool_payload, normalize_file_list


def test_extract_tool_payload_json_text_block():
    rpc = {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "content": [
                {
                    "type": "text",
                    "text": '{"files":[{"id":"abc","name":"Standup"}]}',
                }
            ]
        },
    }
    payload = extract_tool_payload(rpc)
    assert normalize_file_list(payload)[0]["id"] == "abc"


def test_normalize_file_list_variants():
    assert len(normalize_file_list([{"id": "1"}])) == 1
    assert len(normalize_file_list({"data_file_list": [{"id": "2"}]})) == 1
    assert len(normalize_file_list({"data": {"files": [{"id": "3"}]}})) == 1
    assert len(normalize_file_list({"type": "list", "data": [{"id": "4"}], "page": 1})) == 1
    assert normalize_file_list(None) == []
