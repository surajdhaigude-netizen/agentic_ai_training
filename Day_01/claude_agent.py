import os
import json
from dotenv import load_dotenv
import anthropic

load_dotenv()
client = anthropic.Anthropic()  # Automatically reads ANTHROPIC_API_KEY
MODEL = "claude-sonnet-5-5"  # Replace with any current Claude model you have access to

# 1. Define the actual Python tools
def get_weather(city: str) -> str:
    # Mock data for Day 1 so you focus on the loop, not external APIs
    mock_data = {
        "pune": "28°C, partly cloudy",
        "mumbai": "31°C, humid",
        "delhi": "20°C, hazy",
    }
    return mock_data.get(city.lower(), f"No weather data found for {city}.")

def calculate(expression: str) -> str:
    allowed = set("0123456789+-*/(). ")
    if not set(expression).issubset(allowed):
        return "Error: Only basic arithmetic operators are allowed."
    try:
        return str(eval(expression))
    except Exception as e:
        return f"Math error: {e}"

# 2. Define the JSON schemas Claude sees
TOOLS = [
    {
        "name": "get_weather",
        "description": "Get the current weather for a given city.",
        "input_schema": {
            "type": "object",
            "properties": {
                "city": {
                    "type": "string",
                    "description": "The city name, e.g., Pune, Mumbai, Delhi."
                }
            },
            "required": ["city"],
        },
    },
    {
        "name": "calculate",
        "description": "Evaluate a basic arithmetic expression (e.g., '(28 * 9/5) + 32').",
        "input_schema": {
            "type": "object",
            "properties": {
                "expression": {
                    "type": "string",
                    "description": "The math expression to evaluate."
                }
            },
            "required": ["expression"],
        },
    },
]

# 3. Map tool names to Python functions
TOOL_DISPATCH = {
    "get_weather": get_weather,
    "calculate": calculate,
}

def execute_tool(name: str, args: dict) -> str:
    fn = TOOL_DISPATCH.get(name)
    if not fn:
        return json.dumps({"error": f"Unknown tool: {name}"})
    try:
        return str(fn(**args))
    except Exception as e:
        return json.dumps({"error": str(e)})

# 4. The raw Agent Loop (Perceive -> Reason -> Act -> Observe)
def run_agent(user_prompt: str, max_turns: int = 8):
    messages = [{"role": "user", "content": user_prompt}]

    for turn in range(1, max_turns + 1):
        print(f"\n--- Turn {turn} ---")
        response = client.messages.create(
            model=MODEL,
            max_tokens=1024,
            system="You are a helpful CLI assistant. Use tools when needed to answer accurately.",
            tools=TOOLS,
            messages=messages,
        )

        # Always append the assistant's exact response content to history
        messages.append({"role": "assistant", "content": response.content})

        # If Claude is done calling tools, print its final answer and exit the loop
        if response.stop_reason != "tool_use":
            for block in response.content:
                if block.type == "text":
                    print(f"\nAgent: {block.text}")
            return

        # Otherwise, execute every tool_use block Claude requested
        tool_results = []
        for block in response.content:
            if block.type == "tool_use":
                print(f"[Act] Calling {block.name}({block.input})")
                result = execute_tool(block.name, block.input)
                print(f"[Observe] Result: {result}")
                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": result,
                })

        # Feed the tool outputs back to Claude as a user message
        messages.append({"role": "user", "content": tool_results})

    print("\nStopped: reached max_turns limit.")

if __name__ == "__main__":
    print("CLI Agent ready. Type 'exit' to quit.")
    while True:
        query = input("\nYou: ").strip()
        if query.lower() in {"exit", "quit"}:
            break
        if query:
            run_agent(query)