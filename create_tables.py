"""Create all Stage 5 database tables using SQLAlchemy ORM."""

from pathlib import Path
import sys

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from sqlalchemy import create_engine, inspect
from app.db.base import Base
import app.models

# Use a local SQLite database for table creation verification
engine = create_engine('sqlite:///:memory:', echo=False)

# Create all tables
print("Creating all tables in memory SQLite...")
Base.metadata.create_all(engine)

# Verify tables were created
inspector = inspect(engine)
tables = sorted(inspector.get_table_names())
print(f"Tables created ({len(tables)}):")
for t in tables:
    print(f"  - {t}")

print(f"\nTotal tables created: {len(tables)} of 17 expected.")

# Clean up
Base.metadata.drop_all(engine)
print("Tables dropped successfully.")
