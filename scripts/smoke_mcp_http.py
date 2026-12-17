"""Smoke-test the local HTTP MCP API without credentials or tool execution."""
import json
import socket
import time
from urllib.request import Request, urlopen

URL = "http://127.0.0.1:8000/mcp"
EXPECTED_TOOLS = {
    "upload_recipe",
    "update_recipe",
    "list_custom_recipes",
    "get_custom_recipe",
    "get_recipe_details",
    "set_recipe_image",
}


def post(message, session=None, protocol=None):
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if session:
        headers["Mcp-Session-Id"] = session
    if protocol:
        headers["MCP-Protocol-Version"] = protocol
    request = Request(URL, data=json.dumps(message).encode(), headers=headers)
    with urlopen(request, timeout=15) as response:
        session_id = response.headers.get("Mcp-Session-Id")
        print(f"MCP {message['method']}: HTTP {response.status}", flush=True)
        if "id" not in message:
            if response.status not in (200, 202, 204):
                raise RuntimeError(f"Unexpected notification status: {response.status}")
            return None, session_id
        if response.headers.get_content_type() == "text/event-stream":
            payload = None
            for line in response:
                if line.startswith(b"data:"):
                    candidate = json.loads(line[5:].strip())
                    if candidate.get("id") == message["id"]:
                        payload = candidate
                        break
            if payload is None:
                raise RuntimeError("No matching SSE response")
        else:
            payload = json.load(response)
        if payload.get("id") != message["id"] or "error" in payload:
            raise RuntimeError(f"Unexpected MCP response: {payload}")
        return payload["result"], session_id


def main():
    for _ in range(60):
        try:
            with socket.create_connection(("127.0.0.1", 8000), timeout=1):
                break
        except OSError:
            time.sleep(1)
    else:
        raise RuntimeError("Container did not open port 8000 within 60 seconds")

    result, session = post({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "arm64-ci-smoke", "version": "1.0"},
        },
    })
    protocol = result["protocolVersion"]
    print(f"Server: {result['serverInfo']}; protocol={protocol}", flush=True)
    assert result["serverInfo"]["name"] == "cookidoo"
    post({"jsonrpc": "2.0", "method": "notifications/initialized"}, session, protocol)
    result, _ = post({
        "jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {},
    }, session, protocol)
    names = {tool["name"] for tool in result["tools"]}
    print(f"Discovered MCP tools: {', '.join(sorted(names))}", flush=True)
    assert names == EXPECTED_TOOLS, (names, EXPECTED_TOOLS)
    print("MCP smoke test passed; no Cookidoo credentials or tool calls used.", flush=True)


if __name__ == "__main__":
    main()
