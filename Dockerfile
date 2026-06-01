# ==========================================
# STAGE 1: Builder (Dependency Installation)
# ==========================================
FROM python:3.12-slim AS builder

WORKDIR /build

# Install compilation tools and dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Copy and install python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir --user -r requirements.txt


# ==========================================
# STAGE 2: Runner (Production Environment)
# ==========================================
FROM python:3.12-slim AS runner

WORKDIR /app

# Install system dependencies for OpenCV and PostgreSQL client
RUN apt-get update && apt-get install -y --no-install-recommends \
    libgl1-mesa-glx \
    libglib2.0-0 \
    libpq5 \
    && rm -rf /var/lib/apt/lists/*

# Create a non-privileged system user for process execution
RUN groupadd -r appgroup && useradd -r -g appgroup -d /app appuser \
    && chown -R appuser:appgroup /app

# Copy python dependencies from builder
COPY --from=builder /root/.local /home/appuser/.local
ENV PATH=/home/appuser/.local/bin:$PATH
ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1

# Copy project source code
COPY --chown=appuser:appgroup . .

# Run as non-root user for container security hardening
USER appuser

# Document ports (8000 for FastAPI, 8501 for Streamlit)
EXPOSE 8000
EXPOSE 8501

# Command is overridden in docker-compose.yml for different services
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
