# Walkthrough: S3 Multipart Uploads, Visibility & DLQ Monitoring

The backend infrastructure has been successfully upgraded to support 10GB video uploads, rigorous visibility enforcement, and bulletproof background task execution. 

Here is a summary of the completed technical changes:

## 1. Database Upgrade
- **New Fields:** `visibility` (public, private, unlisted), `width`, `height`, `auto_thumbnail_key`, and `custom_thumbnail_key` were added to the `Video` model in `core/models.py`.
- **Performance:** A B-Tree index (`db_index=True`) was added to `visibility` to ensure the catalog dashboard queries remain extremely fast.

## 2. The 10GB Upload Engine (S3 Multipart)
We completely ripped out the old single-POST logic and replaced it with a three-step orchestration in `core/views.py`:
- `MultipartInitiateAPIView`: Generates the AWS `UploadId`.
- `MultipartPresignAPIView`: Distributes S3 `upload_part` pre-signed URLs to the frontend. Note: We explicitly set `ExpiresIn=14400` (4 hours) to prevent mid-upload expiration for users on slow connections.
- `MultipartCompleteAPIView`: Validates the JSON array containing the double-quoted `ETag` strings and finalizes the assembly on S3.
- `MultipartAbortAPIView`: Provides a `DELETE` endpoint for Team 3 if the user manually clicks "Cancel Upload", instantly cleaning up the S3 chunks instead of waiting 3 days for the AWS Lifecycle Rule.
- **Concurrency Locks:** The database transitions inside `MultipartCompleteAPIView` are now wrapped in `transaction.atomic()` with a `select_for_update()` lock. This makes the Celery task dispatch mathematically bulletproof, preventing duplicate transcoding runs if a user double-submits.

## 3. Custom Thumbnail UX & Cleanup
- Added `ThumbnailInitiateAPIView` strictly capped at **2MB** to preserve the platform's LCP score. Team 3 is expected to compress larger images client-side before requesting a URL.
- When an instructor updates their thumbnail via `VideoUpdateAPIView`, a Celery task (`delete_s3_object.delay()`) is immediately dispatched to asynchronously prune the old image from AWS S3.
- **DevOps Note:** Up to now, Django only ever put or got files. Because Django now explicitly deletes objects during custom thumbnail overwrites and `MultipartAbortAPIView` calls, DevOps must update the IAM Role/Policy to allow `s3:DeleteObject` for the Django application, or AWS will throw `AccessDenied` errors.

## 4. Visibility Enforcement
- `VideoListAPIView` filters the catalog view to only show `public` videos unless the requesting user is the instructor.
- `VideoStreamAPIView` and `VideoKeyAPIView` actively intercept requests for `private` videos, throwing a `403 Forbidden` if the user doesn't hold an active `Enrollment` or isn't the owner.

## 5. Garbage Collection & DLQ Monitoring
- A new Celery Beat task, `purge_abandoned_videos`, was created in `core/tasks.py`. It runs asynchronously to purge database records that have been stuck in the `pending` state for more than 3 days, perfectly mirroring your AWS S3 Lifecycle Rule.
- **Sentry Integration:** The `sentry-sdk` was integrated into `config/settings.py`. The `purge_abandoned_videos` task is explicitly wrapped in a try/except block to throw exceptions directly to Sentry, ensuring DevOps is paged immediately if the garbage collection query crashes silently.

## 6. Celery Worker Timeouts
- To protect the massive 10GB transcode processes from being killed prematurely by the message broker, `config/settings.py` was updated with `CELERY_TASK_TIME_LIMIT = 21600` (6 hours) and a soft limit of 5.5 hours.

## 7. V7 Security Hardening Audit Fixes
Following a deep security audit, 17 targeted vulnerabilities were patched:
- **Secrets Management:** `INTERNAL_WEBHOOK_SECRET` and `SECRET_KEY` placeholders in `.env` were replaced with cryptographically secure 64-character tokens. `drop_db.py` was refactored to securely use dotenv. `ALLOWED_HOSTS` now defaults to failing closed.
- **REST APIs & DRF:** `VideoListAPIView` is now paginated (20 per page). `MultipartAbortAPIView` was moved to a `DELETE` query parameter. Heartbeat timestamps are validated natively in Python (`timestamp >= 0`) to shield PostgreSQL.
- **Data Protection:** Reverted to public S3 URLs for thumbnails to avoid the N+1 cryptographic HMAC trap. Created `VideoUpdateSerializer` to block malicious PATCH attempts against critical internal fields.
- **Background Tasks:** Added retry loops and Sentry wrappers to `delete_s3_object` and `flush_video_progress_to_db` to prevent silent data loss. `purge_abandoned_videos` now successfully triggers asynchronous S3 object deletion for all orphaned records.
- **Cache Persistence:** Explicitly set the Redis `maxmemory-policy` to `volatile-ttl` and added a strict 10-minute TTL to progress heartbeats in `ProgressUpdateAPIView` to prevent silent data loss during Out of Memory (OOM) evictions.

> **Action Required:** Team 3 (Frontend) must be notified that `/api/videos/` is now paginated. Responses now use the standard `{ count, next, previous, results }` JSON structure.

## 8. 4-Pillar "Denial of Wallet" Defense
To protect the underlying AWS billing from malicious massive file uploads (e.g. scripts attempting to push 500TB to S3), a strict four-pillar defense architecture was fully implemented:
1. **The Pre-Sign Quota (Token Exhaustion):** A database-level quota logic tracks the number of URLs generated per upload in `MultipartPresignAPIView`. The query is wrapped in an atomic `select_for_update()` lock to prevent TOCTOU race conditions. If an upload requests more than 1,000 chunk URLs (enough for a 10GB file with 50MB chunks + 800 retries), it is instantly hit with a `429 Too Many Requests`.
2. **The Pre-Assembly Audit (The Trapdoor):** In `MultipartCompleteAPIView`, before telling AWS to physically stitch the chunks together, Django uses the AWS `list_parts` paginator to pull metadata for all chunks safely (even if there are >1,000 chunks). It sums the exact byte size of all unstitched chunks. If the sum exceeds 10GB, Django instantly triggers `abort_multipart_upload` (wiping the S3 objects without incurring assembly costs), flags the video as `failed`, and logs a fatal alert to Sentry.
3. **The S3 Lifecycle Janitor:** Enforced at the AWS level (3-day Abort Incomplete rule).
4. **Cloud Billing Alarms:** Enforced at the AWS level (Budgets & SNS thresholds).
