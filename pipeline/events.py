import datetime
import logging
import uuid
from typing import Dict, List, Optional
from pipeline.tracker import TrackState

logger = logging.getLogger("pipeline.events")

# Store layout zone bounding boxes [xmin, ymin, xmax, ymax] (1920x1080 resolution)
ZONES = {
    "zone-1": [300, 200, 800, 700],      # Main cosmetics section
    "zone-2": [800, 100, 1100, 600],     # Haircare/skincare section
    "billing-queue": [1100, 400, 1400, 700]  # Checkout line zone
}

def get_active_zone(box: list) -> Optional[str]:
    """
    Determines which zone a bounding box center belongs to.
    """
    xmin, ymin, xmax, ymax = box
    cx = (xmin + xmax) / 2
    cy = (ymin + ymax) / 2

    for zone_id, zone_box in ZONES.items():
        z_xmin, z_ymin, z_xmax, z_ymax = zone_box
        if z_xmin <= cx <= z_xmax and z_ymin <= cy <= z_ymax:
            return zone_id
    return None


class EventGenerator:
    """
    Processes track transitions across frames to generate store intelligence events.
    Handles entry/exit boundaries, zone dwell, staff classification,
    and billing queue join/abandonment.
    """
    def __init__(self, store_id: str, camera_id: str):
        self.store_id = store_id
        self.camera_id = camera_id
        
        # Track historical states to compute events
        # track_id -> dict: { "last_zone": str, "zone_entry_time": datetime, "entered": bool, "in_queue_since": datetime }
        self.track_states = {}
        
        # Mapping of track_id to assigned visitor_id (resolved by Re-ID)
        self.track_visitor_map = {}

    def process_tracks(self, active_tracks: List[TrackState], frame_id: int, reid_engine, current_time: datetime.datetime) -> List[dict]:
        """
        Processes tracks in the current frame and returns a list of generated events.
        """
        events = []
        active_track_ids = set()

        for track in active_tracks:
            tid = track.track_id
            active_track_ids.add(tid)
            box = track.box
            confidence = track.confidence
            
            # 1. Resolve Visitor Identity using ReID Engine
            if tid not in self.track_visitor_map:
                # Generate/retrieve embedding
                embedding = reid_engine.get_embedding(None, box, sim_id=track.sim_id)
                visitor_id, similarity = reid_engine.match_visitor(embedding)
                
                is_reentry = False
                if visitor_id is not None:
                    # Match found! Visitor is returning (Re-entry)
                    self.track_visitor_map[tid] = visitor_id
                    is_reentry = True
                    logger.info(f"Re-entry detected! Match found for visitor: {visitor_id} (Similarity: {similarity:.2f})")
                else:
                    # New visitor
                    visitor_id = f"visitor-{uuid.uuid4().hex[:6]}" if not track.sim_id else track.sim_id
                    self.track_visitor_map[tid] = visitor_id
                    reid_engine.register_visitor(visitor_id, embedding)
                
                # Setup initial track state tracker
                self.track_states[tid] = {
                    "last_zone": None,
                    "zone_entry_time": current_time,
                    "entered": False,
                    "in_queue_since": None,
                    "abandoned_queue": False,
                    "is_staff": track.is_staff or False
                }
                
                # Emit ENTRY event
                events.append(self._create_event(
                    visitor_id=visitor_id,
                    event_type="ENTRY",
                    timestamp=current_time,
                    is_staff=track.is_staff,
                    confidence=confidence,
                    metadata={"frame_id": frame_id, "reid_match": is_reentry}
                ))

                if is_reentry:
                    # Emit REENTRY event
                    events.append(self._create_event(
                        visitor_id=visitor_id,
                        event_type="REENTRY",
                        timestamp=current_time,
                        is_staff=track.is_staff,
                        confidence=confidence,
                        metadata={"frame_id": frame_id, "matching_similarity": similarity}
                    ))

            visitor_id = self.track_visitor_map[tid]
            state = self.track_states[tid]
            is_staff = state["is_staff"]

            # Staff classification heuristics (in case not flagged by simulation)
            # If the track dwells in the store for an extremely long period
            # and traverses between zones multiple times, class it as staff.
            # (Handled simply by is_staff flag in simulation for robustness).

            # 2. Zone Transition Logic
            current_zone = get_active_zone(box)
            last_zone = state["last_zone"]

            if current_zone != last_zone:
                # Visitor exited the previous zone
                if last_zone is not None:
                    dwell_duration = current_time - state["zone_entry_time"]
                    dwell_ms = int(dwell_duration.total_seconds() * 1000)

                    # Emit ZONE_EXIT and ZONE_DWELL events
                    events.append(self._create_event(
                        visitor_id=visitor_id,
                        event_type="ZONE_EXIT",
                        timestamp=current_time,
                        zone_id=last_zone,
                        dwell_ms=dwell_ms,
                        is_staff=is_staff,
                        confidence=confidence,
                        metadata={"frame_id": frame_id}
                    ))
                    events.append(self._create_event(
                        visitor_id=visitor_id,
                        event_type="ZONE_DWELL",
                        timestamp=current_time,
                        zone_id=last_zone,
                        dwell_ms=dwell_ms,
                        is_staff=is_staff,
                        confidence=confidence,
                        metadata={"frame_id": frame_id}
                    ))

                    # Queue Abandonment Heuristic:
                    # If leaving billing queue without crossing the exit boundary directly
                    # and staying in the queue for a decent duration (e.g. >10 seconds)
                    if last_zone == "billing-queue" and not state["abandoned_queue"]:
                        dwell_sec = dwell_ms / 1000.0
                        # Check if they are leaving the queue but NOT exiting the store immediately.
                        # Let's say if their box is still far from exit coordinates (x > 1600 is exit area)
                        # We flag it as queue abandonment.
                        cx = (box[0] + box[2]) / 2.0
                        if cx < 1500 and dwell_sec > 10.0:
                            state["abandoned_queue"] = True
                            events.append(self._create_event(
                                visitor_id=visitor_id,
                                event_type="BILLING_QUEUE_ABANDON",
                                timestamp=current_time,
                                zone_id="billing-queue",
                                dwell_ms=dwell_ms,
                                is_staff=is_staff,
                                confidence=confidence,
                                metadata={"frame_id": frame_id, "reason": "left_queue_line"}
                            ))

                # Visitor entered the new zone
                if current_zone is not None:
                    state["zone_entry_time"] = current_time
                    events.append(self._create_event(
                        visitor_id=visitor_id,
                        event_type="ZONE_ENTER",
                        timestamp=current_time,
                        zone_id=current_zone,
                        is_staff=is_staff,
                        confidence=confidence,
                        metadata={"frame_id": frame_id}
                    ))

                    # Track billing queue joins
                    if current_zone == "billing-queue":
                        state["in_queue_since"] = current_time
                        events.append(self._create_event(
                            visitor_id=visitor_id,
                            event_type="BILLING_QUEUE_JOIN",
                            timestamp=current_time,
                            zone_id="billing-queue",
                            is_staff=is_staff,
                            confidence=confidence,
                            metadata={"frame_id": frame_id}
                        ))

                state["last_zone"] = current_zone

        # 3. Handle Disappeared Tracks (Exit Detection)
        disappeared_tids = set(self.track_states.keys()) - active_track_ids
        for tid in disappeared_tids:
            visitor_id = self.track_visitor_map[tid]
            state = self.track_states[tid]
            is_staff = state["is_staff"]
            
            # Emit ZONE_EXIT and ZONE_DWELL for their active zone
            if state["last_zone"] is not None:
                dwell_duration = current_time - state["zone_entry_time"]
                dwell_ms = int(dwell_duration.total_seconds() * 1000)
                events.append(self._create_event(
                    visitor_id=visitor_id,
                    event_type="ZONE_EXIT",
                    timestamp=current_time,
                    zone_id=state["last_zone"],
                    dwell_ms=dwell_ms,
                    is_staff=is_staff,
                    confidence=1.0,
                    metadata={"frame_id": frame_id, "disappeared": True}
                ))
                events.append(self._create_event(
                    visitor_id=visitor_id,
                    event_type="ZONE_DWELL",
                    timestamp=current_time,
                    zone_id=state["last_zone"],
                    dwell_ms=dwell_ms,
                    is_staff=is_staff,
                    confidence=1.0,
                    metadata={"frame_id": frame_id, "disappeared": True}
                ))

            # Trigger EXIT event
            # Standard purchase flag assignment: If they spent time in billing queue
            # and did NOT abandon, they converted!
            purchased = False
            if state["last_zone"] == "billing-queue" and not state["abandoned_queue"]:
                purchased = True
            
            events.append(self._create_event(
                visitor_id=visitor_id,
                event_type="EXIT",
                timestamp=current_time,
                is_staff=is_staff,
                confidence=1.0,
                metadata={"frame_id": frame_id, "purchased": purchased}
            ))

            # Clean up track state cache
            del self.track_states[tid]
            del self.track_visitor_map[tid]

        return events

    def _create_event(self, visitor_id: str, event_type: str, timestamp: datetime.datetime, 
                      zone_id: Optional[str] = None, dwell_ms: Optional[int] = None, 
                      is_staff: bool = False, confidence: float = 1.0, metadata: dict = None) -> dict:
        """
        Formats an event payload matching the event schema exactly.
        """
        return {
            "event_id": str(uuid.uuid4()),
            "store_id": self.store_id,
            "camera_id": self.camera_id,
            "visitor_id": visitor_id,
            "event_type": event_type,
            "timestamp": timestamp.isoformat() + "Z",  # Enforce ISO-8601 UTC format
            "zone_id": zone_id,
            "dwell_ms": dwell_ms,
            "is_staff": is_staff,
            "confidence": float(confidence),
            "metadata": metadata or {}
        }
