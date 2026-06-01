import datetime
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import VisitorSession, ProcessedEvent
from app.metrics import calculate_store_metrics

# Configure test database in-memory SQLite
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

def test_calculate_store_metrics_calculations(db):
    store_id = "store-test"
    
    # 1. Setup mock sessions:
    # 3 normal visitors (2 purchased, 1 did not) -> 66.67% conversion
    # 1 staff member (should be excluded from conversions)
    v1 = VisitorSession(id="v1", store_id=store_id, is_staff=False, first_seen=datetime.datetime(2026,5,31,12,0,0), last_seen=datetime.datetime(2026,5,31,12,5,0), funnel_state="PURCHASE", purchased=True)
    v2 = VisitorSession(id="v2", store_id=store_id, is_staff=False, first_seen=datetime.datetime(2026,5,31,12,1,0), last_seen=datetime.datetime(2026,5,31,12,6,0), funnel_state="PURCHASE", purchased=True)
    v3 = VisitorSession(id="v3", store_id=store_id, is_staff=False, first_seen=datetime.datetime(2026,5,31,12,2,0), last_seen=datetime.datetime(2026,5,31,12,7,0), funnel_state="ZONE_VISIT", purchased=False)
    v_staff = VisitorSession(id="v-staff", store_id=store_id, is_staff=True, first_seen=datetime.datetime(2026,5,31,12,0,0), last_seen=datetime.datetime(2026,5,31,12,30,0), funnel_state="ZONE_VISIT", purchased=False)
    
    db.add_all([v1, v2, v3, v_staff])

    # 2. Setup mock events for zone dwells and popularity
    # Visitor v1 enters zone-1 and dwells for 30s
    e1 = ProcessedEvent(id="e1", store_id=store_id, camera_id="cam1", visitor_id="v1", event_type="ZONE_ENTER", timestamp=datetime.datetime(2026,5,31,12,0,30), zone_id="zone-1", is_staff=False)
    e2 = ProcessedEvent(id="e2", store_id=store_id, camera_id="cam1", visitor_id="v1", event_type="ZONE_DWELL", timestamp=datetime.datetime(2026,5,31,12,1,0), zone_id="zone-1", dwell_ms=30000, is_staff=False)
    
    # Visitor v2 enters zone-1 and dwells for 50s
    e3 = ProcessedEvent(id="e3", store_id=store_id, camera_id="cam1", visitor_id="v2", event_type="ZONE_ENTER", timestamp=datetime.datetime(2026,5,31,12,1,30), zone_id="zone-1", is_staff=False)
    e4 = ProcessedEvent(id="e4", store_id=store_id, camera_id="cam1", visitor_id="v2", event_type="ZONE_DWELL", timestamp=datetime.datetime(2026,5,31,12,2,20), zone_id="zone-1", dwell_ms=50000, is_staff=False)
    
    # Staff enters zone-1 and dwells for 100s (should be ignored in metrics averages)
    e5 = ProcessedEvent(id="e5", store_id=store_id, camera_id="cam1", visitor_id="v-staff", event_type="ZONE_ENTER", timestamp=datetime.datetime(2026,5,31,12,2,0), zone_id="zone-1", is_staff=True)
    e6 = ProcessedEvent(id="e6", store_id=store_id, camera_id="cam1", visitor_id="v-staff", event_type="ZONE_DWELL", timestamp=datetime.datetime(2026,5,31,12,3,40), zone_id="zone-1", dwell_ms=100000, is_staff=True)

    db.add_all([e1, e2, e3, e4, e5, e6])
    db.commit()

    # 3. Trigger calculation
    metrics = calculate_store_metrics(db, store_id)

    assert metrics.unique_visitors == 3
    assert metrics.staff_count == 1
    assert metrics.conversion_rate == 66.67
    
    # Zone dwell calculation checks (v1: 30s, v2: 50s) -> avg = 40.0s (staff 100s excluded)
    assert metrics.avg_zone_dwell_times["zone-1"] == 40.0
    
    # Zone popularity count check: zone-1 had 2 non-staff entries
    assert metrics.zone_popularity["zone-1"] == 2
