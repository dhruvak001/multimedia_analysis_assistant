#!/usr/bin/env python3
"""A minimal external MCP client.

    python scripts/mcp_client_example.py "What is the project deadline?"

Reads MCP_URL (default http://localhost:8001/mcp) and MCP_API_KEY. Uses the
most recently updated conversation, so add files in the web app first.
Inside Docker:  docker compose exec api python /srv/scripts/mcp_client_example.py "..."
"""

from __future__ import annotations

import asyncio
import json
import os
import sys

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client


def payload(result) -> object:
    if result.is_error:
        raise SystemExit(f"Tool failed: {result.content[0].text}")
    data = result.structured_content
    if data is None:
        return json.loads(result.content[0].text)
    return data["result"] if set(data) == {"result"} else data


async def main(question: str) -> None:
    url = os.environ.get("MCP_URL", "http://localhost:8001/mcp")
    token = os.environ.get("MCP_API_KEY", "")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with (
        httpx2.AsyncClient(headers=headers, timeout=180) as http,
        Client(streamable_http_client(url, http_client=http)) as client,
    ):
        tools = await client.list_tools()
        print("Tools:", ", ".join(t.name for t in tools.tools))

        conversations = payload(await client.call_tool("list_conversations", {}))
        if not conversations:
            raise SystemExit("No conversations yet. Add files in the web app first.")
        conversation_id = conversations[0]["conversation_id"]
        print(f"\nConversation: {conversations[0]['title']}")

        media = payload(await client.call_tool("list_media", {"conversation_id": conversation_id}))
        for item in media:
            print(f"  {item['filename']:24} {item['kind']:6} {item['status']}")

        answer = payload(
            await client.call_tool(
                "ask_question",
                {"conversation_id": conversation_id, "question": question},
            )
        )
        print(f"\nQ: {question}\nA ({answer['status']}): {answer.get('answer')}")
        for citation in answer.get("citations", []):
            at = "" if citation["start"] is None else f" @ {citation['start']:.1f}s"
            print(f"  [{citation['ref']}] {citation['filename']}{at}: {citation['snippet'][:90]}")


if __name__ == "__main__":
    asyncio.run(main(" ".join(sys.argv[1:]) or "Summarise everything in these files."))
