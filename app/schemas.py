from datetime import datetime
from enum import Enum
from typing import Dict, List, Optional, Any
from pydantic import BaseModel, Field, field_validator

class EventType(str, Enum):
    ENTRY = "ENTRY"
    EXIT = "EXIT"
    ZONE_ENTER = "ZONE_ENTER"
    ZONE_EXIT = "ZONE_EXIT"
    ZONE_DWELL = "ZONE_DWELL"
    BILLING_QUEUE_JOIN = "BILLING_QUEUE_JOIN"
    BILLING_QUEUE_ABANDON = "BILLING_QUEUE_ABANDON"
    REENTRY = "REENTRY"
    PURCHASE = "PURCHASE"  # Added to simulate checkout completion in the funnel


class EventIngestSchema(BaseModel):
    """
    Validated Pydantic model for incoming store intelligence events.
    Matches the required event schema exactly.
    """
    event_id: str = Field(..., description="Unique UUID for the event")
    store_id: str = Field(..., description="Identifier of the retail store")
    camera_id: str = Field(..., description="CCTV Camera identifier")
    visitor_id: str = Field(..., description="Tracked visitor identifier")
    event_type: EventType = Field(..., description="Type of behavioral event")
    timestamp: datetime = Field(..., description="Timestamp of the detection event")
    zone_id: Optional[str] = Field(None, description="Active store zone if applicable")
    dwell_ms: Optional[int] = Field(None, description="Time spent in zone in milliseconds")
    is_staff: bool = Field(False, description="Flag indicating if visitor is classified as staff")
    confidence: float = Field(1.0, description="Detections confidence score between 0.0 and 1.0")
    metadata: Optional[Dict[str, Any]] = Field(default_factory=dict, description="Additional context fields")

    # Add custom validation for confidence and dwell time
    @field_validator("confidence")
    @classmethod
    def validate_confidence(cls, value: float) -> float:
        if not (0.0 <= value <= 1.0):
            raise ValueError("Confidence must be between 0.0 and 1.0")
        return value

    @field_validator("dwell_ms")
    @classmethod
    def validate_dwell_ms(cls, value: Optional[int]) -> Optional[int]:
        if value is not None and value < 0:
            raise ValueError("Dwell time (ms) cannot be negative")
        return value

    class Config:
        from_attributes = True
        json_schema_extra = {
            "example": {
                "event_id": "550e8400-e29b-41d4-a716-446655440000",
                "store_id": "store-101",
                "camera_id": "cam-entry-01",
                "visitor_id": "visitor-983",
                "event_type": "ENTRY",
                "timestamp": "2026-05-31T12:51:10Z",
                "zone_id": None,
                "dwell_ms": None,
                "is_staff": False,
                "confidence": 0.94,
                "metadata": {}
            }
        }


# API RESPONSE SCHEMAS

class IngestResponse(BaseModel):
    status: str
    processed_count: int
    failed_count: int
    errors: Optional[List[Dict[str, Any]]] = None


class StoreMetricsResponse(BaseModel):
    store_id: str
    unique_visitors: int
    staff_count: int
    conversion_rate: float
    avg_zone_dwell_times: Dict[str, float]  # Zone -> avg dwell seconds
    billing_queue_depth: int
    queue_abandonment_rate: float
    purchase_correlation: float
    zone_popularity: Dict[str, int]  # Zone -> visit count
    avg_session_duration_seconds: float


class FunnelStep(BaseModel):
    step_name: str
    count: int
    conversion_percent: float  # Percent of total entries
    dropoff_percent: float     # Percent drop from previous step


class StoreFunnelResponse(BaseModel):
    store_id: str
    funnel: List[FunnelStep]


class HeatmapPoint(BaseModel):
    zone_id: str
    visitor_count: int
    avg_dwell_seconds: float
    activity_intensity: float  # Derived normalization score (0 to 1)


class StoreHeatmapResponse(BaseModel):
    store_id: str
    zones: List[HeatmapPoint]


class AnomalyResponse(BaseModel):
    id: int
    store_id: str
    anomaly_type: str
    severity: str
    timestamp: datetime
    description: str
    suggested_action: str


class ServiceStatus(BaseModel):
    status: str
    latency_ms: float
    details: Optional[str] = None


class HealthResponse(BaseModel):
    status: str
    database: ServiceStatus
    redis: ServiceStatus
    system_load: Optional[float] = None
