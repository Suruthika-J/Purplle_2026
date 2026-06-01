import os
import sys
import time
import datetime
import cv2
import numpy as np

# Ensure root of project is in path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from pipeline.detect import PersonDetector
from pipeline.tracker import ByteTracker
from pipeline.reid import ReIDEngine
from pipeline.events import EventGenerator
from pipeline.stream import RedisStreamProducer

def process_video(video_path: str, store_id: str = "store-101", camera_id: str = "cam-entry-01", sample_rate: int = 5):
    """
    Reads a real CCTV video file, runs person detection via YOLOv8,
    tracks movement, generates store telemetry events, and ingests them.
    """
    if not os.path.exists(video_path):
        print(f"Error: Video file not found at: {video_path}")
        return

    print(f"\n=======================================================")
    print(f"[VIDEO START] Starting analysis on real CCTV video: {video_path}")
    print(f"[CONFIG] Store ID: {store_id} | Camera ID: {camera_id}")
    print(f"=======================================================\n")

    # Initialize components with simulation disabled
    detector = PersonDetector(model_path="yolov8n.pt", use_simulation=False)
    tracker = ByteTracker(iou_threshold=0.3, max_age=30)
    reid_engine = ReIDEngine(similarity_threshold=0.85)
    event_gen = EventGenerator(store_id=store_id, camera_id=camera_id)
    producer = RedisStreamProducer(stream_name="store_events")

    # Open video capture
    cap = cv2.VideoCapture(video_path)
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    print(f"Total Frames in Video: {total_frames} | Video FPS: {fps:.2f}")

    frame_id = 0
    processed_count = 0

    try:
        while cap.isOpened():
            ret, frame = cap.read()
            if not ret:
                break

            # Sample frames to speed up processing (e.g. process 1 frame every 'sample_rate' frames)
            if frame_id % sample_rate == 0:
                current_time = datetime.datetime.utcnow()
                
                # 1. Detect people in frame using YOLOv8
                detections = detector.detect(frame, frame_id)
                
                # 2. Update tracks (IoU matching)
                active_tracks = tracker.update(detections, frame_id)
                
                # 3. Process events (Zone entry/exit/dwell/queue)
                events = event_gen.process_tracks(
                    active_tracks=active_tracks,
                    frame_id=frame_id,
                    reid_engine=reid_engine,
                    current_time=current_time
                )
                
                # 4. Ingest events (HTTP fallback will send directly to FastAPI backend)
                for event in events:
                    producer.publish_event(event)

                processed_count += 1
                if processed_count % 50 == 0:
                    percent = (frame_id / total_frames) * 100
                    print(f"Progress: {percent:.1f}% ({frame_id}/{total_frames} frames) | Active tracks: {len(active_tracks)}")

            frame_id += 1

    except KeyboardInterrupt:
        print("\nProcessing interrupted by user.")
    finally:
        cap.release()
        
    # Flush any lingering sessions at the end
    print("\nFlushing final tracks...")
    flush_events = event_gen.process_tracks([], frame_id, reid_engine, datetime.datetime.utcnow())
    for event in flush_events:
        producer.publish_event(event)

    print("\nCCTV Video processing completed successfully!")

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Process a real CCTV footage video file.")
    parser.add_argument("video_path", type=str, help="Path to the sample video file (.mp4, etc.)")
    parser.add_argument("--store", type=str, default="store-101", help="Store ID to associate events with")
    parser.add_argument("--camera", type=str, default="cam-entry-01", help="Camera ID (e.g. cam-entry-01, cam-skincare-02)")
    parser.add_argument("--sample-rate", type=int, default=5, help="Process every Nth frame (speeds up processing)")
    
    args = parser.parse_args()
    process_video(args.video_path, store_id=args.store, camera_id=args.camera, sample_rate=args.sample_rate)
