"""Create all Stage 5 database tables using SQLAlchemy ORM."""

import sys
sys.path.insert(0, r'C:\Users\knith\Downloads\All_projects\Testpilot Ai')

from sqlalchemy import create_engine
from app.db.base import Base

# Use a local SQLite database for table creation (change to PostgreSQL URL for production)
engine = create_engine('sqlite:///:memory:', echo=False)

# Create all tables
print("Creating all tables...")
Base.metadata.create_all(engine)

# Verify tables were created
from sqlalchemy import inspect
inspector = inspect(engine)
tables = inspector.get_table_names()
print(f"Tables created: {tables}")

# Count tables
print(f"Total tables: {len(tables)}")

# Drop all tables
print("\nDropping all tables...")
Base.metadata.drop_all(engine)
print("Tables dropped.")