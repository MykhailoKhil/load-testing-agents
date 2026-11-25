from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.execution.profiles import expand
from app.schemas.execution_spec import TestType, WorkloadStage


class LoadProfile(BaseModel):
    """A named load shape. Code expands it into stages; the numbers are the only freedom."""

    kind: Literal["sine", "spike"]
    base_tps: int = Field(gt=0)
    peak_tps: int = Field(gt=0)
    duration_seconds: int = Field(ge=10, le=7200)
    period_seconds: int | None = Field(default=None, ge=10)  # sine: length of one cycle
    spike_seconds: int | None = Field(default=None, ge=1)  # spike: how long the burst lasts

    @model_validator(mode="after")
    def _consistent(self):
        if self.peak_tps < self.base_tps:
            raise ValueError("peak_tps must be at least base_tps")
        if self.kind == "sine" and not (self.period_seconds and self.period_seconds <= self.duration_seconds):
            raise ValueError("a sine needs period_seconds no longer than duration_seconds")
        if self.kind == "spike" and not (self.spike_seconds and self.spike_seconds < self.duration_seconds):
            raise ValueError("a spike needs spike_seconds shorter than duration_seconds")
        return self

    def stages(self) -> list[WorkloadStage]:
        return [WorkloadStage(**s) for s in expand(self.kind, self.base_tps, self.peak_tps, self.duration_seconds,
                                                   self.period_seconds, self.spike_seconds)]


class TestPlanSchema(BaseModel):
    """What the Test Designer LLM returns. Turned into a TestRunSpec by code, not by the LLM."""

    __test__ = False

    test_type: TestType
    stages: list[WorkloadStage] = Field(default_factory=list)
    profile: LoadProfile | None = None  # when set, it replaces `stages`
    arrival_model: Literal["closed", "open"] = "closed"
    workers: int = Field(gt=0)
    rationale: str = ""

    @model_validator(mode="after")
    def _has_a_load_shape(self):
        if not self.stages and self.profile is None:
            raise ValueError("give stages or a profile")
        return self

    def effective_stages(self) -> list[WorkloadStage]:
        return self.profile.stages() if self.profile else self.stages
