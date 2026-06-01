import os
import sys
import time
import datetime
import csv
import json
import uuid
import cv2
import numpy as np
from typing import Dict, List, Optional, Any

# Ensure root of project is in path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pipeline.detect import PersonDetector
from pipeline.tracker import ByteTracker
from pipeline.reid import ReIDEngine
from pipeline.events import EventGenerator
from pipeline.stream import RedisStreamProducer
from app.schemas import EventIngestSchema, EventType

# Video start times based on footage timestamp overlays
VIDEO_START_TIMES = {
    "CAM 1": datetime.datetime(2026, 4, 10, 20, 10, 27),
    "CAM 2": datetime.datetime(2026, 4, 10, 20, 10, 2),
    "CAM 3": datetime.datetime(2026, 4, 10, 20, 10, 2),
    "CAM 4": datetime.datetime(2026, 4, 10, 20, 9, 45),
    "CAM 5": datetime.datetime(2026, 4, 10, 20, 9, 48),
}

# Map camera files to camera IDs and roles
CAMERA_MAPPINGS = {
    "CAM 1": {"id": "cam-skincare-01", "role": "FLOOR_CAMERA", "zone": "zone-1"},
    "CAM 2": {"id": "cam-cosmetics-02", "role": "FLOOR_CAMERA", "zone": "split_zone"}, # Cosmetics / Haircare
    "CAM 3": {"id": "cam-entry-03", "role": "ENTRY_CAMERA", "zone": None},
    "CAM 4": {"id": "cam-backroom-04", "role": "FLOOR_CAMERA", "zone": "backroom"}, # Staff-only area
    "CAM 5": {"id": "cam-billing-05", "role": "BILLING_CAMERA", "zone": "billing-queue"},
}

def classify_staff_by_uniform(crop) -> bool:
    """
    Classifies if a person detected is a staff member.
    Store staff wear solid black uniforms.
    Analyzes the crop to see if it is dominated by black pixels (RGB values < 45).
    """
    if crop is None or crop.size == 0:
        return False
    h, w, c = crop.shape
    # Count pixels that are dark/black
    black_mask = (crop[:, :, 0] < 45) & (crop[:, :, 1] < 45) & (crop[:, :, 2] < 45)
    black_ratio = np.sum(black_mask) / (h * w)
    # If >35% of bounding box contains solid black uniform, it's staff
    return bool(black_ratio > 0.35)

class DatasetEventGenerator:
    """
    Processes synchronized tracks across multi-camera setups
    to produce unified retail behavioral events.
    """
    def __init__(self, store_id: str):
        self.store_id = store_id
        # track_states maps (camera_id, track_id) -> state dictionary
        self.track_states = {}
        # track_visitor_map maps (camera_id, track_id) -> visitor_id
        self.track_visitor_map = {}
        # Hysteresis state for entry camera: track_id -> "INSIDE", "OUTSIDE", "UNKNOWN"
        self.entry_hysteresis = {}

    def process_camera_tracks(
        self, 
        camera_key: str, 
        active_tracks: list, 
        frame_id: int, 
        reid_engine: ReIDEngine, 
        current_time: datetime.datetime,
        frame: np.ndarray
    ) -> List[dict]:
        events = []
        cam_info = CAMERA_MAPPINGS[camera_key]
        camera_id = cam_info["id"]
        role = cam_info["role"]
        default_zone = cam_info["zone"]
        active_track_ids = set()

        for track in active_tracks:
            tid = track.track_id
            active_track_ids.add(tid)
            box = track.box
            confidence = track.confidence
            key = (camera_id, tid)

            # Extract crop for staff classification
            xmin, ymin, xmax, ymax = [max(0, int(c)) for c in box]
            crop = frame[ymin:ymax, xmin:xmax] if frame is not None else None

            # Staff classification heuristic
            is_staff = False
            if camera_key == "CAM 4": # Backroom is staff-only
                is_staff = True
            elif crop is not None:
                is_staff = classify_staff_by_uniform(crop)

            # 1. Resolve Visitor Identity using ReID
            if key not in self.track_visitor_map:
                embedding = reid_engine.get_embedding(frame, box)
                visitor_id, similarity = reid_engine.match_visitor(embedding)
                is_reentry = False

                if visitor_id is not None:
                    self.track_visitor_map[key] = visitor_id
                    is_reentry = True
                else:
                    visitor_id = f"visitor-{uuid.uuid4().hex[:6]}"
                    self.track_visitor_map[key] = visitor_id
                    reid_engine.register_visitor(visitor_id, embedding)

                self.track_states[key] = {
                    "last_zone": None,
                    "zone_entry_time": current_time,
                    "entered": False,
                    "is_staff": is_staff,
                    "session_seq": 0
                }

                # ENTRY Camera emits explicit ENTRY / REENTRY
                if role == "ENTRY_CAMERA":
                    self.entry_hysteresis[tid] = "UNKNOWN"
                else:
                    # Floor/Billing cams auto-trigger ENTRY if they start there directly
                    events.append(self._create_event(
                        visitor_id=visitor_id,
                        event_type="ENTRY",
                        timestamp=current_time,
                        camera_id=camera_id,
                        is_staff=is_staff,
                        confidence=confidence
                    ))

            visitor_id = self.track_visitor_map[key]
            state = self.track_states[key]
            # Maintain staff flag
            if is_staff:
                state["is_staff"] = True
            is_staff_final = state["is_staff"]

            # 2. ENTRY/EXIT logic for ENTRY_CAMERA (CAM 3)
            if role == "ENTRY_CAMERA":
                cx = (box[0] + box[2]) / 2.0
                prev_state = self.entry_hysteresis.get(tid, "UNKNOWN")
                
                # Hysteresis boundaries (x=1000 is threshold)
                # Inside floor: x < 900. Outside street: x > 1100.
                if cx < 900:
                    current_state = "INSIDE"
                elif cx > 1100:
                    current_state = "OUTSIDE"
                else:
                    current_state = prev_state

                if prev_state != current_state:
                    if prev_state == "OUTSIDE" and current_state == "INSIDE":
                        # Entered the store!
                        events.append(self._create_event(
                            visitor_id=visitor_id,
                            event_type="ENTRY",
                            timestamp=current_time,
                            camera_id=camera_id,
                            is_staff=is_staff_final,
                            confidence=confidence
                        ))
                        # If Re-ID matched an existing visitor, also emit REENTRY
                        if is_reentry:
                            events.append(self._create_event(
                                visitor_id=visitor_id,
                                event_type="REENTRY",
                                timestamp=current_time,
                                camera_id=camera_id,
                                is_staff=is_staff_final,
                                confidence=confidence
                            ))
                    elif prev_state == "INSIDE" and current_state == "OUTSIDE":
                        # Exited the store!
                        events.append(self._create_event(
                            visitor_id=visitor_id,
                            event_type="EXIT",
                            timestamp=current_time,
                            camera_id=camera_id,
                            is_staff=is_staff_final,
                            confidence=confidence
                        ))
                    self.entry_hysteresis[tid] = current_state

            # 3. Zone Detection Logic
            current_zone = None
            if role == "FLOOR_CAMERA":
                if default_zone == "split_zone":
                    # CAM 2 is split: Cosmetics (right side) and Haircare (left side)
                    cx = (box[0] + box[2]) / 2.0
                    current_zone = "Cosmetics" if cx >= 800 else "Haircare"
                else:
                    # CAM 1 -> zone-1 (Skincare)
                    current_zone = "Skincare" if default_zone == "zone-1" else default_zone
            elif role == "BILLING_CAMERA":
                current_zone = "billing-queue"

            last_zone = state["last_zone"]
            if current_zone != last_zone:
                # Zone Exit
                if last_zone is not None:
                    dwell = int((current_time - state["zone_entry_time"]).total_seconds() * 1000)
                    events.append(self._create_event(
                        visitor_id=visitor_id,
                        event_type="ZONE_EXIT",
                        timestamp=current_time,
                        camera_id=camera_id,
                        zone_id=last_zone,
                        dwell_ms=dwell,
                        is_staff=is_staff_final,
                        confidence=confidence
                    ))
                    events.append(self._create_event(
                        visitor_id=visitor_id,
                        event_type="ZONE_DWELL",
                        timestamp=current_time,
                        camera_id=camera_id,
                        zone_id=last_zone,
                        dwell_ms=dwell,
                        is_staff=is_staff_final,
                        confidence=confidence
                    ))

                # Zone Enter
                if current_zone is not None:
                    state["zone_entry_time"] = current_time
                    events.append(self._create_event(
                        visitor_id=visitor_id,
                        event_type="ZONE_ENTER",
                        timestamp=current_time,
                        camera_id=camera_id,
                        zone_id=current_zone,
                        is_staff=is_staff_final,
                        confidence=confidence
                    ))
                    # Trigger queue join if billing
                    if current_zone == "billing-queue":
                        # Queue depth is number of shoppers in queue
                        queue_depth = sum(
                            1 for k, s in self.track_states.items() 
                            if s["last_zone"] == "billing-queue" and not s["is_staff"]
                        )
                        events.append(self._create_event(
                            visitor_id=visitor_id,
                            event_type="BILLING_QUEUE_JOIN",
                            timestamp=current_time,
                            camera_id=camera_id,
                            zone_id="billing-queue",
                            is_staff=is_staff_final,
                            confidence=confidence,
                            metadata={"queue_depth": queue_depth}
                        ))
            
            state["last_zone"] = current_zone

        # 4. Handle Disappeared Tracks (Exit)
        cached_keys = list(self.track_states.keys())
        for key in cached_keys:
            cam_id, tid = key
            if cam_id == camera_id and tid not in active_track_ids:
                visitor_id = self.track_visitor_map[key]
                state = self.track_states[key]
                is_staff_final = state["is_staff"]

                # Zone exit for lingering
                if state["last_zone"] is not None:
                    dwell = int((current_time - state["zone_entry_time"]).total_seconds() * 1000)
                    events.append(self._create_event(
                        visitor_id=visitor_id,
                        event_type="ZONE_EXIT",
                        timestamp=current_time,
                        camera_id=camera_id,
                        zone_id=state["last_zone"],
                        dwell_ms=dwell,
                        is_staff=is_staff_final,
                        confidence=1.0
                    ))

                # Exit event
                events.append(self._create_event(
                    visitor_id=visitor_id,
                    event_type="EXIT",
                    timestamp=current_time,
                    camera_id=camera_id,
                    is_staff=is_staff_final,
                    confidence=1.0
                ))

                del self.track_states[key]
                del self.track_visitor_map[key]
                if tid in self.entry_hysteresis:
                    del self.entry_hysteresis[tid]

        return events

    def _create_event(
        self, 
        visitor_id: str, 
        event_type: str, 
        timestamp: datetime.datetime, 
        camera_id: str,
        zone_id: Optional[str] = None, 
        dwell_ms: int = 0, 
        is_staff: bool = False, 
        confidence: float = 1.0,
        metadata: dict = None
    ) -> dict:
        key = (camera_id, visitor_id)
        seq = 1
        if key in self.track_states:
            self.track_states[key]["session_seq"] += 1
            seq = self.track_states[key]["session_seq"]

        meta = {"session_seq": seq}
        if metadata:
            meta.update(metadata)

        return {
            "event_id": str(uuid.uuid4()),
            "store_id": self.store_id,
            "camera_id": camera_id,
            "visitor_id": visitor_id,
            "event_type": event_type,
            "timestamp": timestamp.isoformat() + "Z",
            "zone_id": zone_id,
            "dwell_ms": dwell_ms,
            "is_staff": is_staff,
            "confidence": float(confidence),
            "metadata": meta
        }

def process_cctv_dataset(sample_rate: int = 150):
    store_id = "ST1008" # Brigade Road store ID from POS CSV
    print(f"\n=======================================================")
    print(f"🚀 Starting Real CCTV Dataset Processing Pipeline")
    print(f"🏪 Store ID: {store_id} | 📉 Downsample Rate: {sample_rate} frames")
    print(f"=======================================================\n")

    # Discover videos
    video_dir = os.path.join("dataset", "videos")
    video_files = [f for f in os.listdir(video_dir) if f.endswith(".mp4")]
    if not video_files:
        print("Error: No video files discovered in dataset/videos/")
        return

    print(f"Discovered {len(video_files)} video clips: {video_files}")

    # Setup components
    detector = PersonDetector(model_path="yolov8n.pt", use_simulation=False)
    tracker_map = {cam: ByteTracker(iou_threshold=0.3, max_age=30) for cam in CAMERA_MAPPINGS.keys()}
    reid_engine = ReIDEngine(similarity_threshold=0.85)
    event_generator = DatasetEventGenerator(store_id=store_id)
    producer = RedisStreamProducer(stream_name="store_events")

    # Open video captures
    caps = {}
    total_frames = {}
    fps = {}
    for cam in CAMERA_MAPPINGS.keys():
        vid_path = os.path.join(video_dir, f"{cam}.mp4")
        if os.path.exists(vid_path):
            caps[cam] = cv2.VideoCapture(vid_path)
            total_frames[cam] = int(caps[cam].get(cv2.CAP_PROP_FRAME_COUNT))
            fps[cam] = caps[cam].get(cv2.CAP_PROP_FPS) or 15.0

    max_frames = max(total_frames.values())
    print(f"Synced video pipeline ready. Max frames: {max_frames}")

    all_emitted_events = []
    frame_id = 0

    try:
        while frame_id < max_frames:
            # We step in synchronization using frame_id
            for cam, cap in caps.items():
                if frame_id >= total_frames[cam]:
                    continue

                # Set frame position
                cap.set(cv2.CAP_PROP_POS_FRAMES, frame_id)
                ret, frame = cap.read()
                if not ret:
                    continue

                # Calculate offset timestamp
                base_time = VIDEO_START_TIMES[cam]
                offset_sec = frame_id / fps[cam]
                current_time = base_time + datetime.timedelta(seconds=offset_sec)

                # Process every sample_rate frames to speed up analysis
                if frame_id % sample_rate == 0:
                    # 1. Detection
                    detections = detector.detect(frame, frame_id)

                    # 2. Tracking
                    active_tracks = tracker_map[cam].update(detections, frame_id)

                    # 3. Events Generation
                    events = event_generator.process_camera_tracks(
                        camera_key=cam,
                        active_tracks=active_tracks,
                        frame_id=frame_id,
                        reid_engine=reid_engine,
                        current_time=current_time,
                        frame=frame
                    )

                    # 4. Schema Validation & Emit
                    for event in events:
                        try:
                            # Validate using Pydantic schema
                            validated = EventIngestSchema(**event)
                            all_emitted_events.append(validated.dict())

                            # Publish event to API / Redis
                            producer.publish_event(event)
                        except Exception as val_err:
                            print(f"Skipped malformed event: {val_err}")

            frame_id += sample_rate
            if frame_id % (sample_rate * 5) == 0:
                print(f"Processed frame {frame_id}/{max_frames} ({int(frame_id/max_frames*100)}%)")

    except KeyboardInterrupt:
        print("\nProcessing interrupted by user.")
    finally:
        for cap in caps.values():
            cap.release()

    # Flush final sessions
    print("\nFlushing lingering shopper sessions...")
    for cam in caps.keys():
        current_time = VIDEO_START_TIMES[cam] + datetime.timedelta(seconds=max_frames / fps[cam])
        events = event_generator.process_camera_tracks(
            camera_key=cam,
            active_tracks=[],
            frame_id=frame_id,
            reid_engine=reid_engine,
            current_time=current_time,
            frame=None
        )
        for event in events:
            try:
                validated = EventIngestSchema(**event)
                all_emitted_events.append(validated.dict())
                producer.publish_event(event)
            except Exception as val_err:
                pass

    # Save to output folder
    output_jsonl = os.path.join("output", "events.jsonl")
    try:
        with open(output_jsonl, "w", encoding="utf-8") as out_f:
            for ev in all_emitted_events:
                # Custom JSON encoder to handle datetime serialization
                out_f.write(json.dumps(ev, default=str) + "\n")
        print(f"\nSaved {len(all_emitted_events)} validated events to: {output_jsonl}")
    except Exception as e:
        print(f"Failed to write output JSONL: {e}")

    # Correlate POS transactions in database
    print("\nCorrelating ingested sessions with POS transactions...")
    from app.database import SessionLocal
    db = SessionLocal()
    try:
        from app.ingestion import correlate_pos_transactions
        correlate_pos_transactions(db, store_id)
        # Also run correlation for store-101 (mock dashboard map) to make sure
        # metrics render in the dashboard correctly
        correlate_pos_transactions(db, "store-101")
    except Exception as e:
        print(f"Failed to run POS correlation: {e}")
    finally:
        db.close()

    print("\nDataset pipeline execution completed successfully!")

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Run the Purplle dataset processing pipeline.")
    parser.add_argument("--sample-rate", type=int, default=150, help="Downsample frame processing rate (default 150)")
    args = parser.parse_args()
    process_cctv_dataset(sample_rate=args.sample_rate)
