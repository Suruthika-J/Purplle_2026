import datetime
import pytest
from unittest.mock import MagicMock, patch
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db, wait_for_db
import app.database
from app.main import app
from app.models import VisitorSession, ProcessedEvent
from app.health import check_system_health
from app.heatmap import calculate_store_heatmap
from app.anomalies import calculate_store_anomalies
from app.ingestion import is_event_duplicate, ingest_single_event, consume_redis_stream_worker
from app.schemas import EventIngestSchema, EventType
from pipeline.stream import RedisStreamProducer
from pipeline.detect import PersonDetector
from pipeline.tracker import ByteTracker
from pipeline.run_pipeline import run as run_pipeline_main

# Configure test database
SQLALCHEMY_DATABASE_URL = "sqlite://"
engine = create_engine(SQLALCHEMY_DATABASE_URL, connect_args={"check_same_thread": False}, poolclass=StaticPool)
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

def test_api_endpoints_coverage(client, db_session):
    store_id = "store-101"
    now = datetime.datetime.utcnow()
    v = VisitorSession(id="v-1", store_id=store_id, is_staff=False, first_seen=now, last_seen=now, funnel_state="ZONE_VISIT")
    e = ProcessedEvent(id="e-1", store_id=store_id, camera_id="cam1", visitor_id="v-1", event_type="ZONE_ENTER", zone_id="zone-1", timestamp=now)
    db_session.add_all([v, e])
    db_session.commit()

    # Test GET /stores/{id}/metrics
    r = client.get(f"/stores/{store_id}/metrics")
    assert r.status_code == 200

    # Test GET /stores/{id}/funnel
    r = client.get(f"/stores/{store_id}/funnel")
    assert r.status_code == 200

    # Test GET /stores/{id}/heatmap
    r = client.get(f"/stores/{store_id}/heatmap")
    assert r.status_code == 200

    # Test GET /health (Healthy)
    r = client.get("/health")
    assert r.status_code in (200, 503)

    # Test bulk ingestion with errors
    bulk_payload = [
        {
            "event_id": "event-1",
            "store_id": store_id,
            "camera_id": "cam1",
            "visitor_id": "v-1",
            "event_type": "ENTRY",
            "timestamp": "2026-05-31T12:00:00Z"
        },
        {
            "event_id": "event-1",
            "store_id": store_id,
            "camera_id": "cam1",
            "visitor_id": "v-1",
            "event_type": "ENTRY",
            "timestamp": "2026-05-31T12:00:00Z"
        }
    ]
    r = client.post("/events/ingest", json=bulk_payload)
    assert r.status_code == 201
    assert r.json()["processed_count"] == 2

def test_health_check_logic(db_session):
    # Mock redis client
    mock_redis = MagicMock()
    mock_redis.ping.return_value = True
    
    # 1. Healthy state
    health_resp, is_healthy = check_system_health(db_session, mock_redis)
    assert is_healthy is True
    assert health_resp.status == "healthy"

    # 2. Unhealthy state (Redis ping fails)
    mock_redis.ping.side_effect = Exception("Redis error")
    health_resp_unhealthy, is_healthy_unhealthy = check_system_health(db_session, mock_redis)
    assert is_healthy_unhealthy is False

    # 3. Redis is None (unconfigured)
    health_resp_none, is_healthy_none = check_system_health(db_session, None)
    assert is_healthy_none is False
    assert health_resp_none.redis.status == "unconfigured"

def test_heatmap_calculation_empty(db_session):
    store_id = "store-empty"
    heatmap_resp = calculate_store_heatmap(db_session, store_id)
    assert len(heatmap_resp.zones) == 3

def test_redis_stream_producer_fallback():
    event = {
        "event_id": "test-123",
        "store_id": "store-1",
        "camera_id": "cam-1",
        "visitor_id": "v-1",
        "event_type": "ENTRY",
        "timestamp": datetime.datetime.utcnow().isoformat()
    }
    
    # 1. Test when HTTP request fails (should fallback to console and return False)
    with patch("requests.post") as mock_post:
        mock_post.side_effect = Exception("HTTP connection failed")
        producer = RedisStreamProducer(stream_name="test_stream", max_retries=1)
        published = producer.publish_event(event)
        assert published is False

    # 2. Test when HTTP request succeeds (should return True)
    with patch("requests.post") as mock_post:
        mock_response = MagicMock()
        mock_response.status_code = 201
        mock_post.return_value = mock_response
        producer = RedisStreamProducer(stream_name="test_stream", max_retries=1)
        published = producer.publish_event(event)
        assert published is True

@patch("pipeline.run_pipeline.RedisStreamProducer")
def test_run_pipeline_short_mode(mock_producer_class):
    mock_producer = MagicMock()
    mock_producer_class.return_value = mock_producer
    run_pipeline_main(max_frames=2, fps=100.0, store_id="store-pipeline-test", camera_id="cam-pipeline-test")
    assert mock_producer.publish_event.call_count > 0

def test_database_wait_for_db_success():
    mock_conn = MagicMock()
    mock_engine = MagicMock()
    mock_engine.connect.return_value = mock_conn
    
    with patch("app.database.engine", mock_engine):
        res = wait_for_db(max_retries=1, delay=0.01)
        assert res is True

def test_database_wait_for_db_fallback():
    mock_engine = MagicMock()
    mock_engine.connect.side_effect = Exception("Connection refused")
    
    with patch("app.database.engine", mock_engine), patch("app.database.IS_SQLITE", False):
        res = wait_for_db(max_retries=1, delay=0.01)
        assert res is True

def test_tracker_low_confidence_matching():
    tracker = ByteTracker(iou_threshold=0.3)
    
    # 1. High confidence detection to start track
    dets_f1 = [{"box": [100, 100, 200, 200], "confidence": 0.9, "class_id": 0}]
    active_f1 = tracker.update(dets_f1, frame_id=1)
    assert len(active_f1) == 1
    assert active_f1[0].track_id == 1
    
    # 2. Low confidence detection in next frame overlapping it
    dets_f2 = [{"box": [102, 102, 202, 202], "confidence": 0.4, "class_id": 0}]
    active_f2 = tracker.update(dets_f2, frame_id=2)
    assert len(active_f2) == 1
    assert active_f2[0].track_id == 1

def test_detector_mock_yolo():
    # Setup mock YOLOv8 class
    mock_result = MagicMock()
    mock_box = MagicMock()
    
    mock_xyxy_tensor = MagicMock()
    mock_xyxy_tensor.tolist.return_value = [10.0, 20.0, 100.0, 200.0]
    
    mock_box.xyxy = [mock_xyxy_tensor]
    mock_box.conf = [0.85]
    mock_box.cls = [0]
    mock_result.boxes = [mock_box]
    
    mock_yolo_instance = MagicMock()
    mock_yolo_instance.return_value = [mock_result]
    
    with patch("pipeline.detect.YOLO_AVAILABLE", True), \
         patch("pipeline.detect.YOLO", return_value=mock_yolo_instance, create=True):
         
        detector = PersonDetector(use_simulation=False)
        detector.model = mock_yolo_instance
        detector.use_simulation = False
        
        # Trigger detection
        import numpy as np
        dummy_frame = np.zeros((100, 100, 3), dtype=np.uint8)
        dets = detector.detect(dummy_frame, frame_id=1)
        
        assert len(dets) == 1
        assert dets[0]["box"] == [10, 20, 100, 200]
        assert dets[0]["confidence"] == 0.85

def test_ingestion_duplicate_check():
    # Test Redis is_event_duplicate logic
    mock_redis = MagicMock()
    mock_redis.set.return_value = False
    
    with patch("app.ingestion.REDIS_AVAILABLE", True), patch("app.ingestion.redis_client", mock_redis):
        is_dup = is_event_duplicate(None, "event-dup-123")
        assert is_dup is True

class ExitLoopException(BaseException):
    pass

def test_ingest_redis_worker_mock():
    # Mocks for consume_redis_stream_worker
    mock_redis = MagicMock()
    mock_msg = (
        "1-0",
        {
            "payload": '{"event_id": "event-wk-1", "store_id": "store-1", "camera_id": "cam-1", "visitor_id": "v-1", "event_type": "ENTRY", "timestamp": "2026-05-31T12:00:00Z", "confidence": 0.9}'
        }
    )
    # Raise ExitLoopException to break the infinite loop (escapes except Exception:)
    mock_redis.xreadgroup.side_effect = [
        [("store_events", [mock_msg])],
        ExitLoopException()
    ]
    
    # Mock DB session local
    mock_session = MagicMock()
    
    with patch("app.ingestion.REDIS_AVAILABLE", True), \
         patch("app.ingestion.redis_client", mock_redis), \
         patch("app.database.SessionLocal", return_value=mock_session), \
         patch("app.database.wait_for_db", return_value=True), \
         patch("app.ingestion.ingest_single_event", return_value=True) as mock_ingest:
        
        # Call the worker. It will process one message, and then terminate on ExitLoopException
        with pytest.raises(ExitLoopException):
            consume_redis_stream_worker()
        assert mock_ingest.call_count == 1
        assert mock_redis.xack.call_count == 1
