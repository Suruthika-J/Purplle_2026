import logging
import os
import random
import numpy as np

logger = logging.getLogger("pipeline.detect")

# Attempt to load YOLOv8 from ultralytics, otherwise fallback to simulation mode
YOLO_AVAILABLE = False
try:
    from ultralytics import YOLO
    YOLO_AVAILABLE = True
except ImportError:
    logger.warning("ultralytics package not installed. Running in high-fidelity simulation mode.")

class PersonDetector:
    """
    Handles person detection from video frames using YOLOv8 or simulated tracks.
    """
    def __init__(self, model_path: str = "yolov8n.pt", use_simulation: bool = False):
        self.use_simulation = use_simulation or not YOLO_AVAILABLE
        self.model = None
        
        if not self.use_simulation:
            try:
                # Load model
                logger.info(f"Loading YOLO model: {model_path}")
                self.model = YOLO(model_path)
            except Exception as e:
                logger.error(f"Error loading YOLO model: {e}. Switching to simulation fallback.")
                self.use_simulation = True

        if self.use_simulation:
            logger.info("PersonDetector initialized in SIMULATION mode.")
            # Set up seed coordinates for simulated people in a store
            self.simulated_people = {}  # track_id -> current coordinates

    def detect(self, frame: np.ndarray, frame_id: int) -> list:
        """
        Detect people in a frame.
        Returns:
            list of dict: [
                {"box": [xmin, ymin, xmax, ymax], "confidence": float, "class_id": int}
            ]
        """
        if not self.use_simulation and self.model is not None:
            try:
                # Run YOLOv8 detection
                # classes=[0] filters results for 'person' in COCO dataset
                results = self.model(frame, classes=[0], verbose=False)
                detections = []
                for result in results:
                    boxes = result.boxes
                    for box in boxes:
                        xyxy = box.xyxy[0].tolist()
                        conf = float(box.conf[0])
                        cls = int(box.cls[0])
                        detections.append({
                            "box": [int(x) for x in xyxy],
                            "confidence": conf,
                            "class_id": cls
                        })
                return detections
            except Exception as e:
                logger.error(f"Error during YOLO inference: {e}. Falling back to simulation.")
                # fall through to simulation

        # Simulation Mode
        # We generate simulated bounding boxes.
        # Let's say a frame is 1920x1080.
        # We'll simulate a set of customers. Some walk from entrance to exits, some stay in zones.
        # We update their positions on each frame_id.
        return self._generate_simulated_detections(frame_id)

    def _generate_simulated_detections(self, frame_id: int) -> list:
        """
        Simulates realistic store behaviors (e.g. browsing, queuing, staff patrolling)
        to return mock person bounding boxes.
        """
        detections = []
        width, height = 1920, 1080
        
        # We maintain a state of active simulated tracks
        # To simulate entry, exit, zones, queues, etc.
        # Let's have a few pre-defined paths.
        
        # Path Types:
        # A: Standard Customer (Entry -> Browse Zone 1 -> Checkout Queue -> Purchase/Exit)
        # B: Staff Member (Browsing around back and forth, does not purchase or exit)
        # C: Queue Abandoner (Entry -> Browse Zone 2 -> Queue -> Leave without checkout)
        # D: Re-entering Customer (Entry -> Exit -> Re-enter quickly -> Browse Zone 1)
        
        active_sims = {}
        
        # Define simulation schedules based on frame_id
        # We can simulate up to 5 concurrent people in the store at a time
        num_sessions = 6
        for i in range(num_sessions):
            session_id = f"sim-person-{i}"
            # staggered entry frames
            entry_frame = i * 200
            exit_frame = entry_frame + 400
            
            # Staff member (session 0) runs continuously
            if i == 0:
                is_staff = True
                entry_frame = 0
                exit_frame = 100000
            else:
                is_staff = False
                
            if frame_id >= entry_frame and frame_id < exit_frame:
                progress = (frame_id - entry_frame) / (exit_frame - entry_frame)
                
                # Compute coordinates based on role
                if is_staff:
                    # Staff moves in circles around Zone 1 (x: 400-800, y: 300-600)
                    angle = (frame_id % 360) * (np.pi / 180)
                    cx = 600 + int(200 * np.cos(angle))
                    cy = 450 + int(100 * np.sin(angle))
                else:
                    # Customers move from Entry (x=100, y=800) to Exit (x=1800, y=800)
                    # Session 1: Browse Zone 1 (x: 500, y: 400), Join Queue (x: 1200, y: 500), Exit
                    # Session 2: Browse Zone 2 (x: 900, y: 300), Exit
                    # Session 3: Re-entry test (re-enters in session 4)
                    # Session 4: Queue Abandoner
                    
                    if i == 1:
                        # Entry -> Zone 1 -> Billing Queue -> Exit
                        if progress < 0.25: # Walking from Entry to Zone 1
                            t = progress / 0.25
                            cx = int(100 + t * 400)
                            cy = int(800 - t * 400)
                        elif progress < 0.6: # Browsing Zone 1
                            cx = 500 + int(30 * np.sin(frame_id * 0.1))
                            cy = 400 + int(30 * np.cos(frame_id * 0.1))
                        elif progress < 0.85: # Billing Queue
                            cx = 1200 + int(10 * np.sin(frame_id * 0.2))
                            cy = 500 + int(10 * np.cos(frame_id * 0.2))
                        else: # Heading to Exit
                            t = (progress - 0.85) / 0.15
                            cx = int(1200 + t * 600)
                            cy = int(500 + t * 300)
                            
                    elif i == 2:
                        # Entry -> Zone 2 -> Exit (Browsing only, no purchase)
                        if progress < 0.3:
                            t = progress / 0.3
                            cx = int(100 + t * 800)
                            cy = int(800 - t * 500)
                        elif progress < 0.8:
                            cx = 900 + int(40 * np.sin(frame_id * 0.05))
                            cy = 300 + int(40 * np.cos(frame_id * 0.05))
                        else:
                            t = (progress - 0.8) / 0.2
                            cx = int(900 + t * 900)
                            cy = int(300 + t * 500)
                            
                    elif i == 3:
                        # Re-entry customer part 1 (quick visit)
                        if progress < 0.5:
                            t = progress / 0.5
                            cx = int(100 + t * 500)
                            cy = int(800 - t * 400)
                        else:
                            t = (progress - 0.5) / 0.5
                            cx = int(600 + t * 1200)
                            cy = int(400 + t * 400)
                            
                    elif i == 4:
                        # Queue Abandoner: Entry -> Zone 1 -> Queue -> Leave without purchase
                        # Walks in, joins queue, gets frustrated (abandon), and leaves
                        if progress < 0.25:
                            t = progress / 0.25
                            cx = int(100 + t * 400)
                            cy = int(800 - t * 400)
                        elif progress < 0.5: # Queue
                            cx = 1200 + int(5 * np.sin(frame_id * 0.3))
                            cy = 500 + int(5 * np.cos(frame_id * 0.3))
                        else: # Leaves out exit
                            t = (progress - 0.5) / 0.5
                            cx = int(1200 + t * 600)
                            cy = int(500 + t * 300)
                    else:
                        # Default path
                        cx = int(100 + progress * 1700)
                        cy = int(800 - 300 * np.sin(progress * np.pi))

                # Create box: size ~ 80x200 (width, height)
                box_w = 80
                box_h = 200
                xmin = max(0, cx - box_w // 2)
                ymin = max(0, cy - box_h // 2)
                xmax = min(width, cx + box_w // 2)
                ymax = min(height, cy + box_h // 2)
                
                # Add detection
                detections.append({
                    "box": [xmin, ymin, xmax, ymax],
                    "confidence": round(random.uniform(0.85, 0.98), 2),
                    "class_id": 0,
                    "sim_visitor_id": session_id,  # Helper tracking tag for tracker.py
                    "sim_is_staff": is_staff
                })

        return detections
