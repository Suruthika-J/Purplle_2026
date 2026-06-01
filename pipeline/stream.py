import json
import logging
import os
import time

# Try importing redis
REDIS_AVAILABLE = False
try:
    import redis
    REDIS_AVAILABLE = True
except ImportError:
    pass

logger = logging.getLogger("pipeline.stream")

class RedisStreamProducer:
    """
    Handles connection and event streaming to Redis Streams.
    Provides fallback to log/console output if Redis is unavailable.
    """
    def __init__(self, stream_name: str = "store_events", max_retries: int = 5):
        self.stream_name = stream_name
        self.redis_host = os.getenv("REDIS_HOST", "localhost")
        self.redis_port = int(os.getenv("REDIS_PORT", 6379))
        self.redis_client = None
        self.connected = False
        
        self.api_base_url = os.getenv("API_BASE_URL", "http://localhost:8000")
        
        if REDIS_AVAILABLE:
            for attempt in range(1, max_retries + 1):
                try:
                    logger.info(f"Connecting to Redis at {self.redis_host}:{self.redis_port} (Attempt {attempt}/{max_retries})...")
                    self.redis_client = redis.Redis(
                        host=self.redis_host,
                        port=self.redis_port,
                        socket_connect_timeout=2,
                        decode_responses=True
                    )
                    # Test ping
                    self.redis_client.ping()
                    self.connected = True
                    logger.info("Successfully connected to Redis Stream.")
                    break
                except Exception as e:
                    logger.warning(f"Redis connection attempt {attempt} failed: {e}")
                    if attempt < max_retries:
                        time.sleep(1)
        else:
            logger.warning("redis library not installed. Falling back to Mock Stream Writer.")

        if not self.connected:
            logger.error(f"Redis Stream Producer running in GRACEFUL DEGRADATION mode (Local HTTP Fallback to {self.api_base_url} and console log).")

    def publish_event(self, event: dict):
        """
        Publishes a structured event to the Redis Stream.
        If Redis is unavailable, tries to send directly to FastAPI via HTTP POST,
        falling back to local console logging if that fails.
        """
        event_json = json.dumps(event)
        
        if self.connected and self.redis_client is not None:
            try:
                # Add event payload to Redis Stream
                # Using '*' generates an ID automatically based on timestamp
                self.redis_client.xadd(self.stream_name, {"payload": event_json})
                logger.info(
                    "Published event to Redis Stream.",
                    extra={"event": "stream_publish", "event_id": event["event_id"], "event_type": event["event_type"]}
                )
                return True
            except Exception as e:
                logger.error(
                    f"Failed to publish event to Redis: {e}. Falling back to HTTP/console logging.",
                    extra={"event": "stream_publish_error", "event_id": event["event_id"]}
                )
                # Fall through to HTTP/console logging
        
        # Try HTTP POST directly to FastAPI as primary fallback
        try:
            import requests
            url = f"{self.api_base_url}/events/ingest"
            # Send the event payload as JSON
            response = requests.post(url, json=event, timeout=2.0)
            if response.status_code in (200, 201):
                logger.info(
                    "Published event directly to FastAPI via HTTP POST.",
                    extra={"event": "http_fallback_publish", "event_id": event["event_id"], "event_type": event["event_type"]}
                )
                return True
            else:
                logger.error(f"HTTP fallback ingestion failed (status {response.status_code}): {response.text}")
        except Exception as http_err:
            logger.warning(f"HTTP fallback ingestion failed: {http_err}. Falling back to console logging.")
        
        # Final fallback console logging
        print(f"[STREAM FALLBACK] {event_json}", flush=True)
        return False
