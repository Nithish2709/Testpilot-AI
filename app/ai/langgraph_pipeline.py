"""LangGraph orchestration connecting all seven TestPilot AI agents via the central AIGateway."""

from typing import Any, Dict, List, Optional, TypedDict
from langgraph.graph import END, START, StateGraph
from app.ai.agents import (
    ApplicationExplorerAgent,
    PersonaGeneratorAgent,
    ReportGeneratorAgent,
    RequirementAnalyzerAgent,
    ResultAnalyzerAgent,
    TestCoordinatorAgent,
    WorkflowGeneratorAgent,
)
from app.ai.gateway.exceptions import GatewayError
from app.ai.gateway.router import AIGateway, get_ai_gateway


class TestPilotGraphState(TypedDict, total=False):
    project_id: str
    application_url: str
    feature_descriptions: str
    expected_behaviour: str
    requirements: Dict[str, Any]
    application_structure: Dict[str, Any]
    personas: List[Dict[str, Any]]
    workflows: List[Dict[str, Any]]
    test_configuration: Dict[str, Any]
    execution_plan: Dict[str, Any]
    execution_results: Dict[str, Any]
    failure_analysis: Dict[str, Any]
    final_report: Dict[str, Any]
    agent_traces: List[Dict[str, Any]]
    errors: List[Dict[str, Any]]


def _append_trace(state: TestPilotGraphState, trace: Dict[str, Any]) -> List[Dict[str, Any]]:
    traces = list(state.get("agent_traces") or [])
    traces.append(trace)
    return traces


def _append_error(state: TestPilotGraphState, agent_name: str, exc: Exception) -> List[Dict[str, Any]]:
    errors = list(state.get("errors") or [])
    errors.append(
        {
            "agent": agent_name,
            "error_type": type(exc).__name__,
            "error_code": getattr(exc, "error_code", "AGENT_EXECUTION_ERROR"),
            "message": str(exc),
        }
    )
    return errors


def build_planning_graph(gateway: Optional[AIGateway] = None):
    """Build LangGraph workflow for Requirement Analysis -> Exploration & Personas -> Workflows -> Plan."""
    gw = gateway or get_ai_gateway()
    req_agent = RequirementAnalyzerAgent(gw)
    exp_agent = ApplicationExplorerAgent(gw)
    per_agent = PersonaGeneratorAgent(gw)
    wf_agent = WorkflowGeneratorAgent(gw)
    coord_agent = TestCoordinatorAgent(gw)

    async def node_analyze_requirements(state: TestPilotGraphState) -> Dict[str, Any]:
        try:
            res = await req_agent.run(
                state.get("feature_descriptions", ""),
                state.get("expected_behaviour", ""),
            )
            return {
                "requirements": res["output"],
                "agent_traces": _append_trace(state, res["telemetry"]),
            }
        except GatewayError as exc:
            return {"errors": _append_error(state, req_agent.agent_name, exc)}

    async def node_explore_application(state: TestPilotGraphState) -> Dict[str, Any]:
        if state.get("errors"):
            return {}
        try:
            res = await exp_agent.run(
                state.get("application_url", ""),
                state.get("requirements") or {},
            )
            return {
                "application_structure": res["output"],
                "agent_traces": _append_trace(state, res["telemetry"]),
            }
        except GatewayError as exc:
            return {"errors": _append_error(state, exp_agent.agent_name, exc)}

    async def node_generate_personas(state: TestPilotGraphState) -> Dict[str, Any]:
        if state.get("errors"):
            return {}
        try:
            reqs = state.get("requirements") or {}
            roles = reqs.get("roles") or ["end_user"]
            res = await per_agent.run(roles, reqs)
            personas = (res["output"] or {}).get("personas", [])
            return {
                "personas": personas,
                "agent_traces": _append_trace(state, res["telemetry"]),
            }
        except GatewayError as exc:
            return {"errors": _append_error(state, per_agent.agent_name, exc)}

    async def node_generate_workflows(state: TestPilotGraphState) -> Dict[str, Any]:
        if state.get("errors"):
            return {}
        try:
            res = await wf_agent.run(
                state.get("personas") or [],
                state.get("application_structure") or {},
                state.get("requirements") or {},
            )
            workflows = (res["output"] or {}).get("workflows", [])
            return {
                "workflows": workflows,
                "agent_traces": _append_trace(state, res["telemetry"]),
            }
        except GatewayError as exc:
            return {"errors": _append_error(state, wf_agent.agent_name, exc)}

    async def node_coordinate_plan(state: TestPilotGraphState) -> Dict[str, Any]:
        if state.get("errors"):
            return {}
        try:
            res = await coord_agent.run(
                state.get("workflows") or [],
                state.get("test_configuration") or {"virtual_users": 10},
            )
            return {
                "execution_plan": res["output"],
                "agent_traces": _append_trace(state, res["telemetry"]),
            }
        except GatewayError as exc:
            return {"errors": _append_error(state, coord_agent.agent_name, exc)}

    graph = StateGraph(TestPilotGraphState)
    graph.add_node("requirement_analyzer", node_analyze_requirements)
    graph.add_node("application_explorer", node_explore_application)
    graph.add_node("persona_generator", node_generate_personas)
    graph.add_node("workflow_generator", node_generate_workflows)
    graph.add_node("test_coordinator", node_coordinate_plan)

    graph.add_edge(START, "requirement_analyzer")
    graph.add_edge("requirement_analyzer", "application_explorer")
    graph.add_edge("application_explorer", "persona_generator")
    graph.add_edge("persona_generator", "workflow_generator")
    graph.add_edge("workflow_generator", "test_coordinator")
    graph.add_edge("test_coordinator", END)

    return graph.compile()


def build_reporting_graph(gateway: Optional[AIGateway] = None):
    """Build LangGraph workflow for Result Analyzer -> Report Generator."""
    gw = gateway or get_ai_gateway()
    analyzer_agent = ResultAnalyzerAgent(gw)
    reporter_agent = ReportGeneratorAgent(gw)

    async def node_analyze_results(state: TestPilotGraphState) -> Dict[str, Any]:
        try:
            res = await analyzer_agent.run(state.get("execution_results") or {})
            return {
                "failure_analysis": res["output"],
                "agent_traces": _append_trace(state, res["telemetry"]),
            }
        except GatewayError as exc:
            return {"errors": _append_error(state, analyzer_agent.agent_name, exc)}

    async def node_generate_report(state: TestPilotGraphState) -> Dict[str, Any]:
        if state.get("errors"):
            return {}
        try:
            res = await reporter_agent.run(
                state.get("failure_analysis") or {},
                state.get("execution_results") or {},
            )
            return {
                "final_report": res["output"],
                "agent_traces": _append_trace(state, res["telemetry"]),
            }
        except GatewayError as exc:
            return {"errors": _append_error(state, reporter_agent.agent_name, exc)}

    graph = StateGraph(TestPilotGraphState)
    graph.add_node("result_analyzer", node_analyze_results)
    graph.add_node("report_generator", node_generate_report)

    graph.add_edge(START, "result_analyzer")
    graph.add_edge("result_analyzer", "report_generator")
    graph.add_edge("report_generator", END)

    return graph.compile()
