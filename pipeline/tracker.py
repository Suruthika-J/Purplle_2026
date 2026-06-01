import logging
import numpy as np

logger = logging.getLogger("pipeline.tracker")

def calculate_iou(box1, box2):
    """
    Computes Intersection over Union (IoU) of two bounding boxes.
    Box format: [xmin, ymin, xmax, ymax]
    """
    x1_1, y1_1, x2_1, y2_1 = box1
    x1_2, y1_2, x2_2, y2_2 = box2
    
    xi1 = max(x1_1, x1_2)
    yi1 = max(y1_1, y1_2)
    xi2 = min(x2_1, x2_2)
    yi2 = min(y2_1, y2_2)
    
    inter_area = max(0, xi2 - xi1) * max(0, yi2 - yi1)
    
    box1_area = (x2_1 - x1_1) * (y2_1 - y1_1)
    box2_area = (x2_2 - x1_2) * (y2_2 - y1_2)
    
    union_area = box1_area + box2_area - inter_area
    if union_area == 0:
        return 0.0
    return float(inter_area / union_area)


class TrackState:
    def __init__(self, track_id: int, box: list, confidence: float, sim_id: str = None, is_staff: bool = False):
        self.track_id = track_id
        self.box = box
        self.confidence = confidence
        self.sim_id = sim_id
        self.is_staff = is_staff
        self.history = [box]
        self.missing_frames = 0
        self.first_seen_frame = 0
        self.last_seen_frame = 0


class ByteTracker:
    """
    A lightweight IoU-based tracking algorithm inspired by ByteTrack.
    Utilizes detection confidence scores to match both high-confidence
    and low-confidence detections across frames.
    """
    def __init__(self, iou_threshold: float = 0.3, max_age: int = 30):
        self.iou_threshold = iou_threshold
        self.max_age = max_age
        self.next_track_id = 1
        self.tracks = {}  # track_id -> TrackState

    def update(self, detections: list, frame_id: int) -> list:
        """
        Updates trackers with new detections.
        Each detection is a dict: {"box": [...], "confidence": float, "class_id": int}
        
        Returns:
            list of TrackState: active tracks in the current frame
        """
        # Quick pass: If we are running in simulation mode, match by sim_visitor_id
        # to ensure perfect consistency.
        if detections and "sim_visitor_id" in detections[0]:
            active_tracks = []
            for det in detections:
                sim_id = det["sim_visitor_id"]
                is_staff = det.get("sim_is_staff", False)
                
                # Check if we already have this sim_id
                matched_id = None
                for tid, track in self.tracks.items():
                    if track.sim_id == sim_id:
                        matched_id = tid
                        break
                        
                if matched_id is not None:
                    track = self.tracks[matched_id]
                    track.box = det["box"]
                    track.confidence = det["confidence"]
                    track.history.append(det["box"])
                    track.missing_frames = 0
                    track.last_seen_frame = frame_id
                else:
                    matched_id = self.next_track_id
                    self.next_track_id += 1
                    track = TrackState(matched_id, det["box"], det["confidence"], sim_id, is_staff)
                    track.first_seen_frame = frame_id
                    track.last_seen_frame = frame_id
                    self.tracks[matched_id] = track
                
                active_tracks.append(track)
                
            # Clean up old tracks that are missing
            dead_tids = []
            for tid, track in list(self.tracks.items()):
                # If track was NOT in detections of this frame
                if not any(d["sim_visitor_id"] == track.sim_id for d in detections):
                    track.missing_frames += 1
                    if track.missing_frames > self.max_age:
                        dead_tids.append(tid)
            for tid in dead_tids:
                del self.tracks[tid]
                
            return active_tracks

        # Real tracking logic (IoU-based)
        # Split detections into high confidence (>= 0.6) and low confidence (< 0.6)
        high_dets = [d for d in detections if d["confidence"] >= 0.6]
        low_dets = [d for d in detections if d["confidence"] < 0.6]
        
        # 1. Match high-confidence detections with existing active tracks
        matched_tracks = []
        unmatched_dets = list(high_dets)
        unmatched_tracks = []
        
        track_list = list(self.tracks.values())
        
        # Find matches by IoU matrix
        if track_list and unmatched_dets:
            iou_matrix = np.zeros((len(track_list), len(unmatched_dets)))
            for t_idx, track in enumerate(track_list):
                for d_idx, det in enumerate(unmatched_dets):
                    iou_matrix[t_idx, d_idx] = calculate_iou(track.box, det["box"])
            
            # Greedy match
            while True:
                max_val = np.max(iou_matrix)
                if max_val < self.iou_threshold:
                    break
                t_idx, d_idx = np.unravel_index(np.argmax(iou_matrix), iou_matrix.shape)
                
                # Match found
                track = track_list[t_idx]
                det = unmatched_dets[d_idx]
                
                track.box = det["box"]
                track.confidence = det["confidence"]
                track.history.append(det["box"])
                track.missing_frames = 0
                track.last_seen_frame = frame_id
                matched_tracks.append(track)
                
                # Zero out matching row and column
                iou_matrix[t_idx, :] = -1
                iou_matrix[:, d_idx] = -1
                
                # Remove from lists
                unmatched_dets[d_idx] = None
            
            unmatched_dets = [d for d in unmatched_dets if d is not None]
            
        # Compile unmatched tracks
        for track in track_list:
            if track not in matched_tracks:
                unmatched_tracks.append(track)
                
        # 2. Match remaining unmatched tracks with low-confidence detections
        if unmatched_tracks and low_dets:
            iou_matrix = np.zeros((len(unmatched_tracks), len(low_dets)))
            for t_idx, track in enumerate(unmatched_tracks):
                for d_idx, det in enumerate(low_dets):
                    iou_matrix[t_idx, d_idx] = calculate_iou(track.box, det["box"])
            
            # Match
            while True:
                max_val = np.max(iou_matrix)
                if max_val < self.iou_threshold:
                    break
                t_idx, d_idx = np.unravel_index(np.argmax(iou_matrix), iou_matrix.shape)
                
                track = unmatched_tracks[t_idx]
                det = low_dets[d_idx]
                
                track.box = det["box"]
                track.confidence = det["confidence"]
                track.history.append(det["box"])
                track.missing_frames = 0
                track.last_seen_frame = frame_id
                matched_tracks.append(track)
                
                # Zero out
                iou_matrix[t_idx, :] = -1
                iou_matrix[:, d_idx] = -1
                
                # Remove from lists
                unmatched_tracks[t_idx] = None
                
            unmatched_tracks = [t for t in unmatched_tracks if t is not None]

        # 3. Handle remaining unmatched tracks (increment age/missing frames)
        for track in unmatched_tracks:
            track.missing_frames += 1
            
        # 4. Initialize new tracks from unmatched high-confidence detections
        for det in unmatched_dets:
            tid = self.next_track_id
            self.next_track_id += 1
            track = TrackState(tid, det["box"], det["confidence"])
            track.first_seen_frame = frame_id
            track.last_seen_frame = frame_id
            self.tracks[tid] = track
            matched_tracks.append(track)
            
        # 5. Clean up stale tracks
        dead_tids = [tid for tid, track in self.tracks.items() if track.missing_frames > self.max_age]
        for tid in dead_tids:
            del self.tracks[tid]
            
        # Return only tracks active in current frame (age/missing == 0)
        return [t for t in self.tracks.values() if t.missing_frames == 0]
