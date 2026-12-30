import functools
import sys
import tomllib
from pathlib import Path

import anyio
from mcp import Client
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from agents.loop import Budget
from fresh_jobs.store import connect
from shared import runs
from tools.companies import Companies
from tools.places import Places

ACCESS = Path(__file__).parent / "access.toml"


def allowed_tools(agent):
    access = tomllib.loads(ACCESS.read_text(encoding="utf-8-sig"))
    if agent not in access:
        raise SystemExit(f"{agent} isn't in tools/access.toml, so it can't use any tools")
    return access[agent]["tools"]


def one_at_a_time(tool):
    @functools.wraps(tool)
    async def run(*args, **kwargs):
        try:
            return tool(*args, **kwargs)
        except Exception as error:
            raise ToolError(str(error) if isinstance(error, ValueError) else runs.explain(error))
    return run


def build(agent, companies):
    places = Places(companies)
    every = {tool.__name__: tool for tool in (
        places.job_emails, places.free_list, places.hacker_news, places.find_repos, places.read_repo,
        companies.search_web, companies.open_page, companies.investigate, companies.save_find)}
    server = MCPServer(agent, log_level="ERROR")
    for name in allowed_tools(agent):
        if name not in every:
            raise SystemExit(f"tools/access.toml gives {agent} a tool that doesn't exist: {name}")
        server.add_tool(one_at_a_time(every[name]), structured_output=False)
    return server


class Toolbox:
    def __init__(self, server):
        self.server = server
        self.tools = anyio.run(self.ask_for_tools)

    async def ask_for_tools(self):
        async with Client(self.server) as client:
            listed = await client.list_tools()
        return [{"name": tool.name, "description": tool.description, "input_schema": tool.input_schema} for tool in listed.tools]

    async def ask_to_run(self, name, values):
        async with Client(self.server) as client:
            return await client.call_tool(name, values)

    def call(self, name, values):
        result = anyio.run(self.ask_to_run, name, values)
        text = "\n".join(block.text for block in result.content if block.type == "text")
        if result.is_error:
            raise RuntimeError(text)
        return text


if __name__ == "__main__":
    from agents.discovery import make_tables
    db = connect()
    make_tables(db)
    build(sys.argv[1] if len(sys.argv) > 1 else "", Companies(db, Budget(), max_searches=5)).run()