import os
import sys

# Ensure root path is accessible
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import settings
from app.database import Base, engine
import app.models.rfq

def main():
    print(f"Connecting to database: {settings.DATABASE_URL} ...")
    try:
        # Create all tables defined in SQLAlchemy models
        Base.metadata.create_all(bind=engine)
        print("✅ Successfully verified & created 'rfq_documents' and 'rfq_records' tables!")

        # Attempt to create alias view customer_rfqs if not already existing
        with engine.connect() as conn:
            try:
                conn.execute(sa_text("CREATE OR REPLACE VIEW customer_rfqs AS SELECT * FROM rfq_records;"))
                conn.commit()
                print("✅ Created alias view 'customer_rfqs' pointing to 'rfq_records'!")
            except Exception as view_err:
                conn.rollback()
                # If customer_rfqs is already a table, that's completely fine
                pass
            
    except Exception as e:
        print(f"❌ Error creating tables: {e}")
        sys.exit(1)

if __name__ == "__main__":
    from sqlalchemy import text as sa_text
    main()
