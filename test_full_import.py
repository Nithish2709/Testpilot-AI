import sys
sys.path.insert(0, r'C:\Users\knith\Downloads\All_projects\Testpilot Ai')
from app.models.User import User
print('User OK')
from app.models.Project import Project
print('Project OK')
from app.models.Application import Application
print('Application OK')
from app.models.Requirement import Requirement
print('Requirement OK')
from app.models.Persona import Persona
print('Persona OK')
from app.models.Workflow import Workflow
print('Workflow OK')
from app.models.PersonaWorkflow import PersonaWorkflow
print('PersonaWorkflow OK')
from app.models.TestConfiguration import TestConfiguration
print('TestConfiguration OK')
from app.models.TestRun import TestRun
print('TestRun OK')
from app.models.SimulationTask import SimulationTask
print('SimulationTask OK')
from app.models.TestResult import TestResult
print('TestResult OK')
from app.models.PerformanceMetric import PerformanceMetric
print('PerformanceMetric OK')
from app.models.Defect import Defect
print('Defect OK')
from app.models.Evidence import Evidence
print('Evidence OK')
from app.models.AgentExecution import AgentExecution
print('AgentExecution OK')
from app.models.Report import Report
print('Report OK')
print('All 16 models imported successfully!')