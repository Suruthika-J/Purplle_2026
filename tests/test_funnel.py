import datetime
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import VisitorSession
from app.funnel import calculate_store_funnel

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

def test_store_funnel_calculations(db):
    store_id = "store-test"
    
    # Setup sessions:
    # 4 normal visitors:
    # - v1: funnel_state = "ENTRY", purchased = False
    # - v2: funnel_state = "ZONE_VISIT", purchased = False
    # - v3: funnel_state = "BILLING_QUEUE", purchased = False
    # - v4: funnel_state = "PURCHASE", purchased = True
    v1 = VisitorSession(id="v1", store_id=store_id, is_staff=False, funnel_state="ENTRY", purchased=False)
    v2 = VisitorSession(id="v2", store_id=store_id, is_staff=False, funnel_state="ZONE_VISIT", purchased=False)
    v3 = VisitorSession(id="v3", store_id=store_id, is_staff=False, funnel_state="BILLING_QUEUE", purchased=False)
    v4 = VisitorSession(id="v4", store_id=store_id, is_staff=False, funnel_state="PURCHASE", purchased=True)
    
    # 1 staff (should be excluded completely)
    v_staff = VisitorSession(id="v-staff", store_id=store_id, is_staff=True, funnel_state="PURCHASE", purchased=True)
    
    db.add_all([v1, v2, v3, v4, v_staff])
    db.commit()

    funnel_resp = calculate_store_funnel(db, store_id)

    # 4 normal visitors in total entry:
    # ENTRY = 4
    # ZONE_VISIT = 3 (v2, v3, v4)
    # BILLING_QUEUE = 2 (v3, v4)
    # PURCHASE = 1 (v4)
    
    steps = {s.step_name: s for s in funnel_resp.funnel}
    
    assert steps["ENTRY"].count == 4
    assert steps["ENTRY"].conversion_percent == 100.0
    
    assert steps["ZONE_VISIT"].count == 3
    assert steps["ZONE_VISIT"].conversion_percent == 75.0
    assert steps["ZONE_VISIT"].dropoff_percent == 25.0
    
    assert steps["BILLING_QUEUE"].count == 2
    assert steps["BILLING_QUEUE"].conversion_percent == 50.0
    assert steps["BILLING_QUEUE"].dropoff_percent == 33.33  # (3 - 2) / 3 * 100
    
    assert steps["PURCHASE"].count == 1
    assert steps["PURCHASE"].conversion_percent == 25.0
    assert steps["PURCHASE"].dropoff_percent == 50.0  # (2 - 1) / 2 * 100
