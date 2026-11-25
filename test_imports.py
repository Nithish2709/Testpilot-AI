import sys
sys.path.insert(0, r'C:\Users\knith\Downloads\All_projects\Testpilot Ai')

# Import each model individually
from app.models.User import User
print('User model OK:', User.__tablename__)

from app.models.Project import Project
print('Project model OK:', Project.__tablename__)

from app.models.Application import Application
print('Application model OK:', Application.__tablename__)

from app.models.Requirement import Requirement
print('Requirement model OK:', Requirement.__tablename__)

from app.models.Persona import Persona
print('Persona model OK:', Persona.__tablename__)

from app.models.Workflow import Workflow
print('Workflow model OK:', Workflow.__tablename__)

from app.models.PersonaWorkflow import PersonaWorkflow
print('PersonaWorkflow model OK:', PersonaWorkflow.__tablename__)

from app.models.TestConfiguration import TestConfiguration
print('TestConfiguration model OK:', TestConfiguration.__tablename__)

from app.models.TestRun import TestRun
print('TestRun model OK:', TestRun.__tablename__)

from app.models.SimulationTask import SimulationTask
print('SimulationTask model OK:', SimulationTask.__tablename__)

from app.models.TestResult import TestResult
print('TestResult model OK:', TestResult.__tablename__)

from app.models.PerformanceMetric import PerformanceMetric
print('PerformanceMetric model OK:', PerformanceMetric.__tablename__)

from app.models.Defect import Defect
print('Defect model OK:', Defect.__tablename__)

from app.models.Evidence import Evidence
print('Evidence model OK:', Evidence.__tablename__)

from app.models.AgentExecution import AgentExecution
print('AgentExecution model OK:', AgentExecution.__tablename__)

from app.models.Report import Report
print('Report model OK:', Report.__tablename__)

print('\nAll 16 models imported successfully!')