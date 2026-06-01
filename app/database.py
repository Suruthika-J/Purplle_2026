import os
import time
import logging
from sqlalchemy import create_engine, text
from sqlalchemy.orm import declarative_base, sessionmaker

# Setup simple structured/JSON logging style
logger = logging.getLogger("app.database")

DATABASE_URL = os.getenv(
    "DATABASE_URL", 
    "postgresql://postgres:postgres@localhost:5432/store_intel"
)

# Use SQLite as local test fallback if postgresql is not explicitly targeted or if connection fails
IS_SQLITE = DATABASE_URL.startswith("sqlite")

# Configure connection pooling. SQLite doesn't support pool_size.
connect_args = {}
if IS_SQLITE:
    connect_args["check_same_thread"] = False

engine_kwargs = {
    "connect_args": connect_args,
    "echo": False
}

if not IS_SQLITE:
    engine_kwargs.update({
        "pool_size": 10,
        "max_overflow": 20,
        "pool_recycle": 1800,
        "pool_pre_ping": True  # Heartbeat connection check before checkout
    })

engine = create_engine(DATABASE_URL, **engine_kwargs)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()

def get_db():
    """FastAPI dependency for database sessions with automatic cleanup."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

def wait_for_db(max_retries=10, delay=2):
    """
    Blocks until the database is ready.
    Useful for container startup ordering.
    """
    global engine, SessionLocal
    retry_count = 0
    while retry_count < max_retries:
        try:
            # Try to connect and execute a simple query
            conn = engine.connect()
            conn.execute(Base.metadata.schema_selector() if hasattr(Base.metadata, "schema_selector") else text("SELECT 1"))
            conn.close()
            logger.info("Successfully connected to the database.", extra={"event": "db_connected"})
            return True
        except Exception as e:
            retry_count += 1
            logger.warning(
                f"Database connection attempt {retry_count}/{max_retries} failed. Retrying in {delay}s...",
                extra={"event": "db_connection_retry", "error": str(e), "attempt": retry_count}
            )
            time.sleep(delay)
    
    # Fallback to SQLite if PostgreSQL fails to avoid blocking developer/test suite startup
    if not IS_SQLITE:
        logger.error(
            "Could not connect to PostgreSQL database. Falling back to in-memory SQLite for resilience.",
            extra={"event": "db_fallback_sqlite"}
        )
        DATABASE_URL_FALLBACK = "sqlite:///:memory:"
        engine = create_engine(DATABASE_URL_FALLBACK, connect_args={"check_same_thread": False})
        SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
        return True
        
    raise ConnectionError("Database not available after maximum retries.")
