import anthropic
from dotenv import load_dotenv

from shared import runs

load_dotenv()

MODELS = {"haiku": "claude-haiku-5-5", "sonnet": "claude-sonnet-5-6", "opus": "claude-opus-5-6"}
PRICES = {"claude-sonnet-5-6": {"input": 2, "cache_write": 2.50, "cache_read": 0.10, "output": 10},
          "claude-opus-5-6": {"input": 4, "cache_write": 5, "cache_read": 0.20, "output": 20}}
SEARCH_PRICE = 0.01
SHOW_NOTES = {"thinking": {"type": "adaptive", "display": "updates"}, "extra_headers": {"anthropic-beta": "thinking-display-updates-2026-08-18"}}


def token_cost(model, usage):
    price = PRICES[model]
    return (usage.input_tokens * price["input"] + (usage.cache_creation_input_tokens or 0) * price["cache_write"]
            + (usage.cache_read_input_tokens or 0) * price["cache_read"] + usage.output_tokens * price["output"]) / 1_000_000


class Budget:
    def __init__(self, limit=None):
        self.limit = limit
        self.cost = 0
        self.client = anthropic.Anthropic()

    def used_up(self):
        return self.limit is not None and self.cost >= self.limit

    def ask(self, step, item, model=MODELS["haiku"], **params):
        message, _ = runs.ask(self.client, step, item, self.add_cost, model=model, **params)
        return message

    def add_cost(self, message):
        searches = message.usage.server_tool_use.web_search_requests if message.usage.server_tool_use else 0
        saved = runs.here().extra
        if saved["model"] in PRICES:
            saved["cost"] = token_cost(saved["model"], message.usage)
        saved["cost"] += searches * SEARCH_PRICE
        self.cost += saved["cost"]
        return message


class Agent:
    def __init__(self, name, system, toolbox, budget, model="haiku"):
        self.name = name
        self.system = system
        self.toolbox = toolbox
        self.budget = budget
        self.model = MODELS[model]

    def use_tool(self, call, why):
        print(f"  -> {call.name} {str(call.input)[:150]}", flush=True)
        answer = {"type": "tool_result", "tool_use_id": call.id}
        try:
            with runs.step(call.name, str(call.input)[:500], kind="tool"):
                runs.note(why=why)
                result = self.toolbox.call(call.name, call.input)
        except Exception as error:
            print(f"     failed: {str(error)[:150]}", flush=True)
            return {**answer, "content": str(error)[:500], "is_error": True}
        print("     " + result.split("\n")[0][:150], flush=True)
        return {**answer, "content": result}

    def work(self, goal, max_rounds):
        messages = [{"role": "user", "content": goal}]
        extra = {} if self.model == MODELS["haiku"] else SHOW_NOTES
        for number in range(1, max_rounds + 1):
            if self.budget.used_up():
                return f"the ${self.budget.limit:.2f} limit"
            message = self.budget.ask(f"{self.name} decides", f"round {number}", self.model, max_tokens=8000, system=self.system, messages=messages,
                                      tools=self.toolbox.tools, output_config={"effort": "medium"}, cache_control={"type": "ephemeral"}, **extra)
            notes = [block.text if block.type == "text" else block.thinking for block in message.content if block.type in ("text", "thinking")]
            said = " ".join(note.strip() for note in notes if note.strip())
            if said:
                print(f"\n[{number}] {said}", flush=True)
            if message.stop_reason != "tool_use":
                return message.stop_reason
            messages.append({"role": "assistant", "content": message.content})
            messages.append({"role": "user", "content": [self.use_tool(block, said) for block in message.content if block.type == "tool_use"]})
        return f"{max_rounds} rounds"