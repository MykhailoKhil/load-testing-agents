from pydantic import BaseModel, Field


class AnalysisSchema(BaseModel):
    """LLM output: wording only. Findings and numbers come from code."""

    summary: str = Field(max_length=1500)
    next_experiments: list[str] = Field(default_factory=list, max_length=5)
