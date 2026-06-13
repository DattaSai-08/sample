# Cross-Team API & Integration Contract

**To:** Team 2 (Async Transcoding), Team 3 (Frontend), and DevOps / SRE  
**From:** Team 1 (Backend & Database Core APIs)  

This document defines the strict integration requirements, security traps, and API contracts for the Video Streaming Platform infrastructure.

---

## Part 1: Team 2 (Async Transcoding Pipeline)

### The FFmpeg Webhook Contract
When your FFmpeg worker finishes transcoding and encrypting a video, it must hit this endpoint to synchronize the state back to the PostgreSQL database.

**URL:** `POST /api/videos/<video_uuid>/webhook/processed/`  
**Content-Type:** `application/json`

> [!IMPORTANT]
> This is a machine-to-machine (M2M) endpoint. Do NOT attempt to use JWT Bearer tokens here. You must use the custom headers defined below.

**Required Headers:**
* `X-Webhook-Secret`: A static, high-entropy secret key shared via environment variables (`INTERNAL_WEBHOOK_SECRET`).
* `X-Timestamp`: The current Unix epoch timestamp in seconds. 

> [!WARNING]
> **The "Clock Drift" Trap:** Your `X-Timestamp` replay protection is brilliant, but you must be aware of Clock Drift. If Team 2's worker node and your Django server are not perfectly synchronized via NTP (Network Time Protocol), the worker's clock might be naturally 45 seconds behind your server's clock. If you enforce a strict 60-second expiration, even legitimate requests might get rejected with a `403 Forbidden` simply because of the drift.  
> **The fix:** A 60-second window is usually fine, but if Team 2 starts complaining about random 403s, bump that expiration window to 300 seconds (5 minutes). Replay attacks on internal VPC webhooks are rare; 5 minutes is plenty tight to stop malicious actors without punishing slightly out-of-sync servers.

**Request Body (Success Scenario):**
```json
{
    "status": "ready",
    "m3u8_path": "uploads/123e4567/master.m3u8",
    "aes_key_hex": "1a2b3c4d5e6f...",
    "duration": 150.5,
    "width": 1920,
    "height": 1080,
    "thumbnail_path": "uploads/123e4567/thumbnail.jpg"
}
```

### Request Body (Failure Scenario)

If the FFmpeg process crashes, throws a fatal exception, or the video file is irreparably corrupted, catch the error in your Celery task and send this payload.

```json
{
    "status": "failed"
}
```

*Note: You do not need to send the `m3u8_path` or `aes_key_hex` if the status is failed.*

### Expected Responses

Your worker must handle these HTTP response codes gracefully.

- **200 OK (Success):** The database has been securely updated.
- **200 OK (Idempotent Hit):** Django returns `"Already processed"`. Treat this as a success and terminate your retry loop.
- **400 Bad Request:** You sent `status: "ready"` but forgot to include the `m3u8_path` or `aes_key_hex`, or your JSON formatting is invalid.
- **403 Forbidden:** Your headers are either missing, incorrect, or your `X-Timestamp` is older than 60 seconds (Replay Attack blocked).
- **404 Not Found:** The `<video_uuid>` in the URL does not exist in the PostgreSQL database.

### Team 2 Implementation Requirements & Constraints

1. **Malicious File Extensions (The .exe Trap):** 
   **RISK:** An attacker renames a malicious `.exe` to `.mp4` and uploads it. 
   **Action:** Team 2 must handle rigorous file validation in FFmpeg before executing any transcoding sub-processes to prevent Remote Code Execution (RCE).
2. **Infrastructure Run-Time Limits:** 
   While the Django backend allows 6 hours for transcoding, Team 2 owns the physical infrastructure running the FFmpeg worker. If Team 2 deploys their worker on an AWS EC2 Spot Instance, or has a Docker container orchestrated to kill long-running processes after 1 hour, it will still crash. Team 2 must ensure their hardware and container runtime respect the 6-hour limit.
3. **The 6-Hour Database Connection Trap:** 
   Before you run the `ffmpeg` subprocess, you MUST explicitly close your PostgreSQL database connection (`connection.close()`). If your worker hangs onto the connection for a 6-hour transcode, you will exhaust the database pool and crash the main API. 
4. **Exponential Backoff:** If you receive a `502 Bad Gateway`, `504 Gateway Timeout`, or network connection error when calling this webhook, **you must retry**. The Django backend might be restarting or deploying.
5. **Idempotency Safety:** Because the Django API is strictly idempotent, you can safely resend the webhook as many times as you want if you are unsure if it arrived. It will never corrupt the database.
6. **The Soft Timeout Catch Block:** You MUST wrap your FFmpeg transcoding logic in a `try... except SoftTimeLimitExceeded:` block. If Celery kills the process, you must gracefully catch this exception, delete the orphaned temporary files on your local disk, and send a final payload with `"status": "failed"` back to Django. Otherwise, the database will infinitely wait in `processing` status.

---

## Part 2: Team 3 (Frontend / UI)

### 1. The LCP / 10MB UX Trap
To preserve the site's Largest Contentful Paint (LCP) score and prevent massive UI lag on the dashboard, the S3 presigned URL for custom thumbnails is strictly capped at 2MB (not 10MB). If an instructor provides a larger image, your frontend code must use a hidden HTML5 Canvas to compress and down-sample the JPEG before uploading it.

### 2. S3 Multipart Upload Requirements
Your JavaScript file slicer MUST use a chunk size of **5MB or larger** (e.g., 10MB or 50MB). Only the final chunk is allowed to be smaller than 5MB. If you attempt to upload 1MB chunks, AWS S3 will permanently reject the assembly request.

### 3. API Pagination
Team 3 must be notified that the `/api/videos/` endpoint is now paginated. Responses now use the standard JSON structure. You must adapt your UI to handle:
```json
{
    "count": 142,
    "next": "http://127.0.0.1:8000/api/videos/?page=2",
    "previous": null,
    "results": [...]
}
```

---

## Part 3: DevOps / SRE

> [!NOTE]
> **Complete Delegation:** Backend engineers are not responsible for setting up the actual pagers or Dashboards. The DevOps team is responsible for monitoring.

### 1. Sentry Alerts & Datadog Monitors
The DevOps team is responsible for looking at your Sentry logs and creating Alert Rules (e.g., "Page the on-call engineer if `purge_abandoned_videos` throws an exception"), or setting up a Datadog monitor that runs `SELECT COUNT(*) FROM core_video WHERE status='pending'` and triggers a Slack ping if it hits 500.

### 2. The S3 "Zombie Parts" Trap
> [!CAUTION]
> Because multipart uploads chunk files into pieces, an abandoned upload will leave orphaned chunks permanently consuming S3 storage. No Django code is required to fix this. The DevOps team must log into the AWS Console and set an S3 Lifecycle Rule to **"Abort Incomplete Multipart Uploads"** after 3 days.

### 3. S3 CORS Configuration
DevOps must attach a CORS configuration to the S3 bucket that allows `PUT` and `POST` methods from your frontend domain (e.g., `AllowedOrigins: ["https://your-frontend-domain.com"]`), and explicitly exposes the `ETag` header so Team 3's JavaScript can read it.
