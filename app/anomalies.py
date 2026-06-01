import datetime
from typing import List
from sqlalchemy import func
from sqlalchemy.orm import Session
from app.models import AnomalyLog, VisitorSession, ProcessedEvent
from app.schemas import AnomalyResponse, EventType
from app.metrics import calculate_store_metrics

def calculate_store_anomalies(db: Session, store_id: str) -> List[AnomalyResponse]:
    """
    Evaluates real-time business telemetry and flags anomalies.
    Saves newly detected anomalies to the DB and returns all active alerts.
    """
    active_alerts = []
    now = datetime.datetime.utcnow()
    
    # 0. Load current store metrics for evaluation
    metrics = calculate_store_metrics(db, store_id)

    # 1. QUEUE_SPIKE detection
    # Thresholds: active queue depth > 3 or average queue dwell time > 120 seconds
    avg_queue_dwell = metrics.avg_zone_dwell_times.get("billing-queue", 0.0)
    if metrics.billing_queue_depth > 3 or avg_queue_dwell > 120.0:
        desc = (
            f"Queue depth is high ({metrics.billing_queue_depth} active customers) "
            f"with an average checkout dwell of {avg_queue_dwell}s."
        )
        _log_anomaly_if_new(
            db, store_id,
            anomaly_type="QUEUE_SPIKE",
            severity="CRITICAL" if metrics.billing_queue_depth > 5 else "WARN",
            description=desc,
            suggested_action="Open an additional cash register counter to disperse billing queue."
        )

    # 2. CONVERSION_DROP detection
    # Threshold: Unique visitors >= 5 but conversion rate falls below 15%
    if metrics.unique_visitors >= 5 and metrics.conversion_rate < 15.0:
        desc = f"Conversion rate has dropped to {metrics.conversion_rate}% with {metrics.unique_visitors} unique visitors."
        _log_anomaly_if_new(
            db, store_id,
            anomaly_type="CONVERSION_DROP",
            severity="WARN",
            description=desc,
            suggested_action="Check for checkout system slowdowns or high billing queue abandonment."
        )

    # 3. DEAD_ZONE detection
    # Threshold: Visitor traffic exists in store, but a specific zone has 0 popularity
    if metrics.unique_visitors >= 3:
        for zone_id, count in metrics.zone_popularity.items():
            if count == 0:
                desc = f"No visitor traffic recorded in '{zone_id}' despite {metrics.unique_visitors} store visits."
                _log_anomaly_if_new(
                    db, store_id,
                    anomaly_type="DEAD_ZONE",
                    severity="INFO",
                    description=desc,
                    suggested_action=f"Inspect if visual obstruction exists or refresh merchandising display in '{zone_id}'."
                )

    # 4. STALE_CAMERA detection
    # Threshold: Camera has not emitted any events in the last 2 minutes
    last_event = db.query(ProcessedEvent.timestamp).filter(
        ProcessedEvent.store_id == store_id
    ).order_by(ProcessedEvent.timestamp.desc()).first()

    if last_event:
        time_since_last_event = (now - last_event[0]).total_seconds()
        if time_since_last_event > 120.0:  # 2 minutes
            desc = f"No telemetry events received from cameras for {int(time_since_last_event)} seconds."
            _log_anomaly_if_new(
                db, store_id,
                anomaly_type="STALE_CAMERA",
                severity="CRITICAL",
                description=desc,
                suggested_action="Verify CCTV video feed status and Redis Streams processing worker connectivity."
            )
    else:
        # No events at all yet - not stale, just empty store
        pass

    # 5. LOW_TRAFFIC detection
    # Threshold: Zero unique visitors entered in the last 5 minutes (excluding startup/empty store)
    # Check if we had visitors previously, but none recently.
    five_mins_ago = now - datetime.timedelta(minutes=5)
    recent_entries = db.query(VisitorSession).filter(
        VisitorSession.store_id == store_id,
        VisitorSession.first_seen >= five_mins_ago
    ).count()

    total_historical_visitors = db.query(VisitorSession).filter(
        VisitorSession.store_id == store_id
    ).count()

    if total_historical_visitors > 0 and recent_entries == 0:
        desc = "Footfall entry traffic has ceased completely over the last 5 minutes."
        _log_anomaly_if_new(
            db, store_id,
            anomaly_type="LOW_TRAFFIC",
            severity="INFO",
            description=desc,
            suggested_action="Verify if store is currently closed or check entrance camera field of view."
        )

    # 6. Fetch all active anomalies from DB to return
    db_anomalies = db.query(AnomalyLog).filter(
        AnomalyLog.store_id == store_id,
        AnomalyLog.is_active == True
    ).order_by(AnomalyLog.timestamp.desc()).all()

    return [
        AnomalyResponse(
            id=a.id,
            store_id=a.store_id,
            anomaly_type=a.anomaly_type,
            severity=a.severity,
            timestamp=a.timestamp,
            description=a.description,
            suggested_action=a.suggested_action
        ) for a in db_anomalies
    ]


def _log_anomaly_if_new(db: Session, store_id: str, anomaly_type: str, severity: str, 
                        description: str, suggested_action: str):
    """
    Helper to log a new anomaly.
    Prevents duplicates by checking if the same anomaly type was flagged as active
    within the last 1 minute.
    """
    one_min_ago = datetime.datetime.utcnow() - datetime.timedelta(minutes=1)
    
    exists = db.query(AnomalyLog).filter(
        AnomalyLog.store_id == store_id,
        AnomalyLog.anomaly_type == anomaly_type,
        AnomalyLog.is_active == True,
        AnomalyLog.timestamp >= one_min_ago
    ).first() is not None

    if not exists:
        anomaly = AnomalyLog(
            store_id=store_id,
            anomaly_type=anomaly_type,
            severity=severity,
            description=description,
            suggested_action=suggested_action,
            timestamp=datetime.datetime.utcnow(),
            is_active=True
        )
        db.add(anomaly)
        db.commit()
