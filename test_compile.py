import sys
import importlib.util
import os

# Read the User.py file and compile it manually
with open('app/models/User.py', 'r', encoding='utf-8') as f:
    source = f.read()

# Compile the source
code = compile(source, 'User.py', 'exec')
print('Compilation OK')

# Execute in isolation
namespace = {}
exec(code, namespace)
User = namespace['User']
print('User class loaded OK')
print('Table name:', User.__tablename__)