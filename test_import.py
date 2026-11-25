import sys
sys.path.insert(0, r'C:\Users\knith\Downloads\All_projects\Testpilot Ai')
from app.models.User import User
print('User model imported OK')
print('Table name:', User.__tablename__)