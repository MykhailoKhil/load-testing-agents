import pytest

from app.ai.client import _JSONLLM, make_llm
from app.schemas.requirements import RequirementsSchema


class Scripted(_JSONLLM):
    def __init__(self, replies):
        self.replies = list(replies)

    def _complete(self, prompt):
        return self.replies.pop(0)


def test_fenced_json_is_accepted():
    out = Scripted(['```json\n{"service": "a"}\n```']).structured_output("p", RequirementsSchema)
    assert out.service == "a"


def test_invalid_reply_is_retried_once():
    llm = Scripted(["not json", '{"service": "b"}'])
    assert llm.structured_output("p", RequirementsSchema).service == "b"


def test_two_bad_replies_fail():
    with pytest.raises(ValueError):
        Scripted(["x", "y"]).structured_output("p", RequirementsSchema)


def test_unknown_provider():
    with pytest.raises(ValueError):
        make_llm("nope")
