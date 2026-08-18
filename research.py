from __future__ import annotations

# Python
import asyncio
import json
import os
from typing import TYPE_CHECKING

# Open AI
from openai import AsyncOpenAI

# Resonate HQ
from resonate.resonate import Resonate

if TYPE_CHECKING:
    from resonate.context import Context

# --- Tool Definitions ---
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "research",
            "description": "Research a given topic",
            "parameters": {
                "type": "object",
                "properties": {
                    "topic": {
                        "type": "string",
                        "description": "The topic to research"
                    }
                },
                "required": ["topic"]
            }
        }
    }
]

SYSTEM_PROMPT = """
You are a recursive research agent.

When given a broad or high-level topic, break it down into 2–3 semantically meaningful subtopics and call the "research" tool for each one individually.

Do not call the research tool if the topic is already well understood or deeply specific. Instead, summarize the topic directly instead of calling the tool.

Always respond with either:
1. A summary paragraph of the topic, or
2. One or more tool calls, each with a single subtopic to be researched.

Be concise and respond in plain English. Avoid repeating the topic verbatim in the subtopics.
"""


async def prompt(ctx: Context, messages: list, has_tool_access: bool) -> dict:
    # The OpenAI client lives in the ephemeral world: it is not serializable and
    # must not be captured in durable state. Resonate injects it by type.
    aiclient = ctx.get_dependency(AsyncOpenAI)

    params = {
        "model": "gpt-5",
        "messages": messages,
    }

    if has_tool_access:
        params["tools"] = TOOLS

    response = await aiclient.chat.completions.create(**params)
    return response.choices[0].message.model_dump(exclude_none=True)


async def research(ctx: Context, topic: str, depth: int) -> str:

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": f"Research {topic}"}
    ]

    while True:
        # Prompt the LLM
        # Only allow tool access if depth > 0
        message = await ctx.run(prompt, messages, depth > 0)

        messages.append(message)

        # Handle parallel tool calls by recursively starting the deep research agent
        # and subsequently awaiting the results.
        #
        # ctx.run() returns immediately with a future, so every subtopic is in
        # flight before the first one is awaited -- the subtopics are researched
        # concurrently, not one after another.
        if message.get("tool_calls"):
            futures = []
            for tool_call in message["tool_calls"]:
                tool_name = tool_call["function"]["name"]
                tool_args = json.loads(tool_call["function"]["arguments"])
                if tool_name == "research":
                    future = ctx.run(research, tool_args["topic"], depth - 1)
                    futures.append((tool_call, future))
            for (tool_call, future) in futures:
                result = await future
                messages.append({"role": "tool", "tool_call_id": tool_call["id"], "content": result})
        else:
            return message.get("content")


async def main() -> None:
    aiclient = AsyncOpenAI(
        api_key=os.environ.get("OPENAI_API_KEY"),
        base_url=os.environ.get("OPENAI_BASE_URL"),
    )

    r = Resonate(url=os.environ.get("RESONATE_URL", "http://localhost:8001"))
    r.with_dependency(aiclient)
    r.register(research)
    r.register(prompt)

    try:
        # Run the research
        result = await r.run("research.1", research, "What are distributed systems", 1).result()
        print(result)
    finally:
        await r.stop()


if __name__ == "__main__":
    asyncio.run(main())
