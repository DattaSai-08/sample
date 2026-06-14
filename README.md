# Algo Vid Infrastructure & Backend Environment

This repository contains the core infrastructure and containerized environment for the Algo Vid platform. It provides the deployment orchestration, dependency management, and reverse proxy configuration required to serve a high-concurrency, enterprise-grade video streaming API.

---

## 🏗️ Core Architecture & Infrastructure

1. **Multi-Container Orchestration:** A fully dockerized microservices architecture separating the WSGI application, relational database, in-memory cache/broker, object storage, and reverse proxy.
2. **API Gateway (Nginx):** Configured as a strict reverse proxy, handling request forwarding, IP resolution (`X-Forwarded-For`), scheme proxying, and WebSocket upgrades for seamless client communication.
3. **Database Persistence:** PostgreSQL 15 handles transactional data with MVCC enabled. Persistent Docker volumes (`postgres_data`) ensure data integrity and state preservation across container lifecycles.
4. **In-Memory Datastore:** Redis 8.0 operates as an ultra-fast caching layer for write-heavy operations (e.g., watch progress heartbeats, session locking) and serves as the primary message broker for asynchronous Celery queues.
5. **Local Object Storage:** MinIO provides an S3-compatible storage environment, allowing the API to handle multi-part video uploads and generate cryptographic pre-signed URLs without touching the local filesystem.
6. **Strict Boot Sequencing:** The `entrypoint.sh` script utilizes `netcat-openbsd` to enforce container readiness, ensuring PostgreSQL is fully initialized and migrations are applied before the Gunicorn WSGI server binds to port 8000.

---

## 🛠️ Technology Stack

* **Compute:** Python 3.13, Gunicorn 26.0
* **API Gateway / Proxy:** Nginx (Alpine)
* **Database:** PostgreSQL 15 (Alpine)
* **Cache & Message Broker:** Redis 8.0 (Alpine)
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
# Database Initialization
POSTGRES_DB=algo_university
POSTGRES_USER=algo_admin
POSTGRES_PASSWORD=algo_secret

# Internal Container Routing
DATABASE_URL=postgres://algo_admin:algo_secret@db:5432/algo_university
CELERY_BROKER_URL=redis://redis:6379/0

# MinIO / S3 Credentials
AWS_ACCESS_KEY_ID=your_access_key
AWS_SECRET_ACCESS_KEY=your_secret_key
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
├── docker-compose.yml     # Orchestrates the 5-container cluster architecture
├── entrypoint.sh          # Boot sequence, database audit, and WSGI initialization
├── requirements.txt       # Frozen Python application dependencies
└── .env                   # Local environment variable injection
```
