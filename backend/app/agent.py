"""The Pydantic AI agent. Nothing in here knows about tabs, SSE or fan-out."""

import asyncio
from collections.abc import AsyncIterator

from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelRequest, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from .settings import settings


def _last_user_text(messages: list[ModelMessage]) -> str:
    for message in reversed(messages):
        if isinstance(message, ModelRequest):
            for part in reversed(message.parts):  # an unanswered message is merged with the next one
                if isinstance(part, UserPromptPart) and isinstance(part.content, str):
                    return part.content
    return ""


async def _demo_stream(messages: list[ModelMessage], info: AgentInfo) -> AsyncIterator[str]:
    """Fake model: streams a canned answer word by word so multi-tab streaming is easy to observe."""
    prompt = _last_user_text(messages)
    turns = sum(1 for m in messages if isinstance(m, ModelRequest))
    reply = (
        f"**Demo model** (turn {turns}). You said: _{prompt}_\n\n"
        "This answer is streamed token by token from a background task and fanned out by the "
        "thread broker to *every* tab subscribed to this conversation. Open this thread in another "
        "tab while I'm talking: it will catch up on what was already said, then follow along live.\n\n"
        "Set `AGENT_MODEL` (e.g. `openai:gpt-5.2`) and the matching API key to use a real model."
    )
    for word in reply.split(" "):
        await asyncio.sleep(0.06)
        yield word + " "


def _model_from_settings():
    """`AGENT_MODEL` -> model. Besides any Pydantic AI model string, supports:

    - `demo`: fake streaming model, no key needed.
    - `anthropic-foundry:<deployment>`: Claude on Microsoft Foundry. The Foundry client reads
      `ANTHROPIC_FOUNDRY_API_KEY` and `ANTHROPIC_FOUNDRY_RESOURCE` (or `ANTHROPIC_FOUNDRY_BASE_URL`).
    """
    name = settings.agent_model
    if name == "demo":
        return FunctionModel(stream_function=_demo_stream, model_name="demo")
    if name.startswith("anthropic-foundry:"):
        from anthropic import AsyncAnthropicFoundry
        from pydantic_ai.models.anthropic import AnthropicModel
        from pydantic_ai.providers.anthropic import AnthropicProvider

        deployment = name.split(":", 1)[1]
        return AnthropicModel(deployment, provider=AnthropicProvider(anthropic_client=AsyncAnthropicFoundry()))
    return name


def build_agent() -> Agent[None, str]:
    return Agent(_model_from_settings(), instructions=settings.agent_instructions)


agent = build_agent()
