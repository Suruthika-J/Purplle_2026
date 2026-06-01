import datetime
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base, get_db
from app.main import app
from app.models import VisitorSession, ProcessedEvent
from app.schemas import EventType

from sqlalchemy.pool import StaticPool

# Configure test database in-memory SQLite with StaticPool for connection sharing
SQLALCHEMY_DATABASE_URL = "sqlite://"
engine = create_engine(
    SQLALCHEMY_DATABASE_URL, 
    connect_args={"check_same_thread": False},
    poolclass=StaticPool
)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

@pytest.fixture(name="db_session")
def fixture_db_session():
    Base.metadata.create_all(bind=engine)
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()
        Base.metadata.drop_all(bind=engine)

@pytest.fixture(name="client")
def fixture_client(db_session):
    def override_get_db():
        try:
            yield db_session
        finally:
            pass
    app.dependency_overrides[get_db] = override_get_db
    yield TestClient(app)
    app.dependency_overrides.clear()

def test_single_event_ingestion_lifecycle(client, db_session):
    event_payload = {
        "event_id": "event-111",
        "store_id": "store-test-1",
        "camera_id": "cam-entry",
        "visitor_id": "visitor-test-1",
        "event_type": "ENTRY",
        "timestamp": "2026-05-31T12:00:00Z",
        "zone_id": None,
        "dwell_ms": None,
        "is_staff": False,
        "confidence": 0.98,
        "metadata": {}
    }

    # 1. Ingest ENTRY event
    response = client.post("/events/ingest", json=event_payload)
    assert response.status_code == 201
    assert response.json()["processed_count"] == 1
    
    # Verify database side-effects: VisitorSession created
    session = db_session.query(VisitorSession).filter_by(id="visitor-test-1").first()
    assert session is not None
    assert session.funnel_state == "ENTRY"
    assert session.reentry_count == 0

    # 2. Ingest duplicate event (idempotency check)
    response_dup = client.post("/events/ingest", json=event_payload)
    assert response_dup.status_code == 201
    assert response_dup.json()["processed_count"] == 1  # Deduplicated and return success
    
    # 3. Ingest ZONE_ENTER event
    zone_payload = dict(event_payload)
    zone_payload["event_id"] = "event-222"
    zone_payload["event_type"] = "ZONE_ENTER"
    zone_payload["zone_id"] = "zone-1"
    
    response_zone = client.post("/events/ingest", json=zone_payload)
    assert response_zone.status_code == 201
    
    session = db_session.query(VisitorSession).filter_by(id="visitor-test-1").first()
    assert session.funnel_state == "ZONE_VISIT"

def test_validation_constraints(client):
    # Invalid confidence > 1.0
    bad_payload = {
        "event_id": "event-invalid",
        "store_id": "store-test-1",
        "camera_id": "cam-entry",
        "visitor_id": "visitor-test-1",
        "event_type": "ENTRY",
        "timestamp": "2026-05-31T12:00:00Z",
        "confidence": 1.5  # Invalid boundary
    }
    response = client.post("/events/ingest", json=bad_payload)
    assert response.status_code == 422
