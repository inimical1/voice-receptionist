"""Interactive terminal chat interface for the voice receptionist."""
import datetime
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

from receptionist.agent import run_agent_turn
from receptionist.config import load_business_config
from receptionist.llm import LLMClient, LLMError
from receptionist.prompts import build_system_prompt


def print_tool_log(name: str, arguments: str, result: str) -> None:
    # Prints the tool invocation details and its execution result on separate lines.
    print(f"  [Tool Call]   {name}({arguments})")
    print(f"  [Tool Result] {result}")


def start_chat() -> None:
    # Runs the main interactive terminal dialogue loop with the caller.
    config_path = Path(__file__).parent.parent / "config" / "businesses" / "salon.yaml"
    config = load_business_config(config_path)

    # Real clock is read here to ground relative dates in the business timezone
    now = datetime.datetime.now(tz=ZoneInfo(config.business.timezone))

    client = LLMClient()
    system_prompt = build_system_prompt(config, now)
    messages: list[dict] = [{"role": "system", "content": system_prompt}]

    print("==================================================")
    print(f" Welcome to {config.business.name} Receptionist ")
    print(" Type 'exit' or press Ctrl+C to quit.")
    print("==================================================\n")

    while True:
        try:
            user_input = input("Caller: ").strip()
        except (KeyboardInterrupt, EOFError):
            print("\nCall ended. Goodbye!")
            sys.exit(0)

        if not user_input:
            continue
        if user_input.lower() in {"exit", "quit"}:
            print("Call ended. Goodbye!")
            break

        messages.append({"role": "user", "content": user_input})

        try:
            reply, messages = run_agent_turn(
                messages,
                client,
                config,
                now,
                on_tool_call=print_tool_log,
            )
            print(f"Receptionist: {reply}\n")
        except LLMError as exc:
            print(f"[Error communicating with LLM]: {exc}\n")


if __name__ == "__main__":
    start_chat()
