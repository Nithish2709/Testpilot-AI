#!/usr/bin/env python3
import ast
import os

base = r'C:\Users\knith\Downloads\All_projects\Testpilot Ai'
model_files = [
    'app/models/User.py',
    'app/models/Project.py',
    'app/models/Application.py',
    'app/models/Requirement.py',
    'app/models/Persona.py',
    'app/models/Workflow.py',
    'app/models/PersonaWorkflow.py',
    'app/models/TestConfiguration.py',
    'app/models/TestRun.py',
    'app/models/SimulationTask.py',
    'app/models/TestResult.py',
    'app/models/PerformanceMetric.py',
    'app/models/Defect.py',
    'app/models/Evidence.py',
    'app/models/AgentExecution.py',
    'app/models/Report.py',
]

for f in model_files:
    path = os.path.join(base, f)
    try:
        with open(path, 'r', encoding='utf-8') as fh:
            source = fh.read()
        ast.parse(source)
        print(f'OK: {f}')
    except SyntaxError as e:
        print(f'SYNTAX ERROR: {f}: {e}')
    except Exception as e:
        print(f'ERROR: {f}: {type(e).__name__}: {e}')