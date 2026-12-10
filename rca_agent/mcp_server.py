"""Model Context Protocol (MCP) server for relate-rca (stdio JSON-RPC 2.0).

Lets Claude Code, Cursor, Gemini CLI, or Windsurf query the embedded `.rl`
graph directly during an outage or code review — zero extra server required.

Run:
    python -m rca_agent.mcp_server
"""

from __future__ import annotations

import json
import sys
from typing import Any

from rca_agent.agent.graph import make_rca_agent
from rca_agent.config import settings
from rca_agent.llm import make_chat_model
from rca_agent.store.graph import RelateGraph

TOOLS = [
    {
        "name": "diagnose_incident",
        "description": "Run the graph-backed RCA agent on an incident ID and return root cause, propagation path, blast radius, and remediation.",
        "inputSchema": {
            "type": "object",
            "properties": {"incident_id": {"type": "string", "description": "e.g. INC-0001"}},
            "required": ["incident_id"],
        },
    },
    {
        "name": "get_blast_radius",
        "description": "Walk upstream (:Service)-[:CALLS*1..3]->(:Service) edges to list all services impacted if the target service degrades.",
        "inputSchema": {
            "type": "object",
            "properties": {"service_name": {"type": "string", "description": "e.g. payments-svc"}},
            "required": ["service_name"],
        },
    },
    {
        "name": "recall_past_cases",
        "description": "Query the agent's episodic (:Case)-[:BLAMES]->(:Service) memory in the embedded Relate store.",
        "inputSchema": {
            "type": "object",
            "properties": {"service_name": {"type": "string", "description": "Optional service filter"}},
        },
    },
    {
        "name": "query_graph_cypher",
        "description": "Run a read-only Cypher query against the embedded Relate graph.",
        "inputSchema": {
            "type": "object",
            "properties": {"cypher": {"type": "string", "description": "Read-only Cypher query"}},
            "required": ["cypher"],
        },
    },
]


def handle_tool_call(db: RelateGraph, agent, name: str, args: dict[str, Any]) -> dict:
    if name == "diagnose_incident":
        iid = str(args.get("incident_id", "")).strip()
        state = agent.run(iid)
        return {
            "incident_id": iid,
            "verdict": state.get("result") or {},
            "triage": state.get("triage") or {},
        }
    if name == "get_blast_radius":
        svc = str(args.get("service_name", "")).strip()
        return {"service": svc, "upstream_impacted": db.blast_radius(svc)}
    if name == "recall_past_cases":
        svc = args.get("service_name") or None
        return {"cases": db.recall_cases(service=svc, limit=10)}
    if name == "query_graph_cypher":
        cypher = str(args.get("cypher", ""))
        return db.run_readonly_cypher(cypher)
    raise ValueError(f"Unknown MCP tool: {name}")


def handle_rpc_request(req: dict, db: RelateGraph, agent) -> dict | None:
    method = req.get("method")
    req_id = req.get("id")
    if method == "notifications/initialized":
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "relate-rca", "version": "1.0.0"},
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        params = req.get("params") or {}
        name = params.get("name", "")
        args = params.get("arguments") or {}
        try:
            out = handle_tool_call(db, agent, name, args)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": json.dumps(out, indent=2)}]},
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "isError": True,
                    "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}],
                },
            }
    if req_id is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def main() -> None:
    db = RelateGraph(settings.store_path)
    agent = make_rca_agent(make_chat_model(settings), db, write_memory=True)
    try:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except json.JSONDecodeError:
                continue
            resp = handle_rpc_request(req, db, agent)
            if resp is not None:
                sys.stdout.write(json.dumps(resp) + "\n")
                sys.stdout.flush()
    finally:
        db.close()


if __name__ == "__main__":
    main()
