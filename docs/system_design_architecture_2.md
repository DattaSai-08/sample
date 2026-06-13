# System Design & Architecture: Database & Core APIs

This document serves as the formal system design and architectural blueprint for the backend infrastructure built so far. It specifically covers the **Database and Core APIs** role for the Video Streaming Platform.

---

## 1. High-Level Architecture Diagram

The system operates across a decoupled microservices architecture designed for high availability and horizontal scalability.

```mermaid
graph TD
    Client[Client Application / Player]
    Worker[FFmpeg Background Worker]
    
    subgraph Compute_Layer [Compute Layer]
        Django[Django REST API Core]
    end
    
    subgraph Storage_Layer [Data & Storage Layer]
        Postgres[(PostgreSQL 18 \n Relational Database)]
        Redis[(Redis \n Session Cache)]
        MinIO[(S3 Object Storage)]
    end
    
    %% Client Connections
    Client -- 1. Authenticate (JWT) --> Django
    Client -- 2. Upload Chunks (Multipart Presigned URLs) --> MinIO
    Client -- 3. Upload Complete & Enqueue --> Django
    Client -- 4. Request Video Stream & AES Key --> Django
    
    %% Worker Connections
    Worker -- Pull Raw MP4 --> MinIO
    Worker -- Push Encrypted HLS --> MinIO
    Worker -- 4. Webhook Notification (API Key) --> Django
    
    %% Django Internal Connections
    Django -- "Route Transcoding Job (fast/heavy)" --> Redis
    Django -- "Session Validation (ZSETs)" --> Redis
    Django -- "Read/Write App State (MVCC)" --> Postgres
    Django -- "Generate Signed URLs / S3 Metadata Paginator" --> MinIO
```

---

## 2. Database Schema (Entity-Relationship)

```mermaid
erDiagram
    USER {
        int id PK
        string username
        string email
        string password
        boolean is_active
        boolean is_staff
    }
    COURSE {
        int id PK
        string title
        text description
        int instructor_id FK
    }
    VIDEO {
        uuid id PK
        string title
        text description
        string status "pending, queued, processing, ready, failed"
        string visibility "public, private, unlisted"
        string s3_key "Raw upload path"
        string m3u8_path "Manifest path"
        string aes_key_hex "Encryption key"
        float duration "Video duration in seconds"
        int width "Video width"
        int height "Video height"
        string auto_thumbnail_key "FFmpeg extracted thumbnail"
        string custom_thumbnail_key "Instructor custom thumbnail"
        int presigned_urls_issued "Quota tracker"
        datetime created_at
        int course_id FK
    }
    USER_PROGRESS {
        int id PK
        float timestamp "Seconds watched"
        datetime updated_at
        int user_id FK
        uuid video_id FK
    }
    ENROLLMENT {
        int id PK
        int user_id FK
        int course_id FK
        datetime created_at
    }

    USER ||--o{ COURSE : "instructs"
    COURSE ||--o{ VIDEO : "contains"
    USER ||--o{ USER_PROGRESS : "tracks"
    VIDEO ||--o{ USER_PROGRESS : "tracked_for"
    USER ||--o{ ENROLLMENT : "enrolled_in"
    COURSE ||--o{ ENROLLMENT : "has_enrolled"
```

---

## 3. Infrastructure Components

### A. Compute Layer (Django + Python 3.14.4)
- **Framework:** Django 5.x with Django REST Framework (DRF).
- **Role:** Handles business logic, authentication, video state management, and acts as the gatekeeper for all media access.
- **Stateless Design:** The API layer is completely stateless (using JWTs for humans, API Keys for machines).

### B. Persistent Storage Layer (PostgreSQL)
- **Role:** The source of truth for Users, Courses, Video Metadata, and Watch Progress.
- **Scalability:** The database runs on dedicated high-IOPS hardware, separated from the stateless compute nodes.
- **Concurrency Control:** Relies on PostgreSQL's **MVCC (Multi-Version Concurrency Control)** and row-level locking to prevent dirty reads when updating high-frequency data like `UserProgress`.

### C. Fast Caching Layer (Redis)
- **Role:** High-speed, in-memory data store for ephemeral state and task queues.
- **Primary Use Case 1 (Celery Broker):** Serves as the message broker queue for transcoding jobs.
- **Primary Use Case 2 (Session Limits):** Tracks active streams using **Sorted Sets (ZSET)**. It culls expired heartbeats in `O(log(N))` time to accurately enforce anti-piracy limits without `SCAN` bottlenecks.

### D. Object Storage Layer (S3 / MinIO)
- **Role:** S3-compatible blob storage. Stores massive raw video uploads (`.mp4`) and processed HLS segments (`.m3u8` / `.ts`).
- **Protocol:** S3-compatible API. Ensures that the storage layer can scale infinitely and operate via standard AWS SDKs (`boto3`).

---

## 4. Core API Workflows & Security Design

### Workflow 1: 10GB S3 Multipart Uploads & Orchestration
**The Problem:** Uploading a 10GB video file through Django would consume massive RAM, block worker threads, and fail on slow networks. Furthermore, malicious actors could try to push a 500TB file and bankrupt the AWS account.
**The Architecture Solution:**

```mermaid
sequenceDiagram
    participant C as Client
    participant A as API (Django)
    participant S as Object Storage (S3)
    participant Q as Celery/Redis Queue
    
    C->>A: 1. POST /multipart/initiate/
    A->>A: 2. Create Video (Pending)
    A->>S: 3. CreateMultipartUpload
    A-->>C: 4. Return UploadId & VideoId
    
    loop Every Chunk (Parallel)
        C->>A: 5. POST /multipart/presign/
        A->>A: 6. Enforce Quota (max 1,000 URLs) via row-lock
        A->>S: 7. Generate Signed URL (PUT)
        A-->>C: 8. Return Presigned URL
        C->>S: 9. PUT chunk directly to S3
        S-->>C: 10. Return ETag
    end
    
    C->>A: 11. POST /multipart/complete/
    A->>S: 12. Pre-Assembly Audit: list_parts & sum size
    A->>A: 13. Verify size < 10GB (Abort if exceeded)
    A->>S: 14. Stitch chunks (complete_multipart_upload)
    A->>A: 15. Status: Queued
    A->>Q: 16. Enqueue Transcoding Job (fast or heavy queue)
```

1. **Initiate:** The client asks `MultipartInitiateAPIView` for permission. Django verifies the user and requests an `UploadId` from AWS.
2. **Presign Quota:** For each chunk, the frontend requests a presigned PUT URL. Django strictly tracks issued URLs (`presigned_urls_issued`) via atomic database row-locks. If it exceeds 1,000 URLs, Django returns a `429 Too Many Requests`. This is **Pillar 1** of the Denial of Wallet defense.
3. **Chunk Upload:** The client uploads 50MB chunks in parallel directly to S3, totally bypassing Django's memory.
4. **Pre-Assembly Audit:** Upon completion, `MultipartCompleteAPIView` fetches the chunk metadata from AWS using the `list_parts` paginator. If the sum exceeds 10GB, it instantly aborts the upload, destroying the S3 objects to avoid the massive stitching billing trap (**Pillar 2**).
5. **Smart Routing:** If the size is valid, it stitches the file and dispatches a Celery task. If size > 1GB, it goes to the `heavy_transcode` queue, else the `fast_transcode` queue.

### Workflow 2: Internal Webhook (Machine-to-Machine Sync)
**The Problem:** The background FFmpeg worker processes videos asynchronously. How does Django know when a video is ready to stream?
**The Architecture Solution:**

```mermaid
sequenceDiagram
    participant Worker as FFmpeg Worker
    participant MinIO as S3 Storage
    participant Django as Django API
    
    Worker->>MinIO: 1. Downloads Raw MP4
    Note over Worker: Encrypts & Fragments Video
    Worker->>MinIO: 2. Uploads M3U8 & TS Segments
    Worker->>Django: 3. POST /api/videos/{id}/webhook/processed/
    Note right of Worker: Auth: X-Webhook-Secret & X-Timestamp
    Django->>Django: 4. Validates API Key & Timestamp Replay
    Django->>Django: 5. Encrypts AES Key via Fernet & Commits
    Django-->>Worker: 200 OK (Idempotent)
```

*Why an API Key and not JWT?* JWTs are for humans. A static, high-entropy shared secret header (`X-Webhook-Secret`) coupled with Replay Protection (`X-Timestamp`) and Database Encryption at Rest guarantees completely decoupled, airtight machine-to-machine sync.

### Workflow 3: Encrypted HLS Streaming (AES-128)
**The Problem:** Standard MP4 files can be easily downloaded using browser extensions, and unauthorized users could steal links.
**The Architecture Solution:**
1. Videos are split into chunks and encrypted using AES-128.
2. When a user requests playback (`VideoStreamAPIView`), Django verifies they hold an active `Enrollment` record for the course.
3. If authorized, Django returns the manifest file along with the user's `resume_timestamp` (fetched dynamically from Redis/Postgres).
4. The player reads the manifest and hits `VideoKeyAPIView`.
5. Django validates the enrollment again and delivers the raw AES key bytes dynamically.

### Workflow 4: Session Limiting & Moving Watermarks
**The Architecture Solution:**

```mermaid
flowchart TD
    Req[Client Requests Playback] --> Cache{Check Redis ZSET}
    Cache -- ZCARD < 2 --> Add[Add UUID to ZSET]
    Cache -- ZCARD >= 2 --> Reject[429 Too Many Requests]
    
    Add --> Play[Allow Playback]
    
    subgraph Heartbeat Loop
    Ping[Client pings /progress/ every 10s] --> Reset[Update ZSET Score to +5 mins]
    end
    Play -.-> Ping
```

1. **Concurrency Lock:** When a stream is requested, it adds the `session_uuid` to a Redis ZSET. If `ZCARD` > 2, access is denied (`429 Too Many Requests`).
2. **Ghost Session Recovery:** If a user closes their laptop abruptly and is locked out on their phone, they can hit `ClearSessionAPIView` (The "Force Play Here" button). This uses `ZPOPMIN` to carefully evict the oldest session in the ZSET, allowing the new device to connect without destroying legitimate concurrent streams (like a Smart TV). Because `ProgressUpdateAPIView` strictly validates heartbeats against the ZSET, the old laptop's next heartbeat returns a `403 Forbidden`, permanently killing the ghost session.
3. **Forensic Watermarking:** The stream API explicitly returns the user's email address alongside the manifest to dynamically render a moving watermark overlay.

### Workflow 5: Write-Behind Caching (Progress Tracking)
**The Problem:** If 10,000 users are watching a video and sending progress updates every 5 seconds, PostgreSQL will instantly crash from the concurrent write load. Furthermore, if Redis runs out of memory, it could silently evict unwritten progress data.
**The Architecture Solution:**
1. **Heartbeat to Redis (with TTL):** The `ProgressUpdateAPIView` does *not* touch the database. It stores the `timestamp` in a Redis Hash (`video_progress:{user_id}:{video_id}`). Crucially, it assigns a 10-minute TTL to the key. Because Redis uses the `volatile-ttl` eviction policy, it guarantees unwritten progress data is never silently wiped during an OOM event before Celery can flush it.
2. **Celery Beat Flusher:** A background `Celery Beat` task runs every 2 minutes, scanning the Redis Hashes and executing a bulk `bulk_update` or `update_or_create` against PostgreSQL. This batches thousands of writes into a single transaction.
3. **Beacon API (Tab Close):** If the user closes the tab, the browser uses the native `navigator.sendBeacon()` API to hit `SyncProgressAPIView`. To prevent DDOS attacks bypassing the cache, this also writes securely to the Redis Hash (with a TTL), allowing the Celery Flusher to safely batch the final heartbeat into PostgreSQL.

### Workflow 6: Video Metadata Hardening (The Serializer Trap)
**The Problem:** Standard ModelSerializers expose all database fields. An attacker could send a `PATCH` request to update a video's title, but simultaneously inject malicious payloads to overwrite the internal `s3_key`, `m3u8_path`, or `aes_key_hex`.
**The Architecture Solution:**
We enforce strict write-level field isolation. The `VideoUpdateSerializer` explicitly lists only the fields that are safe for an instructor to modify (`title`, `description`, `custom_thumbnail_key`). Any attempt to mass-assign internal system fields is silently dropped, protecting the integrity of the transcoding pipeline.

### Workflow 7: S3 Garbage Collection & Sentry Integration
**The Problem:** If an instructor initiates an upload but closes their browser midway through, a `pending` video record and incomplete S3 shards are left orphaned. Furthermore, if an instructor deletes a video, the S3 objects must be physically removed without blocking the web request.
**The Architecture Solution:**
1. **Async Deletion:** When a video is deleted via the API, the Django `perform_destroy` method dispatches `delete_s3_object` as an asynchronous Celery task, immediately returning a `204 No Content` to the user.
2. **Orphan Sweeper:** A Celery Beat task (`purge_abandoned_videos`) runs daily, scanning PostgreSQL for videos stuck in the `pending` status for > 3 days. It deletes the database row and enqueues the S3 deletion.
3. **Sentry Wrappers:** The S3 deletion tasks are wrapped in Sentry `capture_exception` blocks. If AWS is down or the `boto3` client fails to delete the raw MP4 and HLS chunks, it logs the exact failure to Sentry without crashing the worker pool.
