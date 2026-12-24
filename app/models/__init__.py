"""TestPilot AI ORM Models — Reconciled Relational Entities."""

from app.models.User import User
from app.models.Project import Project
from app.models.Application import Application
from app.models.Requirement import Requirement
from app.models.Persona import Persona
from app.models.Workflow import Workflow
from app.models.WorkflowVersion import WorkflowVersion
from app.models.WorkflowExecution import WorkflowExecution
from app.models.RequirementWorkflow import RequirementWorkflow
from app.models.PersonaWorkflow import PersonaWorkflow
from app.models.TestConfiguration import TestConfiguration
from app.models.TestRun import TestRun
from app.models.SimulationTask import SimulationTask
from app.models.TestResult import TestResult
from app.models.PerformanceMetric import PerformanceMetric
from app.models.Defect import Defect
from app.models.DefectTestResult import DefectTestResult
from app.models.Evidence import Evidence
from app.models.AgentExecution import AgentExecution
from app.models.Report import Report
from app.models.ReportExport import ReportExport
from app.models.TargetAuthorization import TargetAuthorization
from app.models.SecurityAssessment import SecurityAssessment

# Alias for Reconciled Architecture Decision 2
TestConfigurationTemplate = TestConfiguration

__all__ = [
    "User",
    "Project",
    "Application",
    "Requirement",
    "Persona",
    "Workflow",
    "WorkflowVersion",
    "WorkflowExecution",
    "RequirementWorkflow",
    "PersonaWorkflow",
    "TestConfiguration",
    "TestConfigurationTemplate",
    "TestRun",
    "SimulationTask",
    "TestResult",
    "PerformanceMetric",
    "Defect",
    "DefectTestResult",
    "Evidence",
    "AgentExecution",
    "Report",
    "ReportExport",
    "TargetAuthorization",
    "SecurityAssessment",
]
