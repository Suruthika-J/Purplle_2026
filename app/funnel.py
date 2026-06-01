from typing import List
from sqlalchemy.orm import Session
from app.models import VisitorSession
from app.schemas import StoreFunnelResponse, FunnelStep
from app.ingestion import correlate_pos_transactions

def calculate_store_funnel(db: Session, store_id: str) -> StoreFunnelResponse:
    """
    Computes conversion funnel counts and drop-off percentages:
    ENTRY -> ZONE_VISIT -> BILLING_QUEUE -> PURCHASE.
    Excludes staff members and handles session-based deduplication.
    """
    # Trigger POS transactions correlation to ensure DB is up to date
    correlate_pos_transactions(db, store_id)
    
    # 1. Counts for each state
    # ENTRY is the base (all visitors start here)
    total_entry = db.query(VisitorSession).filter(
        VisitorSession.store_id == store_id,
        VisitorSession.is_staff == False
    ).count()

    # ZONE_VISIT represents visitors who browsed a zone, joined a queue, or purchased
    total_zone = db.query(VisitorSession).filter(
        VisitorSession.store_id == store_id,
        VisitorSession.is_staff == False,
        VisitorSession.funnel_state.in_(["ZONE_VISIT", "BILLING_QUEUE", "PURCHASE"])
    ).count()

    # BILLING_QUEUE represents visitors who reached queue or purchased
    total_queue = db.query(VisitorSession).filter(
        VisitorSession.store_id == store_id,
        VisitorSession.is_staff == False,
        VisitorSession.funnel_state.in_(["BILLING_QUEUE", "PURCHASE"])
    ).count()

    # PURCHASE represents visitors who successfully checked out
    total_purchase = db.query(VisitorSession).filter(
        VisitorSession.store_id == store_id,
        VisitorSession.is_staff == False,
        VisitorSession.purchased == True
    ).count()

    # 2. Build Funnel Steps with conversion & dropoff percentages
    steps = []
    
    # Step 1: ENTRY
    steps.append(FunnelStep(
        step_name="ENTRY",
        count=total_entry,
        conversion_percent=100.0 if total_entry > 0 else 0.0,
        dropoff_percent=0.0
    ))

    # Step 2: ZONE_VISIT
    conv_zone = round((total_zone / total_entry * 100), 2) if total_entry > 0 else 0.0
    drop_zone = round(((total_entry - total_zone) / total_entry * 100), 2) if total_entry > 0 else 0.0
    steps.append(FunnelStep(
        step_name="ZONE_VISIT",
        count=total_zone,
        conversion_percent=conv_zone,
        dropoff_percent=drop_zone
    ))

    # Step 3: BILLING_QUEUE
    conv_queue = round((total_queue / total_entry * 100), 2) if total_entry > 0 else 0.0
    drop_queue = round(((total_zone - total_queue) / total_zone * 100), 2) if total_zone > 0 else 0.0
    steps.append(FunnelStep(
        step_name="BILLING_QUEUE",
        count=total_queue,
        conversion_percent=conv_queue,
        dropoff_percent=drop_queue
    ))

    # Step 4: PURCHASE
    conv_purch = round((total_purchase / total_entry * 100), 2) if total_entry > 0 else 0.0
    drop_purch = round(((total_queue - total_purchase) / total_queue * 100), 2) if total_queue > 0 else 0.0
    steps.append(FunnelStep(
        step_name="PURCHASE",
        count=total_purchase,
        conversion_percent=conv_purch,
        dropoff_percent=drop_purch
    ))

    return StoreFunnelResponse(
        store_id=store_id,
        funnel=steps
    )
