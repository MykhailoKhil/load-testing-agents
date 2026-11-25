from typing import Optional, TypedDict

from langgraph.graph import END, StateGraph

from app.agents.openapi import openapi_agent
from app.agents.requirements import requirements_agent
from app.agents.test_designer import test_designer_agent
from app.ai.client import LLM


class PerformanceState(TypedDict):
    run_id: str
    jira_issue: str
    issue_text: str
    context_text: Optional[str]
    requirements: Optional[dict]
    openapi_notes: Optional[list]
    test_plan: Optional[dict]


def build_graph(llm: LLM):
    # shortcut: stops at the plan; plan approval is the REST API. No checkpointer yet,
    # add the Postgres one + interrupt() when Script Generator / Execution join the graph.
    g = StateGraph(PerformanceState)
    g.add_node("requirements", lambda s: requirements_agent(s, llm))
    g.add_node("openapi", openapi_agent)
    g.add_node("designer", lambda s: test_designer_agent(s, llm))
    g.set_entry_point("requirements")
    g.add_edge("requirements", "openapi")
    g.add_edge("openapi", "designer")
    g.add_edge("designer", END)
    return g.compile()
