# DESIGN.md - Store Intelligence System Architecture

This document details the system design, components, and data flow of the Purplle Store Intelligence System.

---

## 1. System Architecture

The system uses a decoupled, event-driven architecture optimized for real-time computer vision processing, event streaming, and analytics.

```mermaid
flowchart TD
    subgraph CV Pipeline [CCTV Processing Pipeline]
        CCTV[CCTV Video Stream] --> Detector[Person Detector: YOLOv8]
        Detector --> Tracker[Object Tracker: ByteTrack]
        Tracker --> ReID[ReID Engine: Color Histogram]
        ReID --> EventGen[Event Generator]
        EventGen --> RedisProducer[Redis Stream Producer]
    end

    subgraph Broker [Event Streaming Broker]
        RedisProducer -->|XADD store_events| RedisStream[(Redis Streams)]
    end

    subgraph Backend [FastAPI Application]
        RedisStream -->|Consumer Group| IngestWorker[Ingestion Worker Thread]
        IngestWorker -->|SQLAlchemy| DB[(PostgreSQL Database)]
        
        API[FastAPI Server] -->|Query| DB
        
        Heatmap[Heatmap Engine] <--> DB
        Metrics[Metrics Engine] <--> DB
        Funnel[Funnel Engine] <--> DB
        Anomalies[Anomaly Engine] <--> DB
    end

    subgraph Client [Visualization Layer]
        Dashboard[Streamlit Dashboard] -->|HTTP GET/POST| API
    end
```

---

## 2. Component Design

### 2.1 Computer Vision Pipeline
* **Detector (`pipeline/detect.py`)**: Uses a lightweight YOLOv8-slim model for person detection. In CPU or resource-constrained environments (like testing/standard Docker), it dynamically triggers a simulation engine that generates realistic customer paths (browsing, staff patrolling, queueing).
* **Tracker (`pipeline/tracker.py`)**: Implements ByteTrack heuristics. It matches high-confidence and low-confidence detections to handle brief occlusions or blur.
* **Re-ID (`pipeline/reid.py`)**: Matches visual similarity of visitors across time and cameras (using color histograms of cropped detections) to detect returning visitors (`REENTRY`) and deduplicate overlaps.
* **Event Generator (`pipeline/events.py`)**: Defines physical bounding boxes for store sections (`zone-1` cosmetics, `zone-2` skincare, and `billing-queue`). Computes entry/exits and queue abandonment (leaving the queue without checking out).

### 2.2 Event Streaming & Ingestion
* **Redis Stream Producer (`pipeline/stream.py`)**: Streams events into Redis Streams under the key `store_events`. Includes a local print fallback if Redis is down.
* **Ingestion Logic (`app/ingestion.py`)**:
  * **Idempotency**: Before ingesting, checks `event_id` in Redis using `SET event_id 1 EX 86400 NX` (expires in 24 hours) to filter duplicate uploads.
  * **Visitor Lifecycle**: Tracks visitor funnel state: `ENTRY -> ZONE_VISIT -> BILLING_QUEUE -> PURCHASE`. If a return visitor matches an existing signature, logs a `REENTRY` event and increments their session reentry counter.

### 2.3 Analytics & Anomalies Engine
* **Metrics (`app/metrics.py`)**: Computes conversions, zone popularities, average dwell times, and queue depth. Automatically excludes staff sessions from visitor metrics to prevent data skew.
* **Funnel (`app/funnel.py`)**: Computes visitor counts, conversion percentages, and drop-off levels at each step of the retail lifecycle.
* **Anomaly Engine (`app/anomalies.py`)**: Periodically monitors metrics and records alerts:
  * `QUEUE_SPIKE`: Queue depth > 3 or wait time > 2 mins. (CRITICAL / WARN).
  * `CONVERSION_DROP`: Footfall > 5 but checkout conversion < 15%. (WARN).
  * `DEAD_ZONE`: Active store traffic but zero entries in a specific zone. (INFO).
  * `STALE_CAMERA`: No telemetry events received for over 2 minutes. (CRITICAL).
  * `LOW_TRAFFIC`: Footfall entries drop to zero for 5 minutes. (INFO).

---

## 3. Data Flow

```
[Raw CCTV Frames]
       │
       ▼
[Detections & Tracks] (Centroid / IoU Match)
       │
       ▼
[Re-ID Signature Matching] (Resolves visitor_id)
       │
       ▼
[Event Evaluation] (ENTRY, EXIT, ZONE_ENTER/EXIT, ZONE_DWELL, QUEUE_JOIN/ABANDON, REENTRY)
       │
       ▼
[Redis Stream Broker] (XADD store_events)
       │
       ▼
[Ingestion Worker] (Checks duplicates via Redis, writes ProcessedEvent & updates VisitorSession)
       │
       ▼
[Relational Database] (Stores structured VisitorSession, ProcessedEvent, and AnomalyLog)
       │
       ▼
[REST APIs / Live Dashboard] (Computes heatmaps, funnels, metrics, and active alerts)
```

---

## 4. Scaling & Production Strategy

1. **Redis Streams partitioning**: As camera counts grow, stream logs can be split by `store_id` or `camera_id` (e.g. `store_events:{store_id}`) and processed by multiple consumer groups.
2. **Database Sharding/Partitioning**: Partition the `processed_events` table by `timestamp` (daily or monthly) to maintain high-performance queries as event volumes grow.
3. **Model Edge Processing**: Run YOLOv8 and tracking on edge servers (in-store NVRs) and stream only the lightweight JSON event metadata over WAN to the cloud FastAPI endpoints, saving massive bandwidth.
