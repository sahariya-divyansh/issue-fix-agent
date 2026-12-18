"""Chat client for OpenAI-compatible endpoints, with function (tool) calling.

Works with Ollama (llama3.1, qwen2.5-coder and other models with tool support),
vLLM, LM Studio, Groq, Together, OpenRouter, OpenAI, and similar servers.

    LLM_BASE_URL   default http://localhost:11434/v1
    LLM_MODEL      default qwen2.5-coder:7b
    LLM_API_KEY    optional
"""

import json
import os
from dataclasses import dataclass, field

from .http import request_json


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict
    raw_arguments: str = ""
    parse_error: str | None = None


@dataclass
class Reply:
    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    message: dict = field(default_factory=dict)   # the assistant message, to append to the history


def _parse_args(raw):
    if isinstance(raw, dict):     # some servers already decode the JSON
        return raw, json.dumps(raw), None
    try:
        value = json.loads(raw or "{}")
        if not isinstance(value, dict):
            return {}, raw, "arguments must be a JSON object"
        return value, raw, None
    except json.JSONDecodeError as e:
        return {}, raw, f"invalid JSON in arguments: {e}"


class ChatClient:
    def __init__(self, model=None, base_url=None, api_key=None, temperature=0.0, max_tokens=4096, timeout=300):
        self.model = model or os.getenv("LLM_MODEL", "qwen2.5-coder:7b")
        self.base_url = (base_url or os.getenv("LLM_BASE_URL") or "http://localhost:11434/v1").rstrip("/")
        self.api_key = api_key or os.getenv("LLM_API_KEY")
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.timeout = timeout

    def chat(self, messages: list[dict], tools: list[dict] | None = None) -> Reply:
        payload = {"model": self.model, "messages": messages, "temperature": self.temperature,
                   "max_tokens": self.max_tokens}
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        data = request_json("POST", f"{self.base_url}/chat/completions", payload, headers, self.timeout)
        msg = data["choices"][0]["message"]

        calls = []
        for i, tc in enumerate(msg.get("tool_calls") or []):
            fn = tc.get("function", {})
            args, raw, err = _parse_args(fn.get("arguments"))
            calls.append(ToolCall(id=tc.get("id") or f"call_{i}", name=fn.get("name", ""), arguments=args,
                                  raw_arguments=raw, parse_error=err))

        # echo the assistant turn back exactly as the API expects it
        message = {"role": "assistant", "content": msg.get("content") or ""}
        if calls:
            message["tool_calls"] = [
                {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": c.raw_arguments}}
                for c in calls
            ]
        return Reply(content=msg.get("content") or "", tool_calls=calls, message=message)
