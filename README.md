# Algo Vid Infrastructure & Backend Environment

This repository contains the core infrastructure and containerized environment for the Algo Vid platform. It provides the deployment orchestration, dependency management, and reverse proxy configuration required to serve a high-concurrency, enterprise-grade video streaming API.

---

## 🏗️ Core Architecture & Infrastructure

1. **Multi-Container Orchestration:** A fully dockerized microservices architecture separating the WSGI application, Celery task workers, relational database, in-memory cache/broker, object storage, and reverse proxy (7-container cluster).
2. **API Gateway (Nginx):** Configured as a strict reverse proxy, handling request forwarding, IP resolution (`X-Forwarded-For`), dynamic DNS resolution, and WebSocket upgrades for seamless client communication.
3. **Database Persistence:** PostgreSQL 15 handles transactional data with MVCC enabled. Persistent Docker volumes (`postgres_data`) ensure data integrity and state preservation across container lifecycles.
4. **In-Memory Datastore:** Redis 7.0 operates as an ultra-fast caching layer for write-heavy operations (e.g., watch progress heartbeats, session locking) and serves as the primary message broker for asynchronous Celery queues.
5. **Local Object Storage:** MinIO provides an S3-compatible storage environment with 3 distinct buckets (`videos`, `ingest`, `origin`), allowing the API to handle multi-part video uploads and generate cryptographic pre-signed URLs without touching the local filesystem.
6. **Strict Boot Sequencing:** Docker Compose `healthcheck` dependencies ensure PostgreSQL, Redis, and MinIO are fully initialized before the Django API and Celery workers are permitted to start, eliminating race conditions.

---

## 🛠️ Technology Stack

* **Compute:** Python 3.13, Gunicorn 26.0
* **API Gateway / Proxy:** Nginx (Alpine)
* **Database:** PostgreSQL 15 (Alpine)
* **Cache & Message Broker:** Redis 7.0 (Alpine)
* **Object Storage:** MinIO
* **Orchestration:** Docker Compose

---

## 🚀 Deployment & Initialization

### 1. Environment Configuration
The infrastructure requires a `.env` file at the project root for secure credential injection.
```bash
cp .env.example .env
```
Ensure the following core variables are populated:
```env
# Database Configuration
DB_NAME=algo_university
DB_USER=algo_admin
DB_PASSWORD=algo_secret
DB_HOST=db
DB_PORT=5432

# Redis & Celery Configuration
REDIS_PASSWORD=redispassword
CELERY_BROKER_URL=redis://:redispassword@redis:6379/0

# MinIO / S3 Credentials & Buckets
AWS_ACCESS_KEY_ID=minioadmin
AWS_SECRET_ACCESS_KEY=minioadminpassword
AWS_STORAGE_BUCKET_NAME=algo-university-videos
AWS_INGEST_BUCKET=algo-university-ingest
AWS_ORIGIN_BUCKET=algo-university-origin
```

### 2. Infrastructure Spin-Up
Execute the following command to build the Python WSGI image and initialize the complete Docker Compose cluster:
```bash
docker compose up -d --build
```
This boots the following services in strict dependency order:
* `postgres_db` (Internal Port 5432)
* `redis_cache` (Internal Port 6379)
* `minio_storage` (Mapped Ports 9000, 9001)
* `celery_worker` (Background task executor)
* `celery_beat` (Periodic task scheduler)
* `django_api` (Internal Port 8000)
* `nginx_gateway` (Mapped Port 8080)

### 3. Infrastructure Teardown
To gracefully halt the infrastructure and stop all containers without data loss:
```bash
docker compose down
```
To permanently wipe the PostgreSQL and MinIO persistent volumes (destructive):
```bash
docker compose down -v
```

---

## 📁 Infrastructure Layout

```text
Algo_vid_backend/             
├── nginx/              
│   └── nginx.conf         # Core API Gateway & Reverse Proxy configuration
├── Dockerfile             # Defines the Python 3.13 WSGI execution environment
├── docker-compose.yml     # Orchestrates the 7-container cluster architecture
├── entrypoint.sh          # Boot sequence, database audit, and WSGI initialization
├── Pipfile                # Python deterministic dependency manifest (pipenv)
├── Pipfile.lock           # Locked dependency tree for perfect reproducibility
└── .env                   # Local environment variable injection
```
