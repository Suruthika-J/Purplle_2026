import datetime
import logging
import os
import sys
import time
import numpy as np

# Ensure root of project is in path for imports
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pipeline.detect import PersonDetector
from pipeline.tracker import ByteTracker
from pipeline.reid import ReIDEngine
from pipeline.events import EventGenerator
from pipeline.stream import RedisStreamProducer

# Setup basic logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(name)s: %(message)s',
    handlers=[logging.StreamHandler(sys.stdout)]
)
logger = logging.getLogger("pipeline.runner")

def run(max_frames: int = 1000, fps: float = 5.0, store_id: str = "store-101", camera_id: str = "cam-entry-01"):
    """
    Orchestrates the CCTV video processing pipeline.
    Simulates video frame ingestion, runs person detection, tracks individuals,
    runs re-identification, identifies actions, and publishes structured events.
    """
    logger.info("Initializing Store Intelligence CV Pipeline...")
    
    # Initialize components
    detector = PersonDetector(model_path="yolov8n.pt", use_simulation=True)
    tracker = ByteTracker(iou_threshold=0.3, max_age=30)
    reid_engine = ReIDEngine(similarity_threshold=0.85)
    event_gen = EventGenerator(store_id=store_id, camera_id=camera_id)
    producer = RedisStreamProducer(stream_name="store_events")

    logger.info("Starting frame processing loop...")
    
    frame_id = 0
    frame_delay = 1.0 / fps
    
    # Empty dummy frame to pass into detector (not used by simulation detector)
    dummy_frame = np.zeros((1080, 1920, 3), dtype=np.uint8)

    try:
        while frame_id < max_frames:
            loop_start = time.time()
            current_time = datetime.datetime.utcnow()
            
            # 1. Detection
            detections = detector.detect(dummy_frame, frame_id)
            
            # 2. Tracking
            active_tracks = tracker.update(detections, frame_id)
            
            # 3. Process Events
            events = event_gen.process_tracks(
                active_tracks=active_tracks,
                frame_id=frame_id,
                reid_engine=reid_engine,
                current_time=current_time
            )
            
            # 4. Stream Publish Events
            for event in events:
                producer.publish_event(event)

            frame_id += 1
            if frame_id % 100 == 0:
                logger.info(f"Processed {frame_id} frames. Active tracks in scene: {len(active_tracks)}")

            # Enforce constant FPS timing
            elapsed = time.time() - loop_start
            sleep_time = max(0.001, frame_delay - elapsed)
            time.sleep(sleep_time)

    except KeyboardInterrupt:
        logger.info("Pipeline processing interrupted by user.")
    
    # Finalize exited sessions for any lingering active tracks
    logger.info("Shutting down pipeline and flushing active visitor sessions...")
    flush_events = event_gen.process_tracks([], frame_id, reid_engine, datetime.datetime.utcnow())
    for event in flush_events:
        producer.publish_event(event)
        
    logger.info("Pipeline runner shut down successfully.")

if __name__ == "__main__":
    # Get configuration from env vars if running in Docker
    max_f = int(os.getenv("PIPELINE_MAX_FRAMES", 1500))  # 5 mins of simulation at 5fps
    run_fps = float(os.getenv("PIPELINE_FPS", 5.0))
    run(max_frames=max_f, fps=run_fps)
