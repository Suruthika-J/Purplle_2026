import datetime
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import VisitorSession, ProcessedEvent, AnomalyLog
from app.anomalies import calculate_store_anomalies

SQLALCHEMY_DATABASE_URL = "sqlite:///:memory:"
engine = create_engine(SQLALCHEMY_DATABASE_URL, connect_args={"check_same_thread": False})
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

@pytest.fixture(name="db")
def fixture_db():
    Base.metadata.create_all(bind=engine)
    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()
        Base.metadata.drop_all(bind=engine)

def test_anomaly_queue_spike(db):
    store_id = "store-test"
    now = datetime.datetime.utcnow()
    
    # Create 6 visitors currently in queue line (queue depth spike)
    for i in range(6):
        visitor = VisitorSession(
            id=f"v-{i}",
            store_id=store_id,
            is_staff=False,
            first_seen=now - datetime.timedelta(minutes=5),
            last_seen=now,
            funnel_state="BILLING_QUEUE",
            purchased=False
        )
        db.add(visitor)
        
    db.commit()

    # Trigger anomalies check
    anomalies = calculate_store_anomalies(db, store_id)
    
    # Assert QUEUE_SPIKE logged and returned
    queue_alerts = [a for a in anomalies if a.anomaly_type == "QUEUE_SPIKE"]
    assert len(queue_alerts) == 1
    assert queue_alerts[0].severity == "CRITICAL"  # 5 > 5 is WARN but >3 is WARN, wait, >=5 is CRITICAL

def test_anomaly_dead_zone(db):
    store_id = "store-test"
    now = datetime.datetime.utcnow()
    
    # Create 3 visitors
    for i in range(3):
        v = VisitorSession(id=f"v-{i}", store_id=store_id, is_staff=False, funnel_state="ZONE_VISIT")
        db.add(v)
        # They entered zone-1 but NOT zone-2 or billing-queue
        e = ProcessedEvent(
            id=f"e-{i}",
            store_id=store_id,
            camera_id="cam1",
            visitor_id=f"v-{i}",
            event_type="ZONE_ENTER",
            zone_id="zone-1",
            timestamp=now,
            is_staff=False
        )
        db.add(e)
        
    db.commit()

    anomalies = calculate_store_anomalies(db, store_id)
    
    # Assert DEAD_ZONE logged for zone-2 and billing-queue (since 0 popularity)
    dead_zone_alerts = [a for a in anomalies if a.anomaly_type == "DEAD_ZONE"]
    assert len(dead_zone_alerts) > 0
    zones_alerted = [a.description for a in dead_zone_alerts]
    assert any("zone-2" in desc for desc in zones_alerted)
