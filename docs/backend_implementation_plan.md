# Backend Setup Plan (Database & Core APIs ONLY)

This plan has been strictly filtered. Everything related to Nginx, Celery, and FFmpeg has been removed, as those belong to other team members. This represents **only your responsibilities**.

## 1. Architecture Diagram (Your Role)

```mermaid
graph TD
    classDef client fill:#eef2ff,stroke:#6366f1,stroke-width:2px,color:#000
    classDef app fill:#fdf4ff,stroke:#c026d3,stroke-width:2px,color:#000
    classDef data fill:#fff7ed,stroke:#f97316,stroke-width:2px,color:#000

    Client[Client App/Browser]:::client
    Worker[FFmpeg Worker]:::client
    
    subgraph Your_Domain ["Your Backend Domain (Django APIs & DB)"]
        Django[Django REST Framework APIs]:::app
        DB[(PostgreSQL)]:::data
        Redis[(Redis)]:::data
        MinIO[(MinIO S3 Mock)]:::data
    end

    Client -- "1. Auth & Stream Metadata" --> Django
    Client -- "2. Upload Complete (Orchestrator)" --> Django
    Worker -- "3. M2M Webhook (X-Webhook-Secret)" --> Django
    
    Django -- "Save/Read Metadata & Write-Behind Sync" --> DB
    Django -- "ZSET Session Locks & Celery Queue" --> Redis
    Django -- "Generate Pre-signed URLs & head_object Verify" --> MinIO
```

## 2. Answers to Your Clarifications

*   **Docker Compose for the Team**: Yes, ideally all members use the same `docker-compose.yml` file. This ensures that when the "Transcode" guy runs his code, he is using the exact same database and Redis instance as your API code. It guarantees "it works on my machine" means it works on everyone's machine.
*   **Local Signed URLs without AWS**: For local development, we will use **MinIO**. MinIO is an open-source object storage server that has the exact same API as AWS S3. You use the Python `boto3` library exactly as if you were talking to S3, but you point it to `localhost:9000`. It will generate valid signed URLs that work locally.
*   **CloudFront Guide**: Since CloudFront cannot be run locally, I have created a separate guide artifact detailing how you will switch to CloudFront Signed Cookies when you eventually deploy to AWS.
*   **Building the APIs directly**: Yes! Once you approve this finalized plan, I will write the code for the AES-128 Key Endpoint (and the other APIs) directly in your repository and leave you a markdown walkthrough document explaining exactly how I built it and how you can test it.

## 3. Your Specific Anti-Piracy Responsibilities

Here is exactly what falls under your "Database & Core APIs" role for the security features. (The actual encryption and file routing are handled by your teammates).

1.  **JWT Authentication**:
    *   **Your Task**: Install and configure `djangorestframework-simplejwt`. Create the Login API that issues the token, and ensure your core APIs require it.
2.  **Signed URLs (Uploads)**:
    *   **Your Task**: Build the `POST /api/videos/upload/initiate/` endpoint. It uses `boto3` to generate a temporary Pre-signed URL pointing to MinIO/S3 so the frontend can upload the video directly.
3.  **AES-128 Key Delivery API**:
    *   **Context**: Your teammate (the transcode guy) will encrypt the videos and store the 16-byte decryption key in PostgreSQL.
    *   **Your Task**: Build the `GET /api/videos/<id>/key/` endpoint. This endpoint must check the user's JWT, verify they are allowed to watch the video, and return the decryption key stored in Postgres.
4.  **Session Limits**:
    *   **Your Task**: When a user hits the Playback API or the AES Key API, your code must write their Session ID to Redis. If they have more than 2 active sessions in Redis, your API must return an error (or boot the oldest session).
5.  **Moving Watermark**:
    *   **Context**: The frontend handles the visual movement.
    *   **Your Task**: Your `GET /api/videos/<id>/stream/` (Metadata API) must simply return the user's email address or username in the JSON response, so the frontend script has the text to overlay.

## 4. Implementation Plan (Execution Steps)

### Phase 1: Local Infrastructure Setup
*   Create `docker-compose.yml` containing PostgreSQL, Redis, and MinIO.
*   Install Python packages: `djangorestframework`, `djangorestframework-simplejwt`, `redis`, `psycopg2-binary`, `boto3`.
*   Update `settings.py` for DB, Redis, and MinIO credentials.

### Phase 2: Database Models
*   Create `core/models.py`:
    *   `Video` (title, status, s3_key, aes_key_hex).
    *   `WatchProgress` (student, video, timestamp).

### Phase 3: Core APIs Construction (My Job to Code)
I will build these APIs for you in `core/views.py`:
1.  **Auth APIs**: JWT Token Obtain/Refresh views.
2.  **Upload Initiate API**: Returns MinIO pre-signed URL for direct upload.
3.  **Playback Metadata API**: Returns `master.m3u8` path and user email for watermark. Validates Session Limits via Redis.
4.  **AES Key API**: Returns the decryption key from the DB. Validates Session Limits via Redis.
5.  **Watch Progress API**: Receives ping events to update timestamps in the DB.

### Phase 4: Heartbeat & Session Management Fixes (V2)

To make the anti-piracy system airtight and protect the database from write exhaustion, we will implement the following industry-standard patterns:

#### 1. Airtight Concurrency Control (Session UUIDs & ZSETs)
*   **Generate Session IDs**: When a user requests to play a video, generate a unique `session_uuid` and pass it to the frontend.
*   **Redis ZSET Tracking**: Store active sessions in a Redis Sorted Set (`ZSET`) named `user_sessions:{user_id}`. The **member** is the `session_uuid` and the **score** is the exact Unix timestamp of expiration (Current Time + 5 minutes). `check_session_limit` will run an O(log(N)) `ZREMRANGEBYSCORE` to instantly delete expired sessions, followed by `ZCARD` to count the remaining active devices.
*   **Strict Heartbeat Validation**: The frontend must ping `ProgressUpdateAPIView` with its `session_uuid`. If the `session_uuid` is missing from the ZSET, the API returns `403 Forbidden`, triggering the frontend to instantly destroy the player.
*   **ClearSessionAPIView**: A new `POST /api/sessions/clear/` endpoint will call `DEL user_sessions:{user_id}`, instantly wiping the ZSET and terminating all older streams.

#### 2. Write-Behind Caching (Database Protection)
*   **Fast Writes (Redis)**: Modify `ProgressUpdateAPIView` to write the 10-second heartbeat progress directly to a Redis hash (`video_progress:{user_id}:{video_uuid}`) instead of PostgreSQL.
*   **Slow Writes (Celery)**: Create an asynchronous Celery Beat background task that runs every 2 minutes. It will scan Redis for updated progress keys and execute a single bulk update to PostgreSQL, drastically reducing I/O.
*   **Triggered Sync (sendBeacon)**: Create a new `POST /api/progress/sync/` endpoint. The frontend will call this using `navigator.sendBeacon()` when the video unloads to guarantee delivery during tab-close. This endpoint bypasses Redis and writes directly to PostgreSQL to ensure exact timestamp accuracy.

### Phase 5: Upload Completion & Queue Orchestration (V2)
**Is this your role?** Yes. While your teammate is responsible for writing the actual FFmpeg transcoding code that *consumes* the queue, your Django API must act as the Orchestrator that *produces* the message for the broker when the upload finishes.

#### 1. The Upload Complete API
Create `POST /api/videos/<uuid>/upload/complete/`. The frontend will call this API immediately after the direct-to-MinIO `PUT` request finishes.

#### 2. Strict Ownership Authorization
The API will perform a strict `Video.objects.get(id=uuid, uploaded_by=request.user)` query. This prevents an authenticated attacker from guessing another user's UUID and prematurely triggering or disrupting their upload flow.

#### 3. Server-Side S3 Verification
The API will use `boto3.head_object()` against MinIO. It verifies the file physically exists and that `ContentLength > 0`. If this fails, it fails fast with a `400 Bad Request` and does not touch the database.

#### 4. Atomic Idempotency (Race Condition Protection)
Once the file is verified to exist, the API runs an atomic database query: `updated_rows = Video.objects.filter(id=uuid, status='pending').update(status='queued')`. If `updated_rows == 0`, we instantly know another thread is already queuing this valid file, so we safely return `200 OK` and halt.

#### 5. Message Broker Trigger (Celery)
If the atomic update succeeds, the API uses `celery.send_task('transcode_video', [video.id, video.s3_key])` to securely push the job onto the Redis queue.

#### 6. Worker State Progression (For Your Teammate)
When your teammate builds the FFmpeg worker, their code must:
* Immediately update `Video.status` to `processing` on start.
* Wrap the transcoding logic in a `try/except` block and update the status to `failed` if an error occurs.

#### 7. Worker Communication (Webhook vs. Celery Backend)
To answer your architectural question: **We will rely exclusively on the M2M Webhook (`POST /api/videos/<uuid>/webhook/processed/`)** rather than the Celery Result Backend. 
* **Why:** Polling the Celery Result Backend for task completion is inefficient. The Webhook approach is purely event-driven. Furthermore, it completely decouples the stack; if your teammate decides to rewrite the FFmpeg worker in Go or Node.js instead of Python/Celery, they can still simply consume the Redis queue and fire the HTTP Webhook to hand the AES Key back to Django.

#### 8. Webhook Security & Resilience (V3)
Because the Webhook is exposed over HTTP, we must implement bulletproof defenses against network manipulation and state corruption:

*   **Idempotency (Retry Vulnerability):** Because the worker uses exponential backoff, it might accidentally resend a payload if a network drop hides our `200 OK`. The webhook API will check if `video.status == 'ready'`. If so, it instantly returns `200 OK` and halts, preventing database overwrites or downstream duplicates.
*   **Replay Attack Prevention (X-Timestamp):** To prevent attackers from capturing and replaying valid webhook payloads, the FFmpeg worker must include an `X-Timestamp` header. Django will reject any webhook older than 60 seconds. (Note: Production will also strictly enforce HTTPS/TLS 1.2+ to encrypt transit).
*   **Strict Authentication (Static Secret):** The Django API will verify an `X-Webhook-Secret` header against the `INTERNAL_WEBHOOK_SECRET` environment variable. If it doesn't match, it throws a `403 Forbidden`.
*   **Strict Payload Validation:** Django will rigorously validate the incoming JSON to ensure `m3u8_path` and `aes_key_hex` are valid strings before touching the database.
*   **Key Encryption at Rest:** Storing the `aes_key_hex` in plaintext in PostgreSQL is a critical vulnerability. I will install a package like `django-cryptography` to encrypt the AES key before it is written to the database. It will only be decrypted in memory when a validated user requests it.

Once you approve this utterly bulletproof, enterprise-grade orchestration flow, I will execute Phase 5!
