import time
import logging
from sqlalchemy.orm import Session
from app.schemas import HealthResponse, ServiceStatus

logger = logging.getLogger("app.health")

def check_system_health(db: Session, redis_client) -> tuple[HealthResponse, bool]:
    """
    Diagnoses PostgreSQL and Redis connectivity, measuring response latencies.
    Returns:
        (HealthResponse, is_healthy)
    """
    is_healthy = True
    
    # 1. Check PostgreSQL Database Connectivity
    db_start = time.time()
    db_status = "ok"
    db_error = None
    from sqlalchemy import text
    try:
        db.execute(text("SELECT 1"))
    except Exception as e:
        db_status = "unhealthy"
        db_error = str(e)
        is_healthy = False
        logger.error(f"Health Check: Database connection failed: {e}")
    db_latency = round((time.time() - db_start) * 1000, 2)

    # 2. Check Redis Connectivity
    redis_start = time.time()
    redis_status = "ok"
    redis_error = None
    if redis_client is not None:
        try:
            redis_client.ping()
        except Exception as e:
            redis_status = "unhealthy"
            redis_error = str(e)
            is_healthy = False
            logger.error(f"Health Check: Redis connection failed: {e}")
    else:
        redis_status = "unconfigured"
        redis_error = "Redis client is None"
        is_healthy = False
    redis_latency = round((time.time() - redis_start) * 1000, 2)

    # 3. Overall status resolution
    overall_status = "healthy" if is_healthy else "unhealthy"

    response = HealthResponse(
        status=overall_status,
        database=ServiceStatus(
            status=db_status,
            latency_ms=db_latency,
            details=db_error
        ),
        redis=ServiceStatus(
            status=redis_status,
            latency_ms=redis_latency,
            details=redis_error
        )
    )

    return response, is_healthy
