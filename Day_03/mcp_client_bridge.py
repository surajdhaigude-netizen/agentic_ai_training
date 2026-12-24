from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import sys
from typing import Any

import anthropic
from dotenv import load_dotenv
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR.parent / ".env", override=False)
load_dotenv(BASE_DIR / ".env", override=False)
load_dotenv(override=True)

DEFAULT_SERVER = str(BASE_DIR / "server.py")
DEFAULT_PYTHON = os.getenv("MCP_PYTHON", sys.executable)
DEFAULT_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-5-5")
MAX_RESOURCE_CHARS = 8000
RESOURCE_TOOL_NAME = "read_mcp_resource"


def _mcp_tools_to_claude(tools: list[Any], *, include_resource_reader: bool) -> list[dict[str, Any]]:
    converted: list[dict[str, Any]] = []
    existing_names = {tool.name for tool in tools}

    for tool in tools:
        schema = (
            getattr(tool, "input_schema", None)
            or getattr(tool, "inputSchema", None)
            or {"type": "object", "properties": {}}
        )
        converted.append(
            {
                "name": tool.name,
                "description": tool.description or "",
                "input_schema": schema,
            }
        )

    if include_resource_reader and RESOURCE_TOOL_NAME not in existing_names:
        converted.append(
            {
                "name": RESOURCE_TOOL_NAME,
                "description": "Read an MCP resource by URI (must be one of the discovered resources).",
                "input_schema": {
                    "type": "object",
                    "properties": {"uri": {"type": "string", "description": "Resource URI."}},
                    "required": ["uri"],
                },
            }
        )
    return converted


def _extract_content_text(content: list[Any]) -> str:
    chunks: list[str] = []
    for item in content:
        text = getattr(item, "text", None)
        if text is not None:
            chunks.append(text)
        else:
            blob = getattr(item, "blob", None)
            uri = getattr(item, "uri", None)
            if blob is not None:
                chunks.append(f"[binary resource {uri or ''}: {len(str(blob))} chars]")
            else:
                chunks.append(json.dumps(item, default=str))
    return "\n".join(chunks).strip()


def _bound_text(text: str, limit: int = MAX_RESOURCE_CHARS) -> str:
    if len(text) <= limit:
        return text
    omitted = len(text) - limit
    return f"{text[:limit]}\n... [truncated {omitted} chars]"


async def _fetch_prompt_text(
    session: ClientSession,
    prompt_name: str,
    arguments: dict[str, str],
) -> str:
    prompt_resp = await session.get_prompt(prompt_name, arguments=arguments or None)
    parts: list[str] = []
    for msg in getattr(prompt_resp, "messages", []) or []:
        role = getattr(msg, "role", "user")
        content = getattr(msg, "content", None)
        if isinstance(content, list):
            body = _extract_content_text(content)
        elif content is not None:
            body = getattr(content, "text", None) or json.dumps(content, default=str)
        else:
            body = ""
        if body:
            parts.append(f"[{role}] {body}")
    return "\n".join(parts).strip()


async def inspect_mcp_server(
    *,
    server_path: str = DEFAULT_SERVER,
    python_bin: str = DEFAULT_PYTHON,
    pg_dsn: str | None = None,
    read_all_docs: bool = True,
) -> dict[str, Any]:
    env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    if pg_dsn:
        env["MCP_PG_DSN"] = pg_dsn

    params = StdioServerParameters(command=python_bin, args=[server_path], env=env)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            tools_resp = await session.list_tools()
            resources_resp = await session.list_resources()
            templates_resp = await session.list_resource_templates()
            prompts_resp = await session.list_prompts()

            resources: list[dict[str, Any]] = []
            for res in resources_resp.resources:
                uri = str(res.uri)
                entry: dict[str, Any] = {
                    "uri": uri,
                    "name": res.name,
                    "description": res.description or "",
                    "mime_type": getattr(res, "mime_type", None) or getattr(res, "mimeType", "") or "",
                }
                if read_all_docs and uri.startswith("docs://"):
                    content_resp = await session.read_resource(res.uri)
                    entry["content"] = _bound_text(
                        _extract_content_text(list(content_resp.contents))
                    )
                resources.append(entry)

            templates = [
                {
                    "uri_template": getattr(tpl, "uri_template", None)
                    or getattr(tpl, "uriTemplate", "")
                    or "",
                    "name": tpl.name,
                    "description": tpl.description or "",
                    "mime_type": getattr(tpl, "mime_type", None)
                    or getattr(tpl, "mimeType", "")
                    or "",
                }
                for tpl in getattr(templates_resp, "resource_templates", None) or getattr(templates_resp, "resourceTemplates", [])
            ]

            prompts = [
                {
                    "name": p.name,
                    "description": p.description or "",
                    "arguments": [
                        {
                            "name": arg.name,
                            "required": bool(getattr(arg, "required", False)),
                            "description": getattr(arg, "description", "") or "",
                        }
                        for arg in (p.arguments or [])
                    ],
                }
                for p in prompts_resp.prompts
            ]

            return {
                "tools": [t.name for t in tools_resp.tools],
                "resources": resources,
                "resource_templates": templates,
                "prompts": prompts,
            }


async def run_mcp_agent(
    prompt: str,
    *,
    server_path: str = DEFAULT_SERVER,
    python_bin: str = DEFAULT_PYTHON,
    model: str = DEFAULT_MODEL,
    max_turns: int = 6,
    pg_dsn: str | None = None,
    mcp_prompt_name: str | None = "incident_triage",
    mcp_prompt_args: dict[str, str] | None = None,
    preload_docs_resources: bool = True,
) -> str:
    env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    if pg_dsn:
        env["MCP_PG_DSN"] = pg_dsn

    params = StdioServerParameters(command=python_bin, args=[server_path], env=env)
    client = anthropic.Anthropic()

    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            listed_tools = await session.list_tools()
            listed_resources = await session.list_resources()
            known_uris = {str(r.uri) for r in listed_resources.resources}

            resource_context_lines: list[str] = []
            for r in listed_resources.resources:
                uri = str(r.uri)
                line = f"- {uri} ({r.name})"
                if preload_docs_resources and uri.startswith("docs://"):
                    res_data = await session.read_resource(r.uri)
                    text = _bound_text(_extract_content_text(list(res_data.contents)))
                    line += f"\n  Content:\n  " + text.replace("\n", "\n  ")
                resource_context_lines.append(line)

            prompt_seed = ""
            if mcp_prompt_name:
                try:
                    prompt_seed = await _fetch_prompt_text(
                        session,
                        mcp_prompt_name,
                        mcp_prompt_args or {},
                    )
                except Exception as exc:  # noqa: BLE001
                    prompt_seed = f"(Could not fetch prompt '{mcp_prompt_name}': {exc})"

            claude_tools = _mcp_tools_to_claude(
                listed_tools.tools,
                include_resource_reader=bool(known_uris),
            )

            user_sections: list[str] = []
            if prompt_seed:
                user_sections.append(f"MCP Prompt ({mcp_prompt_name}):\n{prompt_seed}")
            if resource_context_lines:
                user_sections.append(
                    "Discovered MCP Resources:\n" + "\n".join(resource_context_lines)
                )
            if prompt:
                user_sections.append(f"Task:\n{prompt}")

            messages: list[dict[str, Any]] = [
                {"role": "user", "content": "\n\n".join(user_sections)}
            ]
            system_prompt = (
                "You are an engineering assistant connected to an MCP server. "
                "Use MCP tools and read_mcp_resource for docs and read-only SQL queries. "
                "Never assume a write succeeded; surface tool errors accurately."
            )

            for _ in range(max_turns):
                response = client.messages.create(
                    model=model,
                    max_tokens=1500,
                    system=system_prompt,
                    tools=claude_tools,
                    messages=messages,
                )
                messages.append({"role": "assistant", "content": response.content})

                tool_blocks = [
                    block for block in response.content if getattr(block, "type", None) == "tool_use"
                ]
                if response.stop_reason != "tool_use" or not tool_blocks:
                    return "\n".join(
                        block.text
                        for block in response.content
                        if getattr(block, "type", None) == "text"
                    ).strip()

                tool_results: list[dict[str, Any]] = []
                for block in tool_blocks:
                    tool_input = block.input or {}
                    if block.name == RESOURCE_TOOL_NAME:
                        uri = str(tool_input.get("uri", ""))
                        if uri not in known_uris:
                            tool_results.append(
                                {
                                    "type": "tool_result",
                                    "tool_use_id": block.id,
                                    "content": f"Unknown or unadvertised resource URI: {uri}",
                                    "is_error": True,
                                }
                            )
                            continue
                        try:
                            res_data = await session.read_resource(uri)
                            output_text = _bound_text(
                                _extract_content_text(list(res_data.contents))
                            )
                            is_error = False
                        except Exception as exc:  # noqa: BLE001
                            output_text = f"Failed to read resource '{uri}': {exc}"
                            is_error = True
                    else:
                        call_result = await session.call_tool(block.name, tool_input)
                        is_error = bool(getattr(call_result, "is_error", getattr(call_result, "isError", False)))
                        output_text = _extract_content_text(list(call_result.content))
                        if is_error and not output_text:
                            output_text = f"MCP tool '{block.name}' failed without an error message."

                    tool_results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": block.id,
                            "content": output_text,
                            "is_error": is_error,
                        }
                    )

                messages.append({"role": "user", "content": tool_results})

    return "Stopped: reached max_turns without a final answer."


def _parse_kv_args(pairs: list[str]) -> dict[str, str]:
    parsed: dict[str, str] = {}
    for pair in pairs:
        if "=" not in pair:
            raise ValueError(f"Expected KEY=VALUE for --prompt-arg, got: {pair}")
        k, v = pair.split("=", 1)
        parsed[k.strip()] = v
    return parsed


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run Day 2 Claude loop over Day 3 MCP server (tools, resources, prompts)."
    )
    parser.add_argument(
        "prompt",
        nargs="*",
        default=["Summarize SLA and refund policy and list open tickets with tiers."],
        help="Task prompt to append after the MCP prompt template.",
    )
    parser.add_argument("--inspect", action="store_true", help="Print tools, resources, prompts.")
    parser.add_argument("--no-preload-docs", action="store_true", help="Skip reading docs:// upfront.")
    parser.add_argument("--prompt-name", default="incident_triage", help="MCP prompt name to fetch.")
    parser.add_argument(
        "--prompt-arg",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="Argument passed to session.get_prompt (repeatable).",
    )
    parser.add_argument("--server", default=DEFAULT_SERVER, help="Path to MCP server.py")
    parser.add_argument("--python", dest="python_bin", default=DEFAULT_PYTHON, help="Python binary")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="Anthropic model ID")
    parser.add_argument("--max-turns", type=int, default=6, help="Max tool-calling turns")
    parser.add_argument("--pg-dsn", default=os.getenv("MCP_PG_DSN"), help="Optional Postgres DSN")
    return parser.parse_args()


if __name__ == "__main__":
    args = _parse_args()
    if args.inspect:
        summary = asyncio.run(
            inspect_mcp_server(
                server_path=args.server,
                python_bin=args.python_bin,
                pg_dsn=args.pg_dsn,
                read_all_docs=not args.no_preload_docs,
            )
        )
        print(json.dumps(summary, indent=2))
    else:
        prompt_args = _parse_kv_args(args.prompt_arg)
        answer = asyncio.run(
            run_mcp_agent(
                " ".join(args.prompt),
                server_path=args.server,
                python_bin=args.python_bin,
                model=args.model,
                max_turns=args.max_turns,
                pg_dsn=args.pg_dsn,
                mcp_prompt_name=args.prompt_name or None,
                mcp_prompt_args=prompt_args,
                preload_docs_resources=not args.no_preload_docs,
            )
        )
        print(answer)