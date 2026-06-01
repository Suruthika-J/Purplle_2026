import datetime
from sqlalchemy import Column, String, Integer, Float, Boolean, DateTime, JSON, ForeignKey
from sqlalchemy.orm import relationship
from app.database import Base

class VisitorSession(Base):
    """
    Tracks a visitor's lifecycle in a store across cameras and visits.
    Includes reentry tracking and classification (e.g. staff).
    """
    __tablename__ = "visitor_sessions"

    id = Column(String, primary_key=True, index=True)  # visitor_id
    store_id = Column(String, index=True, nullable=False)
    is_staff = Column(Boolean, default=False, nullable=False)
    first_seen = Column(DateTime, default=datetime.datetime.utcnow, nullable=False)
    last_seen = Column(DateTime, default=datetime.datetime.utcnow, nullable=False)
    reentry_count = Column(Integer, default=0, nullable=False)
    
    # Track the progress of a visitor in the purchasing funnel:
    # ENTRY -> ZONE_VISIT -> BILLING_QUEUE -> PURCHASE
    funnel_state = Column(String, default="ENTRY", nullable=False)
    purchased = Column(Boolean, default=False, nullable=False)
    
    # Store dynamic metadata (like demographic guesses or tracking tags)
    session_metadata = Column(JSON, nullable=True)

    events = relationship("ProcessedEvent", back_populates="visitor_session", cascade="all, delete-orphan")


class ProcessedEvent(Base):
    """
    Stores all granular, structured events emitted by the computer vision pipeline.
    """
    __tablename__ = "processed_events"

    id = Column(String, primary_key=True, index=True)  # event_id
    store_id = Column(String, index=True, nullable=False)
    camera_id = Column(String, index=True, nullable=False)
    visitor_id = Column(String, ForeignKey("visitor_sessions.id", ondelete="CASCADE"), index=True, nullable=False)
    event_type = Column(String, index=True, nullable=False)  # ENTRY, EXIT, ZONE_ENTER, ZONE_EXIT, ZONE_DWELL, etc.
    timestamp = Column(DateTime, index=True, default=datetime.datetime.utcnow, nullable=False)
    zone_id = Column(String, index=True, nullable=True)
    dwell_ms = Column(Integer, nullable=True)
    is_staff = Column(Boolean, default=False, nullable=False)
    confidence = Column(Float, default=1.0, nullable=False)
    event_metadata = Column(JSON, nullable=True)

    visitor_session = relationship("VisitorSession", back_populates="events")


class AnomalyLog(Base):
    """
    Logs anomalies detected by the anomaly engine.
    """
    __tablename__ = "anomaly_logs"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    store_id = Column(String, index=True, nullable=False)
    anomaly_type = Column(String, index=True, nullable=False)  # QUEUE_SPIKE, CONVERSION_DROP, DEAD_ZONE, STALE_CAMERA, etc.
    severity = Column(String, nullable=False)  # INFO, WARN, CRITICAL
    timestamp = Column(DateTime, default=datetime.datetime.utcnow, nullable=False)
    description = Column(String, nullable=False)
    suggested_action = Column(String, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
