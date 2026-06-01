from sqlalchemy import func
from sqlalchemy.orm import Session
from app.models import ProcessedEvent
from app.schemas import StoreHeatmapResponse, HeatmapPoint, EventType

def calculate_store_heatmap(db: Session, store_id: str) -> StoreHeatmapResponse:
    """
    Generates spatial aggregate activity details for zones in the store.
    Computes intensity scores based on visitor footfall and average dwell times.
    """
    # Query unique visitor count per zone
    count_results = db.query(
        ProcessedEvent.zone_id,
        func.count(func.distinct(ProcessedEvent.visitor_id))
    ).filter(
        ProcessedEvent.store_id == store_id,
        ProcessedEvent.event_type == EventType.ZONE_ENTER.value,
        ProcessedEvent.is_staff == False,
        ProcessedEvent.zone_id.isnot(None)
    ).group_by(ProcessedEvent.zone_id).all()

    visitor_counts = {zone_id: int(count) for zone_id, count in count_results}

    # Query average dwell times per zone
    dwell_results = db.query(
        ProcessedEvent.zone_id,
        func.avg(ProcessedEvent.dwell_ms)
    ).filter(
        ProcessedEvent.store_id == store_id,
        ProcessedEvent.event_type == EventType.ZONE_DWELL.value,
        ProcessedEvent.is_staff == False,
        ProcessedEvent.zone_id.isnot(None)
    ).group_by(ProcessedEvent.zone_id).all()

    dwell_times = {zone_id: float(avg_ms) / 1000.0 for zone_id, avg_ms in dwell_results if avg_ms is not None}

    # Populate defaults for defined zones
    all_zones = ["zone-1", "zone-2", "billing-queue"]
    points = []
    
    max_visitors = max(visitor_counts.values()) if visitor_counts else 0

    for zone_id in all_zones:
        count = visitor_counts.get(zone_id, 0)
        avg_dwell = round(dwell_times.get(zone_id, 0.0), 2)
        
        # Calculate intensity as normalized ratio (0.0 to 1.0) of visitors
        intensity = 0.0
        if max_visitors > 0:
            intensity = round(count / max_visitors, 4)

        points.append(HeatmapPoint(
            zone_id=zone_id,
            visitor_count=count,
            avg_dwell_seconds=avg_dwell,
            activity_intensity=intensity
        ))

    return StoreHeatmapResponse(
        store_id=store_id,
        zones=points
    )
