import datetime
from sqlalchemy import func
from sqlalchemy.orm import Session
from app.models import VisitorSession, ProcessedEvent
from app.schemas import StoreMetricsResponse, EventType
from app.ingestion import correlate_pos_transactions

def calculate_store_metrics(db: Session, store_id: str) -> StoreMetricsResponse:
    """
    Computes key performance indicators (KPIs) for the specified store.
    Filters out staff activity from visitor metrics to preserve data integrity.
    """
    # Trigger POS transactions correlation to ensure DB is up to date
    correlate_pos_transactions(db, store_id)
    
    # 1. Unique visitors (excluding staff)
    unique_visitors = db.query(VisitorSession).filter(
        VisitorSession.store_id == store_id,
        VisitorSession.is_staff == False
    ).count()

    # 2. Staff count
    staff_count = db.query(VisitorSession).filter(
        VisitorSession.store_id == store_id,
        VisitorSession.is_staff == True
    ).count()

    # 3. Conversion Rate: (Purchased / Unique Visitors) * 100
    converted_visitors = db.query(VisitorSession).filter(
        VisitorSession.store_id == store_id,
        VisitorSession.is_staff == False,
        VisitorSession.purchased == True
    ).count()

    conversion_rate = 0.0
    if unique_visitors > 0:
        conversion_rate = round((converted_visitors / unique_visitors) * 100, 2)

    # 4. Average Zone Dwell Times (in seconds, non-staff)
    dwell_results = db.query(
        ProcessedEvent.zone_id,
        func.avg(ProcessedEvent.dwell_ms)
    ).filter(
        ProcessedEvent.store_id == store_id,
        ProcessedEvent.event_type == EventType.ZONE_DWELL.value,
        ProcessedEvent.is_staff == False,
        ProcessedEvent.zone_id.isnot(None)
    ).group_by(ProcessedEvent.zone_id).all()

    avg_zone_dwell_times = {}
    for zone_id, avg_ms in dwell_results:
        if avg_ms is not None:
            avg_zone_dwell_times[zone_id] = round(float(avg_ms) / 1000.0, 2)
            
    # Ensure all zones are represented
    for z in ["zone-1", "zone-2", "billing-queue"]:
        if z not in avg_zone_dwell_times:
            avg_zone_dwell_times[z] = 0.0

    # 5. Billing Queue Depth
    # Defined as visitors who entered the queue in the last 60 seconds and have not exited
    now = datetime.datetime.utcnow()
    one_minute_ago = now - datetime.timedelta(seconds=60)
    
    # We check active visitor sessions in "BILLING_QUEUE" state
    billing_queue_depth = db.query(VisitorSession).filter(
        VisitorSession.store_id == store_id,
        VisitorSession.is_staff == False,
        VisitorSession.funnel_state == "BILLING_QUEUE",
        VisitorSession.last_seen >= one_minute_ago
    ).count()

    # 6. Queue Abandonment Rate: (BILLING_QUEUE_ABANDON / BILLING_QUEUE_JOIN) * 100
    joins = db.query(ProcessedEvent).filter(
        ProcessedEvent.store_id == store_id,
        ProcessedEvent.event_type == EventType.BILLING_QUEUE_JOIN.value,
        ProcessedEvent.is_staff == False
    ).count()

    abandons = db.query(ProcessedEvent).filter(
        ProcessedEvent.store_id == store_id,
        ProcessedEvent.event_type == EventType.BILLING_QUEUE_ABANDON.value,
        ProcessedEvent.is_staff == False
    ).count()

    abandonment_rate = 0.0
    if joins > 0:
        abandonment_rate = round((abandons / joins) * 100, 2)

    # 7. Purchase Correlation
    # Ratio of visitors who joined the billing queue and ended up making a purchase
    queue_visitors = db.query(VisitorSession).filter(
        VisitorSession.store_id == store_id,
        VisitorSession.is_staff == False,
        VisitorSession.funnel_state.in_(["BILLING_QUEUE", "PURCHASE"])
    ).count()
    
    purchase_correlation = 0.0
    if queue_visitors > 0:
        purchase_correlation = round((converted_visitors / queue_visitors) * 100, 2)

    # 8. Zone Popularity: Total visits (ZONE_ENTER events) per zone
    popularity_results = db.query(
        ProcessedEvent.zone_id,
        func.count(ProcessedEvent.id)
    ).filter(
        ProcessedEvent.store_id == store_id,
        ProcessedEvent.event_type == EventType.ZONE_ENTER.value,
        ProcessedEvent.is_staff == False,
        ProcessedEvent.zone_id.isnot(None)
    ).group_by(ProcessedEvent.zone_id).all()

    zone_popularity = {}
    for zone_id, count in popularity_results:
        zone_popularity[zone_id] = int(count)
        
    for z in ["zone-1", "zone-2", "billing-queue"]:
        if z not in zone_popularity:
            zone_popularity[z] = 0

    # 9. Average Session Duration
    duration_results = db.query(
        func.avg(
            func.julianday(VisitorSession.last_seen) - func.julianday(VisitorSession.first_seen)
        )
    ).filter(
        VisitorSession.store_id == store_id,
        VisitorSession.is_staff == False
    ).scalar()

    # SQLite returns difference in fractional days. Postgres requires different extraction.
    # To handle database engines consistently, let's calculate manually or normalize.
    # We can fetch first_seen and last_seen difference:
    avg_session_duration = 0.0
    
    # Calculate across all non-staff sessions in DB:
    sessions = db.query(VisitorSession.first_seen, VisitorSession.last_seen).filter(
        VisitorSession.store_id == store_id,
        VisitorSession.is_staff == False
    ).all()
    
    if sessions:
        total_seconds = sum((s.last_seen - s.first_seen).total_seconds() for s in sessions)
        avg_session_duration = round(total_seconds / len(sessions), 2)

    return StoreMetricsResponse(
        store_id=store_id,
        unique_visitors=unique_visitors,
        staff_count=staff_count,
        conversion_rate=conversion_rate,
        avg_zone_dwell_times=avg_zone_dwell_times,
        billing_queue_depth=billing_queue_depth,
        queue_abandonment_rate=abandonment_rate,
        purchase_correlation=purchase_correlation,
        zone_popularity=zone_popularity,
        avg_session_duration_seconds=avg_session_duration
    )
