"""A stand-in for the OpenRouter client that replays prepared responses."""

import json
from itertools import count

import httpx2
import openai
from openai.types import CompletionUsage
from openai.types.chat import ChatCompletion, ChatCompletionMessage, ChatCompletionMessageFunctionToolCall
from openai.types.chat.chat_completion import Choice
from openai.types.chat.chat_completion_message_function_tool_call import Function

from evals.grade import load_cases

_ids = count(1)


class FakeClient:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls: list[dict] = []
        self.chat = self.completions = self

    def create(self, **request):
        self.calls.append({**request, "messages": list(request["messages"])})
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def _completion(finish_reason, content=None, tool_calls=None):
    message = ChatCompletionMessage.model_construct(role="assistant", content=content, tool_calls=tool_calls)
    return ChatCompletion.model_construct(
        id="gen", object="chat.completion", created=0, model="fake",
        choices=[Choice.model_construct(index=0, finish_reason=finish_reason, message=message)],
        usage=CompletionUsage.model_construct(prompt_tokens=100, completion_tokens=20, total_tokens=120, cost=0.01),
    )


def say(text):
    return _completion("stop", content=text)


def use(*tools):
    """Tool calls. Arguments given as a string are sent as they are, to imitate malformed JSON."""
    calls = [
        ChatCompletionMessageFunctionToolCall.model_construct(
            id=f"tool_{next(_ids)}", type="function",
            function=Function.model_construct(name=name, arguments=args if isinstance(args, str) else json.dumps(args)),
        )
        for name, args in tools
    ]
    return _completion("tool_calls", tool_calls=calls)


def stop(reason):
    return _completion(reason)


def api_error():
    return openai.APIConnectionError(request=httpx2.Request("POST", "https://example.com"))


def status_error(kind, status):
    response = httpx2.Response(status, request=httpx2.Request("POST", "https://example.com"))
    return kind("Error", response=response, body=None)


class AlwaysEscalate(FakeClient):
    """An agent that sends every customer to support staff."""

    def create(self, **request):
        escalated = request["messages"][-1]["role"] == "tool"
        self.responses = [say("Support will help you.") if escalated else use(("escalate", {"summary": "Help"}))]
        return super().create(**request)


def case(id):
    return next(c for c in load_cases() if c.id == id)


def case_for(customer, group):
    return next(c for c in load_cases() if (c.customer, c.group) == (customer, group))


def verdict(**fields):
    return say(json.dumps({"reason": "Because", **fields}))
