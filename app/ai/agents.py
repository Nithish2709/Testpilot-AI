"""Seven TestPilot AI Agents — all strictly decoupled from concrete LLM providers via AIGateway."""

from typing import Any, Dict, List, Optional, Type
from pydantic import BaseModel, Field
from app.ai.gateway.models import LLMMessage, LLMRequest
from app.ai.gateway.router import AIGateway, get_ai_gateway


# --- Pydantic Structured Output Contracts for Agents ---

class ExtractedRequirementItem(BaseModel):
    title: str
    description: str
    expected_behaviour: str
    priority: str = "medium"


class RequirementAnalysisOutput(BaseModel):
    roles: List[str] = Field(default_factory=list)
    requirements: List[ExtractedRequirementItem] = Field(default_factory=list)
    business_rules: List[str] = Field(default_factory=list)


class ApplicationStructureOutput(BaseModel):
    pages: List[str] = Field(default_factory=list)
    forms: List[str] = Field(default_factory=list)
    api_endpoints: List[str] = Field(default_factory=list)
    notes: str = ""


class GeneratedPersonaItem(BaseModel):
    persona_name: str
    user_role: str
    behaviour_description: str
    traffic_share: float = 0.5


class PersonaGenerationOutput(BaseModel):
    personas: List[GeneratedPersonaItem] = Field(default_factory=list)


class GeneratedWorkflowItem(BaseModel):
    workflow_name: str
    description: str
    steps: List[Dict[str, Any]] = Field(default_factory=list)
    recommended_engine: str = "locust"


class WorkflowGenerationOutput(BaseModel):
    workflows: List[GeneratedWorkflowItem] = Field(default_factory=list)


class ExecutionPlanOutput(BaseModel):
    locust_virtual_users: int = 10
    playwright_virtual_users: int = 0
    schedule_strategy: str = "ramp_up"
    persona_allocations: Dict[str, int] = Field(default_factory=dict)


class ResultAnalysisOutput(BaseModel):
    hypotheses: List[str] = Field(default_factory=list)
    confirmed_patterns: List[str] = Field(default_factory=list)
    severity_assessment: str = "medium"
    recommendations: List[str] = Field(default_factory=list)


class ReportNarrativeOutput(BaseModel):
    executive_summary: str
    key_findings: List[str] = Field(default_factory=list)
    remediation_steps: List[str] = Field(default_factory=list)


# --- Base Agent Using Central AIGateway ---

class BaseTestPilotAgent:
    """Common agent base that routes every LLM operation through AIGateway."""

    agent_name: str
    output_schema: Type[BaseModel]

    def __init__(self, gateway: Optional[AIGateway] = None) -> None:
        self.gateway = gateway or get_ai_gateway()

    async def invoke(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
    ) -> Dict[str, Any]:
        request = LLMRequest(
            messages=[
                LLMMessage(role="system", content=system_prompt),
                LLMMessage(role="user", content=user_prompt),
            ],
            temperature=temperature,
            agent_name=self.agent_name,
        )
        response = await self.gateway.generate_structured(request, self.output_schema)
        return {
            "output": response.parsed_output or {},
            "telemetry": {
                "agent_name": self.agent_name,
                "provider": response.provider,
                "model_id": response.model_id,
                "fallback_used": response.fallback_used,
                "attempts": response.attempts,
                "latency_ms": response.latency_ms,
                "usage": response.usage.model_dump(),
            },
        }


class RequirementAnalyzerAgent(BaseTestPilotAgent):
    agent_name = "Requirement Analyzer"
    output_schema = RequirementAnalysisOutput

    async def run(self, feature_descriptions: str, expected_behaviour: str) -> Dict[str, Any]:
        return await self.invoke(
            system_prompt="You are the TestPilot Requirement Analyzer. Extract structured roles, requirements, and invariants.",
            user_prompt=f"Features:\n{feature_descriptions}\n\nExpected Behaviour:\n{expected_behaviour}",
            temperature=0.1,
        )


class ApplicationExplorerAgent(BaseTestPilotAgent):
    agent_name = "Application Explorer"
    output_schema = ApplicationStructureOutput

    async def run(self, application_url: str, requirements_summary: Dict[str, Any]) -> Dict[str, Any]:
        return await self.invoke(
            system_prompt="You are the TestPilot Application Explorer. Map authorized UI pages, forms, and API routes.",
            user_prompt=f"Authorized URL: {application_url}\nRequirements Context: {requirements_summary}",
            temperature=0.1,
        )


class PersonaGeneratorAgent(BaseTestPilotAgent):
    agent_name = "Persona Generator"
    output_schema = PersonaGenerationOutput

    async def run(self, roles: List[str], requirements_summary: Dict[str, Any]) -> Dict[str, Any]:
        return await self.invoke(
            system_prompt="You are the TestPilot Persona Generator. Create realistic concurrent user personas.",
            user_prompt=f"Roles: {roles}\nRequirements Context: {requirements_summary}",
            temperature=0.4,
        )


class WorkflowGeneratorAgent(BaseTestPilotAgent):
    agent_name = "Workflow Generator"
    output_schema = WorkflowGenerationOutput

    async def run(
        self,
        personas: List[Dict[str, Any]],
        application_structure: Dict[str, Any],
        requirements: Dict[str, Any],
    ) -> Dict[str, Any]:
        return await self.invoke(
            system_prompt="You are the TestPilot Workflow Generator. Produce deterministic executable steps requiring review.",
            user_prompt=(
                f"Personas: {personas}\n"
                f"App Structure: {application_structure}\n"
                f"Requirements: {requirements}"
            ),
            temperature=0.1,
        )


class TestCoordinatorAgent(BaseTestPilotAgent):
    __test__ = False
    agent_name = "Test Coordinator"
    output_schema = ExecutionPlanOutput

    async def run(self, workflows: List[Dict[str, Any]], test_configuration: Dict[str, Any]) -> Dict[str, Any]:
        return await self.invoke(
            system_prompt="You are the TestPilot Test Coordinator. Prepare hybrid Locust/Playwright execution allocation plans.",
            user_prompt=f"Workflows: {workflows}\nConfiguration: {test_configuration}",
            temperature=0.1,
        )


class ResultAnalyzerAgent(BaseTestPilotAgent):
    agent_name = "Result Analyzer"
    output_schema = ResultAnalysisOutput

    async def run(self, execution_results: Dict[str, Any]) -> Dict[str, Any]:
        return await self.invoke(
            system_prompt=(
                "You are the TestPilot Result Analyzer. Propose evidence-grounded root-cause hypotheses; "
                "never claim unverified causes as confirmed facts."
            ),
            user_prompt=f"Execution Metrics and Failures: {execution_results}",
            temperature=0.1,
        )


class ReportGeneratorAgent(BaseTestPilotAgent):
    agent_name = "Report Generator"
    output_schema = ReportNarrativeOutput

    async def run(self, failure_analysis: Dict[str, Any], execution_results: Dict[str, Any]) -> Dict[str, Any]:
        return await self.invoke(
            system_prompt="You are the TestPilot Report Generator. Write concise engineering summaries grounded strictly in metrics.",
            user_prompt=f"Analysis: {failure_analysis}\nMetrics: {execution_results}",
            temperature=0.2,
        )
