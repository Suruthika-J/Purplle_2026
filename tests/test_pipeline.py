import datetime
import pytest
from pipeline.detect import PersonDetector
from pipeline.tracker import ByteTracker, TrackState
from pipeline.reid import ReIDEngine
from pipeline.events import EventGenerator, get_active_zone

def test_active_zone_mapping():
    # Center of zone-1 is (550, 450)
    assert get_active_zone([500, 400, 600, 500]) == "zone-1"
    # Outside zones
    assert get_active_zone([0, 0, 50, 50]) is None

def test_person_detector_simulation():
    detector = PersonDetector(use_simulation=True)
    dets = detector.detect(None, frame_id=10)
    assert len(dets) > 0
    for det in dets:
        assert "box" in det
        assert len(det["box"]) == 4
        assert 0.0 <= det["confidence"] <= 1.0

def test_tracker_iou_matching():
    tracker = ByteTracker(iou_threshold=0.3)
    
    # Frame 1: New detection
    dets_f1 = [{"box": [100, 100, 200, 200], "confidence": 0.9, "class_id": 0}]
    active_f1 = tracker.update(dets_f1, frame_id=1)
    assert len(active_f1) == 1
    assert active_f1[0].track_id == 1
    
    # Frame 2: Overlapping detection (IoU should match same track_id)
    dets_f2 = [{"box": [105, 105, 205, 205], "confidence": 0.85, "class_id": 0}]
    active_f2 = tracker.update(dets_f2, frame_id=2)
    assert len(active_f2) == 1
    assert active_f2[0].track_id == 1

def test_reid_engine():
    engine = ReIDEngine(similarity_threshold=0.85)
    
    emb1 = engine.get_embedding(None, [100, 100, 200, 200], sim_id="visitor-a")
    emb2 = engine.get_embedding(None, [100, 100, 200, 200], sim_id="visitor-a")
    emb3 = engine.get_embedding(None, [100, 100, 200, 200], sim_id="visitor-b")
    
    engine.register_visitor("visitor-a", emb1)
    
    # Match same visitor
    matched_id, sim = engine.match_visitor(emb2)
    assert matched_id == "visitor-a"
    assert sim > 0.95
    
    # Match different visitor (should not match visitor-a)
    matched_id_diff, sim_diff = engine.match_visitor(emb3)
    assert matched_id_diff is None

def test_event_generator_lifecycle():
    generator = EventGenerator(store_id="store-test", camera_id="cam-test")
    reid = ReIDEngine()
    
    # 1. Entry simulation
    t1 = datetime.datetime(2026, 5, 31, 12, 0, 0)
    track = TrackState(track_id=1, box=[50, 50, 150, 150], confidence=0.9, sim_id="test-v1")
    events = generator.process_tracks([track], frame_id=1, reid_engine=reid, current_time=t1)
    
    # Check ENTRY event
    entry_events = [e for e in events if e["event_type"] == "ENTRY"]
    assert len(entry_events) == 1
    assert entry_events[0]["visitor_id"] == "test-v1"
    
    # 2. Zone Enter simulation (move track center into zone-1)
    t2 = t1 + datetime.timedelta(seconds=5)
    track_zone1 = TrackState(track_id=1, box=[500, 400, 600, 500], confidence=0.9, sim_id="test-v1")
    events = generator.process_tracks([track_zone1], frame_id=2, reid_engine=reid, current_time=t2)
    
    zone_enter_events = [e for e in events if e["event_type"] == "ZONE_ENTER"]
    assert len(zone_enter_events) == 1
    assert zone_enter_events[0]["zone_id"] == "zone-1"
    
    # 3. Exit/Dwell simulation (track disappears)
    t3 = t2 + datetime.timedelta(seconds=10)
    events = generator.process_tracks([], frame_id=3, reid_engine=reid, current_time=t3)
    
    dwell_events = [e for e in events if e["event_type"] == "ZONE_DWELL"]
    exit_events = [e for e in events if e["event_type"] == "EXIT"]
    
    assert len(dwell_events) == 1
    assert dwell_events[0]["dwell_ms"] == 10000  # 10 seconds in ms
    assert len(exit_events) == 1
