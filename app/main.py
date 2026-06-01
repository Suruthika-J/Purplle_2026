import logging
import os
import sys
import uuid
from typing import List, Union
from fastapi import FastAPI, Depends, HTTPException, Header, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

# Add project root to path
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.database import Base, engine, get_db, wait_for_db
from app.schemas import (
    EventIngestSchema, IngestResponse, StoreMetricsResponse, 
    StoreFunnelResponse, StoreHeatmapResponse, HealthResponse
)
from app.ingestion import ingest_single_event, redis_client
from app.metrics import calculate_store_metrics
from app.funnel import calculate_store_funnel
from app.heatmap import calculate_store_heatmap
from app.health import check_system_health

# Initialize structured logging
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] [TraceID: %(trace_id)s] %(name)s: %(message)s',
    handlers=[logging.StreamHandler(sys.stdout)]
)

# Custom log filter to inject Trace/Correlation IDs into standard logging
class TraceIdFilter(logging.Filter):
    def __init__(self):
        super().__init__()
        self.trace_id = "SYS-STARTUP"

    def filter(self, record):
        record.trace_id = getattr(record, "trace_id", self.trace_id)
        return True

trace_filter = TraceIdFilter()
logging.getLogger().handlers[0].addFilter(trace_filter)
logger = logging.getLogger("app.main")

app = FastAPI(
    title="Purplle Store Intelligence API",
    description="Production-grade API for processing CCTV events, computing store funnels, heatmaps, and anomalies.",
    version="1.0.0"
)

# Add CORS Middleware to enable connections from the Streamlit dashboard
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.middleware("http")
async def add_trace_id_middleware(request, call_next):
    """
    Middleware that extracts or generates a Trace/Correlation ID for request tracing.
    """
    trace_id = request.headers.get("X-Correlation-ID", str(uuid.uuid4()))
    trace_filter.trace_id = trace_id
    
    # Process request
    response = await call_next(request)
    
    # Attach to response headers
    response.headers["X-Correlation-ID"] = trace_id
    return response


@app.on_event("startup")
def startup_event():
    """
    Blocks until DB is up and then creates schemas.
    Starts background Redis Consumer thread if configured.
    """
    logger.info("Starting up Purplle Store Intelligence Backend...")
    wait_for_db()
    
    logger.info("Initializing database schemas...")
    Base.metadata.create_all(bind=engine)
    logger.info("Database schemas initialized.")
    
    # Start consumer thread if requested in single-container mode
    if os.getenv("START_CONSUMER_THREAD", "false").lower() == "true":
        import threading
        from app.ingestion import consume_redis_stream_worker
        logger.info("Starting background Redis Stream consumer thread...")
        t = threading.Thread(target=consume_redis_stream_worker, daemon=True)
        t.start()


@app.post("/events/ingest", response_model=IngestResponse, status_code=status.HTTP_201_CREATED)
def ingest_events(
    payload: Union[EventIngestSchema, List[EventIngestSchema]], 
    db: Session = Depends(get_db)
):
    """
    Ingests raw events, checks for duplicate event IDs (idempotency), 
    and updates visitor behavioral funnel states.
    Supports single event object or bulk event array.
    """
    events = payload if isinstance(payload, list) else [payload]
    processed_count = 0
    errors = []

    for event in events:
        try:
            success = ingest_single_event(db, event)
            if success:
                processed_count += 1
        except Exception as e:
            logger.error(f"Failed to ingest event {event.event_id}: {e}")
            errors.append({"event_id": event.event_id, "error": str(e)})

    failed_count = len(events) - processed_count
    status_msg = "success"
    if failed_count > 0:
        status_msg = "partial_success" if processed_count > 0 else "failed"

    return IngestResponse(
        status=status_msg,
        processed_count=processed_count,
        failed_count=failed_count,
        errors=errors if errors else None
    )


@app.get("/stores/{id}/metrics", response_model=StoreMetricsResponse)
def get_store_metrics(id: str, db: Session = Depends(get_db)):
    """
    Returns store footfall counts, conversion rate, billing queue depth, 
    average zone dwell times, and other key business performance metrics.
    """
    try:
        return calculate_store_metrics(db, id)
    except Exception as e:
        logger.error(f"Error calculating metrics for store {id}: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error calculating store metrics: {str(e)}"
        )


@app.get("/stores/{id}/funnel", response_model=StoreFunnelResponse)
def get_store_funnel(id: str, db: Session = Depends(get_db)):
    """
    Returns step-by-step visitor conversion pipeline metrics (ENTRY -> ZONE_VISIT -> QUEUE -> PURCHASE).
    Includes drop-off and conversion rates.
    """
    try:
        return calculate_store_funnel(db, id)
    except Exception as e:
        logger.error(f"Error calculating funnel for store {id}: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error generating conversion funnel: {str(e)}"
        )


@app.get("/stores/{id}/heatmap", response_model=StoreHeatmapResponse)
def get_store_heatmap(id: str, db: Session = Depends(get_db)):
    """
    Returns zone traffic details, footfall counts, average dwell times, 
    and normalized spatial intensity scores.
    """
    try:
        return calculate_store_heatmap(db, id)
    except Exception as e:
        logger.error(f"Error calculating heatmap for store {id}: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error generating zone heatmap: {str(e)}"
        )


@app.get("/stores/{id}/anomalies")
def get_store_anomalies(id: str, db: Session = Depends(get_db)):
    """
    Returns active alerts generated by the Anomaly Detection engine.
    (Anomaly logic details are implemented in Phase 6).
    """
    try:
        from app.anomalies import calculate_store_anomalies
        return calculate_store_anomalies(db, id)
    except ImportError:
        # Fallback before phase 6 implementation
        return []
    except Exception as e:
        logger.error(f"Error calculating anomalies for store {id}: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Error checking store anomalies: {str(e)}"
        )


@app.get("/health", response_model=HealthResponse)
def get_health(db: Session = Depends(get_db)):
    """
    Checks connection pools and response latencies for PostgreSQL database 
    and Redis components.
    """
    health_report, is_healthy = check_system_health(db, redis_client)
    if not is_healthy:
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content=health_report.dict()
        )
    return health_report
