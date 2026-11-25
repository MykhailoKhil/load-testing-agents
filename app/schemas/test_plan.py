from pydantic import BaseModel, Field

from app.schemas.execution_spec import TestType, WorkloadStage


class TestPlanSchema(BaseModel):
    """What the Test Designer LLM returns. Turned into a TestRunSpec by code, not by the LLM."""

    __test__ = False

    test_type: TestType
    stages: list[WorkloadStage] = Field(min_length=1)
    workers: int = Field(gt=0)
    rationale: str = ""
