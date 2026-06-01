import json
import logging
import os
import time
from datetime import datetime
from sqlalchemy.orm import Session
from app.models import VisitorSession, ProcessedEvent
from app.schemas import EventIngestSchema, EventType

logger = logging.getLogger("app.ingestion")

# Redis configuration for idempotency caching
REDIS_AVAILABLE = False
redis_client = None
try:
    import redis
    redis_client = redis.Redis(
        host=os.getenv("REDIS_HOST", "localhost"),
        port=int(os.getenv("REDIS_PORT", 6379)),
        socket_connect_timeout=2,
        decode_responses=True
    )
    redis_client.ping()
    REDIS_AVAILABLE = True
except Exception:
    logger.warning("Redis not available for ingestion cache. Falling back to DB-only deduplication.")

def is_event_duplicate(db: Session, event_id: str) -> bool:
    """
    Checks if an event has already been processed, using Redis cache (fast path)
    and falling back to database check (safe path).
    """
    if REDIS_AVAILABLE and redis_client is not None:
        try:
            # Set key with 24 hours expiry if not exists
            cache_key = f"processed_event:{event_id}"
            is_new = redis_client.set(cache_key, "1", ex=86400, nx=True)
            return not is_new
        except Exception as e:
            logger.error(f"Redis cache check failed: {e}")
            
    # Database fallback
    exists = db.query(ProcessedEvent.id).filter(ProcessedEvent.id == event_id).first() is not None
    return exists

def ingest_single_event(db: Session, event: EventIngestSchema) -> bool:
    """
    Ingests a single validated event into the database and updates visitor sessions.
    Handles event idempotency and updates business metrics state.
    """
    # 1. Check for duplicates (Idempotency)
    if is_event_duplicate(db, event.event_id):
        logger.warning(
            "Duplicate event ignored.",
            extra={"event": "ingest_duplicate", "event_id": event.event_id}
        )
        return True  # Return True to indicate it has already been processed successfully (idempotent)

    # 2. Retrieve or create Visitor Session
    visitor = db.query(VisitorSession).filter(VisitorSession.id == event.visitor_id).first()
    
    event_timestamp = event.timestamp
    # Convert timezone-aware datetime to naive UTC for SQLite/Postgres compatibility
    if event_timestamp.tzinfo is not None:
        event_timestamp = event_timestamp.replace(tzinfo=None)

    if not visitor:
        visitor = VisitorSession(
            id=event.visitor_id,
            store_id=event.store_id,
            is_staff=event.is_staff,
            first_seen=event_timestamp,
            last_seen=event_timestamp,
            reentry_count=0,
            funnel_state="ENTRY",
            purchased=False
        )
        db.add(visitor)
        db.flush()  # Populate fields and check constraints
    else:
        # Update last seen timestamp
        if event_timestamp > visitor.last_seen:
            visitor.last_seen = event_timestamp
            
        # Ensure staff flag propagates
        if event.is_staff:
            visitor.is_staff = True

    # 3. Update funnel state and business rules based on Event Type
    if event.event_type == EventType.ENTRY:
        # If visitor returns after a long time or we re-detect entry, reset/verify
        pass
        
    elif event.event_type == EventType.REENTRY:
        visitor.reentry_count += 1
        logger.info(
            f"Visitor {visitor.id} re-entered the store. Total re-entries: {visitor.reentry_count}",
            extra={"event": "reentry_recorded", "visitor_id": visitor.id}
        )
        
    elif event.event_type in (EventType.ZONE_ENTER, EventType.ZONE_EXIT, EventType.ZONE_DWELL):
        # Progress funnel to ZONE_VISIT
        if visitor.funnel_state == "ENTRY":
            visitor.funnel_state = "ZONE_VISIT"
            
    elif event.event_type == EventType.BILLING_QUEUE_JOIN:
        # Progress funnel to BILLING_QUEUE
        if visitor.funnel_state in ("ENTRY", "ZONE_VISIT"):
            visitor.funnel_state = "BILLING_QUEUE"
            
    elif event.event_type == EventType.BILLING_QUEUE_ABANDON:
        # Revert/maintain queue state or record in metadata
        if not visitor.session_metadata:
            visitor.session_metadata = {}
        meta = dict(visitor.session_metadata)
        meta["abandoned_queue"] = True
        visitor.session_metadata = meta
        
    elif event.event_type == EventType.EXIT:
        # Check metadata for purchase conversion
        has_purchased = event.metadata.get("purchased", False)
        if has_purchased:
            visitor.purchased = True
            visitor.funnel_state = "PURCHASE"

    # 4. Record the processed event
    processed_event = ProcessedEvent(
        id=event.event_id,
        store_id=event.store_id,
        camera_id=event.camera_id,
        visitor_id=event.visitor_id,
        event_type=event.event_type.value,
        timestamp=event_timestamp,
        zone_id=event.zone_id,
        dwell_ms=event.dwell_ms,
        is_staff=event.is_staff,
        confidence=event.confidence,
        event_metadata=event.metadata
    )
    db.add(processed_event)
    db.commit()
    
    logger.info(
        "Event ingested successfully.",
        extra={"event": "event_ingested", "event_id": event.event_id, "event_type": event.event_type}
    )
    return True


def consume_redis_stream_worker():
    """
    Background worker loop that consumes events from Redis Streams
    and ingests them into the primary database.
    """
    if not REDIS_AVAILABLE or redis_client is None:
        logger.error("Redis is not available. Stream consumer worker exiting.")
        return

    from app.database import SessionLocal, wait_for_db
    
    # Wait for database to be fully up and ready before listening
    wait_for_db()
    
    stream_key = "store_events"
    group_name = "db_ingestion_group"
    consumer_name = "db_consumer_1"
    
    # Create consumer group if it doesn't exist
    try:
        redis_client.xgroup_create(stream_key, group_name, id="0", mkstream=True)
        logger.info(f"Created Redis Stream consumer group '{group_name}'")
    except Exception as e:
        if "BUSYGROUP" in str(e):
            # Group already exists, which is fine
            pass
        else:
            logger.error(f"Error creating consumer group: {e}")
            return

    logger.info("Redis Stream Consumer worker started. Listening for events...")
    
    db = SessionLocal()
    try:
        while True:
            try:
                # Read new messages from group
                # '>' means read messages that have never been delivered to other consumers
                streams = redis_client.xreadgroup(group_name, consumer_name, {stream_key: ">"}, count=10, block=2000)
                
                if not streams:
                    continue

                for stream, messages in streams:
                    for message_id, message_data in messages:
                        payload_str = message_data.get("payload")
                        if not payload_str:
                            # Acknowledge malformed message to remove from queue
                            redis_client.xack(stream_key, group_name, message_id)
                            continue
                        
                        try:
                            event_data = json.loads(payload_str)
                            # Validate event data via Pydantic schema
                            validated_event = EventIngestSchema(**event_data)
                            
                            # Ingest event
                            success = ingest_single_event(db, validated_event)
                            if success:
                                # Acknowledge successful processing
                                redis_client.xack(stream_key, group_name, message_id)
                                
                        except Exception as val_err:
                            logger.error(f"Failed to parse/ingest streamed event {message_id}: {val_err}")
                            # Acknowledge to avoid blocking the stream
                            redis_client.xack(stream_key, group_name, message_id)
                            
            except Exception as e:
                logger.error(f"Error in consumer loop: {e}")
                time.sleep(2)  # Avoid fast-spinning error loop
                # Re-establish session if broken
                db.close()
                db = SessionLocal()
    finally:
        db.close()
        logger.info("Redis Stream Consumer worker shut down.")


def correlate_pos_transactions(db: Session, store_id: str):
    """
    Reads the POS transactions CSV file, correlates them with visitor billing queue sessions,
    and updates the database `purchased` state for matching sessions.
    A visitor who was in the billing zone in the 5-minute window before a transaction timestamp
    is considered converted.
    """
    import csv
    from datetime import timedelta
    
    csv_path = os.path.join("dataset", "pos_transactions.csv")
    if not os.path.exists(csv_path):
        # Fallback to absolute path or ignore if file doesn't exist yet
        csv_path = "d:/Purplle/dataset/pos_transactions.csv"
        if not os.path.exists(csv_path):
            return
            
    # Load transactions for the store
    transactions = []
    try:
        with open(csv_path, mode="r", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            for row in reader:
                # Handle store_id check. We can map ST1008 or any other ID.
                # In the CSV, the store ID is ST1008. If the API is queried with store-101 or ST1008, 
                # we match ST1008.
                row_store_id = row.get("store_id")
                # Map both store-101 (from dashboard mock) and ST1008 to match the local files
                if row_store_id == store_id or (store_id == "store-101" and row_store_id == "ST1008") or (store_id == "ST1008" and row_store_id == "store-101"):
                    date_str = row.get("order_date") # e.g. "10-04-2026"
                    time_str = row.get("order_time") # e.g. "20:25:04"
                    if date_str and time_str:
                        try:
                            # Convert date and time to naive datetime
                            dt = datetime.strptime(f"{date_str} {time_str}", "%d-%m-%Y %H:%M:%S")
                            transactions.append(dt)
                        except Exception:
                            pass
    except Exception as e:
        logger.error(f"Failed to read POS transactions: {e}")
        return

    if not transactions:
        return

    # Find all BILLING_QUEUE_JOIN events in this store
    # Store ID mapping support: we query events for both store_id and its mapped name
    store_ids_to_query = [store_id]
    if store_id == "store-101":
        store_ids_to_query.append("ST1008")
    elif store_id == "ST1008":
        store_ids_to_query.append("store-101")

    queue_events = db.query(ProcessedEvent).filter(
        ProcessedEvent.store_id.in_(store_ids_to_query),
        ProcessedEvent.event_type == "BILLING_QUEUE_JOIN",
        ProcessedEvent.is_staff == False
    ).all()

    updated = False
    for event in queue_events:
        event_time = event.timestamp
        # Check if there is any transaction T such that event_time <= T <= event_time + 5 minutes
        for txn_time in transactions:
            # 5-minute window: txn_time - 5 mins <= event_time <= txn_time
            if txn_time - timedelta(minutes=5) <= event_time <= txn_time:
                visitor = db.query(VisitorSession).filter(VisitorSession.id == event.visitor_id).first()
                if visitor and not visitor.purchased:
                    visitor.purchased = True
                    visitor.funnel_state = "PURCHASE"
                    db.add(visitor)
                    logger.info(f"POS Correlation: Visitor {event.visitor_id} matched transaction at {txn_time}. Session marked as purchased.")
                    updated = True
                    break

    if updated:
        db.commit()
