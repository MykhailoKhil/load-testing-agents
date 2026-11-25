from app.ai.client import LLM, make_llm
from app.config import settings


class LazyLLM:
    """Builds the real client on first use, so a missing API key fails the one job that needs it, not the request."""

    def __init__(self, build):
        self._build, self._inst = build, None

    def structured_output(self, prompt, schema):
        if self._inst is None:
            self._inst = self._build()
        return self._inst.structured_output(prompt, schema)


def get_llm() -> LLM:
    if settings.FAKE_LLM:  # local demo without an API key
        from app.ai.fake import FakeLLM

        return FakeLLM()
    return LazyLLM(lambda: make_llm(settings.LLM_PROVIDER))
