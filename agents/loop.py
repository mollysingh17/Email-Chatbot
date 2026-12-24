import os

import anthropic
from dotenv import load_dotenv

from shared import runs

load_dotenv()

MODEL = os.getenv("AGENT_MODEL", "claude-haiku-5-5")
SEARCH_PRICE = 0.01


class Agent:
    def __init__(self, name, system, tools):
        self.name = name
        self.system = system
        self.tools = {tool.name: tool for tool in tools}
        self.client = anthropic.Anthropic()
        self.cost = 0

    def ask(self, step, item, **params):
        message, _ = runs.ask(self.client, step, item, self.add_cost, model=MODEL, **params)
        return message

    def add_cost(self, message):
        searches = message.usage.server_tool_use.web_search_requests if message.usage.server_tool_use else 0
        saved = runs.here().extra
        saved["cost"] = (saved["cost"] or 0) + searches * SEARCH_PRICE
        self.cost += saved["cost"]
        return message

    def use_tool(self, call, why):
        print(f"  -> {call.name} {str(call.input)[:150]}", flush=True)
        answer = {"type": "tool_result", "tool_use_id": call.id}
        try:
            with runs.step(call.name, str(call.input)[:500], kind="tool"):
                runs.note(why=why)
                result = self.tools[call.name].call(call.input)
        except Exception as error:
            print(f"     failed: {runs.explain(error)[:150]}", flush=True)
            return {**answer, "content": runs.explain(error), "is_error": True}
        print("     " + result.split("\n")[0][:150], flush=True)
        return {**answer, "content": result}

    def work(self, goal, max_rounds):
        messages = [{"role": "user", "content": goal}]
        for number in range(1, max_rounds + 1):
            message = self.ask(f"{self.name} decides", f"round {number}", max_tokens=8000, system=self.system, messages=messages,
                               tools=[tool.to_dict() for tool in self.tools.values()], output_config={"effort": "medium"},
                               cache_control={"type": "ephemeral"})
            said = " ".join(block.text.strip() for block in message.content if block.type == "text")
            if said:
                print(f"\n[{number}] {said}", flush=True)
            if message.stop_reason != "tool_use":
                return message.stop_reason
            messages.append({"role": "assistant", "content": message.content})
            messages.append({"role": "user", "content": [self.use_tool(block, said) for block in message.content if block.type == "tool_use"]})
        return "round limit"
