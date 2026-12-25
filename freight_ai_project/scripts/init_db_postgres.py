import os
import sys
import psycopg2
from psycopg2.extensions import ISOLATION_LEVEL_AUTOCOMMIT

# Add project root to sys.path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import settings

def create_postgres_database():
    """
    Connects to the PostgreSQL instance using admin/default credentials
    and creates the target database if it does not exist.
    """
    db_name = settings.DB_NAME
    user = settings.DB_USER
    password = settings.DB_PASSWORD
    host = settings.DB_HOST
    port = settings.DB_PORT

    print(f"Connecting to PostgreSQL at {host}:{port} as user '{user}'...")
    try:
        # Connect to default 'postgres' database
        conn = psycopg2.connect(
            dbname="postgres",
            user=user,
            password=password,
            host=host,
            port=port
        )
        conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
        cursor = conn.cursor()

        # Check if database already exists
        cursor.execute(f"SELECT 1 FROM pg_database WHERE datname = '{db_name}';")
        exists = cursor.fetchone()

        if not exists:
            print(f"Database '{db_name}' not found. Creating database...")
            cursor.execute(f'CREATE DATABASE "{db_name}";')
            print(f"✅ Database '{db_name}' successfully created!")
        else:
            print(f"ℹ️ Database '{db_name}' already exists.")

        cursor.close()
        conn.close()

    except Exception as e:
        print(f"❌ Error connecting to PostgreSQL: {e}")
        print("Tip: Ensure your PostgreSQL service or Docker container is running on port {port}.")
        sys.exit(1)

if __name__ == "__main__":
    create_postgres_database()
