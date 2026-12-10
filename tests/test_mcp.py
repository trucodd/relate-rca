"""Tests for the stdio MCP server JSON-RPC handler."""

import json

from rca_agent.mcp_server import TOOLS, handle_rpc_request


def test_mcp_initialize_and_list_tools(db, agent):
    init_resp = handle_rpc_request({"jsonrpc": "2.0", "id": 1, "method": "initialize"}, db, agent)
    assert init_resp["result"]["serverInfo"]["name"] == "relate-rca"

    list_resp = handle_rpc_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, db, agent)
    names = {t["name"] for t in list_resp["result"]["tools"]}
    assert names == {t["name"] for t in TOOLS}


def test_mcp_diagnose_and_blast_radius(db, agent):
    diag = handle_rpc_request(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "diagnose_incident", "arguments": {"incident_id": "INC-0001"}},
        },
        db,
        agent,
    )
    payload = json.loads(diag["result"]["content"][0]["text"])
    assert payload["verdict"]["root_cause_service"] == "payments-svc"
    assert "checkout-svc" in payload["verdict"]["blast_radius"]

    blast = handle_rpc_request(
        {
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "get_blast_radius", "arguments": {"service_name": "payments-svc"}},
        },
        db,
        agent,
    )
    b_payload = json.loads(blast["result"]["content"][0]["text"])
    assert any(u["name"] == "checkout-svc" for u in b_payload["upstream_impacted"])
