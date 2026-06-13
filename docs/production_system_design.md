# Production System Design & Architecture

This document abstracts away local development details and focuses entirely on the production-grade architectural design of the Video Streaming Platform. It elaborates on the system components, data flows, and security measures designed to operate securely at scale.

---

## 1. High-Level System Architecture

The platform follows a modern, decoupled microservices-inspired monolithic architecture. It separates the stateless API layer from stateful databases, asynchronous workers, and heavy object storage.

```mermaid
graph TD
    Client[Client Devices \n Web / Mobile]
    LB[Load Balancer \n API Gateway / CDN]
    
    subgraph Compute Layer
        Django[Stateless Django REST APIs]
        Worker[Asynchronous Video Processor \n FFmpeg]
    end
    
    subgraph Data & Storage Layer
        Redis[(In-Memory Cache \n Redis)]
        Postgres[(Relational Database \n PostgreSQL)]
        S3[(Object Storage \n AWS S3 / MinIO)]
    end
    
    Client -- 1. HTTPS / JWT --> LB
    LB --> Django
    
    %% Storage connections
    Client -- 2. Direct Upload / Stream --> S3
    
    %% Internal
    Django -- Atomic Operations --> Redis
    Django -- MVCC Transactions --> Postgres
    Django -- Generate Signed URLs --> S3
    
    Worker -- Pull/Push Video --> S3
    Worker -- Webhook M2M Auth --> Django
```

### Component Breakdown:
*   **Compute Layer (Django REST):** A completely stateless cluster of API servers. Because session data is offloaded to Redis and files to S3, this layer can horizontally scale infinitely behind a Load Balancer to handle traffic spikes.
*   **Worker Layer (FFmpeg Processor):** A background service completely decoupled from the main API. It handles the CPU-intensive tasks of converting massive video files into fragmented, encrypted streams without freezing the user-facing APIs.
*   **Data Layer (PostgreSQL):** The source of truth. Handles relational data (Users, Courses, Progress). It utilizes Multi-Version Concurrency Control (MVCC) to ensure that high-frequency writes (like watch progress) do not lock up read queries.
*   **Caching Layer (Redis):** Handles ephemeral, high-speed data. Used strictly as a concurrency lock and session state manager to prevent account sharing.
*   **Storage Layer (S3):** Offloads all heavy media. The API layer never touches a video file directly.

---

## 2. The Video Upload & Processing Pipeline

Handling massive video files requires bypassing the traditional web server to prevent memory exhaustion and thread-blocking.

```mermaid
sequenceDiagram
    participant C as Client
    participant A as API (Django)
    participant S as Object Storage (S3)
    participant Q as Celery/Redis Queue
    participant W as Processing Worker
    
    C->>A: 1. POST /upload/initiate/
    A->>A: 2. Create Video (Status: Pending)
    A->>S: 3. Generate Pre-signed S3 URL
    A-->>C: 4. Return Pre-signed URL & UUID
    C->>S: 5. PUT Video File directly to S3
    
    C->>A: 6. POST /upload/complete/
    A->>S: 7. Verify S3 Object (head_object)
    A->>A: 8. Atomic Database Lock (Pending -> Queued)
    A->>Q: 9. Enqueue Transcoding Job
    
    Q->>W: 10. Consume Transcode Task
    W->>S: 11. Download Raw Video
    Note over W: 12. Transcode to HLS & AES-128 Encrypt
    W->>S: 13. Upload .m3u8 and .ts segments
    
    W->>A: 14. POST /webhook/processed/ (X-Webhook-Secret & Timestamp)
    A->>A: 15. Encrypt AES Key (Fernet) & Set Status Ready
    A-->>W: 200 OK (Idempotent)
```

### Elaboration:
1.  **Pre-signed URLs:** The API generates a cryptographic signature giving the client temporary, direct write-access to a specific path in S3. This completely bypasses the API servers.
2.  **Upload Orchestration:** Instead of the worker polling S3, the client tells Django it finished uploading. Django rigorously verifies the file's physical presence, claims a database lock to prevent race conditions, and securely enqueues the job via Celery.
3.  **Machine-to-Machine Webhook:** Once the worker finishes encrypting the video, it needs to sync the database. It uses a highly secure, static `X-Webhook-Secret` API key and an `X-Timestamp` header (for Replay Attack prevention) to securely finalize the job. The AES keys are then stored encrypted in the database via Fernet.

---

## 3. Anti-Piracy & Content Delivery Architecture

Delivering video securely requires multiple layers of defense to prevent mass-downloading, account sharing, and screen recording.

### Defense 1: AES-128 HLS Encryption
Standard MP4 files can be intercepted and downloaded. To solve this, the video is chunked into 10-second `.ts` segments, and every segment is encrypted.
*   When a client requests a video, they receive a manifest (`.m3u8`).
*   The player reads the manifest and hits the `/api/videos/{uuid}/key/` endpoint.
*   The API validates the user's JWT and delivers the raw AES key bytes dynamically. Without this key, the downloaded video files are useless noise.

### Defense 2: Atomic Session Locking (Account Sharing)
To prevent one user from sharing their password with 50 people, the system enforces a strict concurrent stream limit.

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

*   **Atomic Operations (ZSETs):** To solve the classic Reader-Writer race condition (two people pressing play at the exact same millisecond), Redis uses a Sorted Set (ZSET) to track active heartbeat UUIDs for a user. By checking the size of this set (`ZCARD`), the system can accurately enforce concurrency limits in `O(log(N))` time.
*   **Heartbeat Mechanism:** A user's slot is kept open via a 5-minute Expiration Timestamp stored as the ZSET score. The video player continuously pings the progress API, advancing that timestamp. If the user closes the browser, the heartbeat stops, the score expires in the past, and the slot is automatically culled on the next stream attempt.
*   **Ghost Session Recovery:** If a user closes a laptop abruptly without triggering a logout, the server holds the session for 5 minutes. If they try to watch on their phone immediately, they hit a 429 error. They can use the "Force Play Here" API (`ClearSessionAPIView`) to wipe their Redis ZSET. The old laptop, if it ever wakes up, will be rejected by the progress API with a 403 Forbidden because its `session_uuid` is no longer in the ZSET, preventing duplicate streaming.

### Defense 3: Forensic Moving Watermarks
To deter screen recording, the API attaches the user's authenticated email address to the video stream metadata. The frontend video player dynamically overlays this email onto the video, moving it randomly. If the user uses OBS or a screen recorder, their own email is permanently burned into the pirated footage.

---

## 4. Database Write Optimization (Write-Behind Caching)

Handling user watch progress at scale creates a massive database bottleneck. If 50,000 concurrent users send a progress heartbeat every 5 seconds, it results in 10,000 PostgreSQL writes per second.

### The Write-Behind Strategy
1. **Redis Hashes:** The `ProgressUpdateAPIView` is entirely decoupled from PostgreSQL. It writes the current timestamp strictly to an ephemeral Redis Hash.
2. **Asynchronous Batching:** A `Celery Beat` scheduler wakes up every 2 minutes. It scans Redis for all modified progress hashes and executes a bulk `update_or_create` transaction against PostgreSQL. This reduces 1,200,000 individual heartbeat writes into 1 single database transaction every two minutes.
3. **Tab Close Protection (`sendBeacon`):** Because Redis holds the progress temporarily, a user closing their tab right before the 2-minute flush would lose a minute of progress. To solve this, the frontend triggers the browser's native `navigator.sendBeacon()` API on tab close. This hits a dedicated `SyncProgressAPIView` that synchronously commits the final timestamp to PostgreSQL before the browser exits.

---

## 5. Classic Architectural Anti-Patterns & Resolutions

During the design phase, several classic distributed systems flaws were identified and methodically patched using industry-standard patterns.

### 5.1 The "Check-Then-Act" Race Condition (TOCTOU)
*   **The Flaw:** In the queue orchestration API, checking if a video is pending (`if video.status == 'pending': queue_job()`) is vulnerable to Time-Of-Check to Time-Of-Use (TOCTOU) race conditions. If a user double-clicks the upload button, two threads could read the status simultaneously, pass the check, and enqueue two duplicate jobs, draining compute resources.
*   **The Resolution:** **Atomic Database Locks.** The system uses an atomic SQL query: `updated_rows = filter(status='pending').update(status='queued')`. If `updated_rows == 0`, the second thread instantly knows it lost the race and returns a safe `200 OK` without touching the broker.

### 5.2 The "Thundering Herd" Write Bottleneck
*   **The Flaw:** High-frequency, synchronized API calls (like thousands of clients sending progress heartbeats every 5 seconds) create a "Thundering Herd" that overwhelms relational database connection pools and disk I/O, causing systemic crashes.
*   **The Resolution:** **Write-Behind Caching.** As detailed in Section 4, the architecture absorbs the herd using ultra-fast, in-memory Redis Hashes, and completely decouples the synchronous API from the database. A background worker batches the state into PostgreSQL asynchronously.

### 5.3 The Webhook Idempotency Paradox
*   **The Flaw:** The FFmpeg worker must use exponential backoff to survive network drops. However, if the worker successfully hits the Django Webhook but the network drops the `200 OK` response, the worker assumes failure and fires a duplicate webhook 5 seconds later. If the API blindly processes it, it could overwrite database rows or trigger duplicate downstream events.
*   **The Resolution:** **Idempotent Handlers.** The Django API checks if `video.status == 'ready'`. If it is, it silently absorbs the duplicate payload and returns a `200 OK`, safely breaking the worker's infinite retry loop.

### 5.4 The `O(N)` Cache Scanning Bottleneck
*   **The Flaw:** Originally, the system tracked concurrent user sessions by creating unique Redis string keys (e.g., `user_sessions:{id}:{uuid}`). To count them, it required running `SCAN` or `KEYS` to match a wildcard pattern. In a production environment with millions of keys, wildcard scanning is an `O(N)` operation that blocks the single-threaded Redis event loop, causing massive latency spikes.
*   **The Resolution:** **Sorted Sets (ZSET).** The architecture was migrated to use a single ZSET per user, with the `session_uuid` as the member and the expiration timestamp as the score. Counting active sessions is now a highly efficient `O(log(N))` `ZCOUNT` operation, and expiring old sessions uses an instant `ZREMRANGEBYSCORE`.

### 5.5 Distributed State Inconsistency (The Ghost Session)
*   **The Flaw:** When relying on a 5-minute Redis TTL for session locking, a user who loses internet on their laptop cannot "logout." The server continues to hold their session slot. If they switch to a mobile device, they are erroneously locked out (a "Ghost Session").
*   **The Resolution:** **Strict ZSET Heartbeat Validation.** The system allows the mobile device to fire a `ClearSessionAPIView` which nukes the Redis ZSET entirely. Because the backend strictly validates all incoming heartbeats against the ZSET membership, if the old laptop ever reconnects, its heartbeat is instantly rejected with a `403 Forbidden`, permanently destroying the ghost session.

### 5.6 M2M Replay Attacks
*   **The Flaw:** Exposing a Machine-to-Machine webhook over HTTP means an attacker could intercept the `X-Webhook-Secret` and payload, and then blindly "replay" the exact same POST request continuously to corrupt state or probe for vulnerabilities.
*   **The Resolution:** **Temporal Expiration (`X-Timestamp`).** The worker is forced to inject an `X-Timestamp` header. The Django API immediately drops any payload where the timestamp is older than 60 seconds, rendering intercepted payloads totally useless to attackers.
