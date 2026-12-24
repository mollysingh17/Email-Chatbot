from agent.loop import Agent


def ask(question):
    return input(f"\n{question} (y/n) ").strip().lower() in ("y", "yes")


def chat():
    agent = Agent(ask)
    print("Ask me anything about your jobs, or tell me what to run. Type quit to stop.")
    while True:
        try:
            text = input("\nyou: ").strip()
        except (KeyboardInterrupt, EOFError):
            break
        if text.lower() in ("quit", "exit"):
            break
        if text:
            print(f"\nagent: {agent.reply(text)}")
    print(f"\nThis chat cost about ${agent.cost:.4f}")


if __name__ == "__main__":
    chat()
