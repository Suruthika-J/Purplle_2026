# Purplle Store Intelligence System (Tech Challenge 2026)

A production-grade Store Intelligence and Customer Behavioral Analytics system built from raw CCTV footage feeds. 

This project implements YOLOv8/ByteTrack video tracking simulation, event-driven streaming via Redis Streams, FastAPI REST APIs, SQLAlchemy/PostgreSQL storage, real-time store anomaly alert notifications, and a glassmorphic Streamlit live telemetry dashboard.

---

## 🚀 Quick Start (Docker Deployment)

Spin up the entire interconnected stack (PostgreSQL, Redis, API, Pipeline simulation, and Streamlit Dashboard) out of the box with a single command:

```bash
docker compose up --build
```

### 🌐 Port Mapping Details
Once the stack starts and health checks report green:
* **Live Telemetry Dashboard**: Open [http://localhost:8501](http://localhost:8501) in your browser.
* **FastAPI Backend Swagger Docs**: Open [http://localhost:8000/docs](http://localhost:8000/docs).
* **System Health Check (Diagnostics)**: Open [http://localhost:8000/health](http://localhost:8000/health).

---

## 🛠️ Local Development & Testing

### 1. Environment Setup
Install dependencies locally using python:
```bash
python -m pip install -r requirements.txt
```

### 2. Run the Unit Test Suite (Coverage >80%)
Verify code correctness, mock database connection states, and check test coverage:
```bash
python -m pytest --cov=app --cov=pipeline tests/
```

*The test suite contains **22 comprehensive tests** covering detector, tracker, ReID matching, event mapping, conversion funnels, anomalies calculation, and bulk API ingest endpoints, achieving **81% code coverage**.*

---

## 🏗️ Architecture Overview

The project is structured logically as follows:
* **`pipeline/`**: The Computer Vision event generator:
  * `detect.py`: Bounding boxes from YOLOv8 (with high-fidelity fallback store behavior simulator if GPU/weights are offline).
  * `tracker.py`: Bounding box association using ByteTrack (high/low confidence matching).
  * `reid.py`: Cross-camera tracking and return visitor identification using visual ReID.
  * `events.py`: Spatial mapping for store zones (`zone-1`, `zone-2`, and `billing-queue`) and event emission.
  * `stream.py`: Publishes events to Redis Streams.
* **`app/`**: Core API server and ingestion workers:
  * `main.py`: FastAPI route router, CORS settings, trace IDs, database auto-migration.
  * `ingestion.py`: Deduplicates events (idempotency key checks via Redis) and updates visitor sessions. Includes the Redis Stream consumer worker.
  * `metrics.py`, `funnel.py`, `heatmap.py`: SQLAlchemy queries compiling traffic analytics and conversions, excluding staff to prevent telemetry pollution.
  * `anomalies.py`: Real-time anomaly engine verifying queue lengths, conversion drops, dead zones, and camera failures.
* **`dashboard/`**: Streamlit dashboard with custom CSS glassmorphism, charts, funnel steps, and alerts.

---

## 📊 REST API Reference

### 1. Event Ingest
* **Route**: `POST /events/ingest`
* **Description**: Ingests single or bulk array of validated events. Integrates idempotency deduplication.
* **Payload Schema**:
  ```json
  {
    "event_id": "550e8400-e29b-41d4-a716-446655440000",
    "store_id": "store-101",
    "camera_id": "cam-entry-01",
    "visitor_id": "visitor-983",
    "event_type": "ENTRY",
    "timestamp": "2026-05-31T12:51:10Z",
    "zone_id": null,
    "dwell_ms": null,
    "is_staff": false,
    "confidence": 0.94,
    "metadata": {}
  }
  ```

### 2. Store Analytics & Funnels
* **`GET /stores/{id}/metrics`**: Compiles Unique Visitors, Conversion Rate, Dwell Times, and Queue Depths.
* **`GET /stores/{id}/funnel`**: Tracks counts, conversion %, and drop-offs (`ENTRY -> ZONE_VISIT -> BILLING_QUEUE -> PURCHASE`).
* **`GET /stores/{id}/heatmap`**: Returns zone-level popularity counts, dwell averages, and normalized activity intensities.

### 3. Active Operations Alerts
* **`GET /stores/{id}/anomalies`**: Fetches active operational alerts (e.g. `QUEUE_SPIKE`, `CONVERSION_DROP`, `DEAD_ZONE`) with severity flags and recommended actions.

### 4. Health & Diagnostics
* **`GET /health`**: Evaluates response latencies and connectivity pools for PostgreSQL and Redis.
