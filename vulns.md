# ============================================================================
# SECURITY AUDIT — Video Streaming Platform (Backend & Core APIs)
# Last Reviewed: 2026-06-11
# Scope: core/views.py, core/models.py, core/tasks.py, core/serializers.py,
#         config/settings.py, docker-compose.yml, .env, core/urls.py
# ============================================================================


# ============================================================================
# SECTION 1: PRE-SIGNED URL ATTACK SURFACE
# ============================================================================

## 1A. What is Exposed vs. What is Hidden (INFORMATIONAL)
- EXPOSED: AWS_ACCESS_KEY_ID (e.g., "minioadmin") is visible in the X-Amz-Credential
  URL parameter. This is normal and by AWS design.
- HIDDEN: AWS_SECRET_ACCESS_KEY is NEVER exposed. It is used mathematically
  server-side to compute X-Amz-Signature. Cannot be reverse-engineered.

## 1B. Inherent Security Protections (INFORMATIONAL)
- TAMPER-PROOF: Modifying any URL parameter (Key, Bucket, Expires) invalidates
  the X-Amz-Signature hash → S3 returns 403 Forbidden.
- TIME-LIMITED: Multipart chunk URLs expire after 4 hours (ExpiresIn=14400).
  Thumbnail URLs expire after 1 hour (ExpiresIn=3600).
- CONTENT-TYPE LOCKED: Multipart initiate locks ContentType to 'video/mp4'.
  Thumbnail presigned POST restricts to image/* MIME types.

## 1C. Denial of Wallet / Storage Exhaustion — Thumbnails [FIXED]
- STATUS: FIXED via content-length-range condition.
- ThumbnailInitiateAPIView enforces ["content-length-range", 1, 2097152] (2MB cap).
- FILE: core/views.py → ThumbnailInitiateAPIView (line 252)

## 1D. Denial of Wallet / Storage Exhaustion — Video Chunks [OPEN]
- RISK: MultipartPresignAPIView generates upload_part presigned URLs with no
  per-chunk size enforcement. S3 Multipart allows individual parts up to 5GB.
  A malicious instructor could upload arbitrarily large chunks. However, this
  is partially mitigated by the fact that only instructors can initiate uploads.
- FILE: core/views.py → MultipartPresignAPIView (line 141)
- MITIGATION: Instructor-only access + S3 Lifecycle Rule (3-day auto-abort)
  limits the blast radius. Full fix would require a CloudFront/Nginx layer
  that inspects Content-Length before proxying to S3.
- SEVERITY: LOW (attacker must be an authenticated instructor)

## 1E. URL Interception over HTTP [OPEN — Production Only]
- RISK: Pre-signed URLs generated over plain HTTP can be intercepted via
  MITM on shared networks. Attacker could upload their own file.
- FILE: .env → AWS_S3_ENDPOINT_URL=http://127.0.0.1:9000
- FIX: Enforce HTTPS/TLS for both Django API and S3 endpoint in production.
  Acceptable for local development only.

## 1F. Malware Disguised as MP4 [MITIGATED]
- RISK: Attacker renames a .exe to .mp4 and uploads it.
- MITIGATION: FFmpeg worker will attempt to decode the file. Non-video files
  will cause FFmpeg to error out → status set to "failed". The malicious file
  is never served to end users. Fully mitigated by architecture.

## 1G. Multipart Upload ID Leak [LOW RISK]
- RISK: The upload_id returned by MultipartInitiateAPIView is sent back to the
  frontend in the JSON response. If a MITM intercepts this, they cannot do
  anything meaningful because presign URLs are scoped to the specific S3 key
  and require the original AWS credentials to generate.
- STATUS: Acceptable. Protected by HTTPS in production.


# ============================================================================
# SECTION 2: AUTHENTICATION & SESSION SECURITY
# ============================================================================

## 2A. JWT Lifetime [FIXED]
- STATUS: FIXED. ACCESS_TOKEN_LIFETIME is now timedelta(minutes=30).
- FILE: config/settings.py → SIMPLE_JWT (line 131)

## 2B. JWT Token Blacklisting [FIXED]
- STATUS: FIXED. Token blacklist app is installed and LogoutAPIView
  correctly calls token.blacklist().
- FILE: config/settings.py → INSTALLED_APPS includes
  'rest_framework_simplejwt.token_blacklist'
- FILE: core/views.py → LogoutAPIView (line 552)

## 2C. ClearSessionAPIView Rate Limit [FIXED]
- STATUS: FIXED. ClearSessionAPIView now has throttle_classes = [UserRateThrottle]
  which limits to 60/minute per the DEFAULT_THROTTLE_RATES.
- FILE: core/views.py → ClearSessionAPIView (line 397)

## 2D. ZSET Session Check Atomicity [FIXED]
- STATUS: FIXED. check_session_limit() now uses a Lua script for atomic
  cull-check-add, eliminating the race condition.
- FILE: core/views.py → check_session_limit() (line 45-74)


# ============================================================================
# SECTION 3: WEBHOOK SECURITY
# ============================================================================

## 3A. Webhook Secret Comparison — Timing Attack [FIXED]
- STATUS: FIXED. Uses hmac.compare_digest() for constant-time comparison.
- FILE: core/views.py → VideoProcessedWebhookAPIView (line 484)

## 3B. Webhook Default Secret Fallback [FIXED]
- STATUS: FIXED. INTERNAL_WEBHOOK_SECRET uses os.environ['INTERNAL_WEBHOOK_SECRET']
  (bare bracket access). Django will crash on startup if the variable is missing.
- FILE: config/settings.py (line 22)

## 3C. Webhook Idempotency & Replay [MITIGATED]
- Idempotency: If video.status == 'ready', returns 200 OK without touching DB.
- Replay Protection: X-Timestamp header must be within 60 seconds of server time.
- Both are correctly implemented.

## 3D. VULNERABILITY — Webhook Accepts Arbitrary m3u8_path / thumbnail_path [OPEN]
- RISK: The webhook blindly saves whatever m3u8_path and thumbnail_path strings
  Team 2's worker sends. A compromised or malicious worker could set m3u8_path
  to a path pointing at another user's video, or inject path traversal characters.
- FILE: core/views.py → VideoProcessedWebhookAPIView (line 527, 545-546)
- FIX: Validate that m3u8_path starts with the expected prefix
  (f"uploads/{video.id}/") before saving. Same for thumbnail_path.
- SEVERITY: MEDIUM (requires compromised worker or INTERNAL_WEBHOOK_SECRET)


# ============================================================================
# SECTION 4: DATA ENCRYPTION & SECRETS MANAGEMENT
# ============================================================================

## 4A. DATABASE_ENCRYPTION_KEY Auto-Generated Fallback [FIXED]
- STATUS: FIXED. Uses os.environ['DATABASE_ENCRYPTION_KEY'] (bare bracket).
  Django crashes on startup if the key is missing. No random fallback.
- FILE: config/settings.py (line 26)

## 4B. Hardcoded Credentials in docker-compose.yml [FIXED]
- STATUS: FIXED. docker-compose.yml now uses environment variable interpolation
  with safe defaults: ${DB_PASSWORD:-postgrespassword}, ${REDIS_PASSWORD:-redispassword},
  ${AWS_ACCESS_KEY_ID:-minioadmin}, ${AWS_SECRET_ACCESS_KEY:-minioadminpassword}.
- FILE: docker-compose.yml (lines 6-7, 16, 27-28)

## 4C. .env Contains Real Credentials [INFORMATIONAL]
- RISK: The .env file contains a real database password (13144819).
  The .gitignore correctly blocks .env from being pushed.
- FILE: .gitignore → line 2: ".env"
- VERIFY: Run `git log --all --full-history -- .env` to confirm .env was never
  committed. If it was, rotate all credentials and purge history.

## 4D. VULNERABILITY — drop_db.py Contains Hardcoded Password [OPEN]
- RISK: drop_db.py hardcodes the PostgreSQL password "13144819" on line 3.
  While drop_db.py is listed in .gitignore, this is a dangerous pattern.
  If .gitignore is ever misconfigured, the password leaks.
- FILE: drop_db.py (line 3)
- FIX: Replace with os.environ.get('DB_PASSWORD') or delete this file
  entirely (use `python manage.py flush` or the migration reset workflow instead).
- SEVERITY: MEDIUM

## 4E. VULNERABILITY — INTERNAL_WEBHOOK_SECRET is a Placeholder [CRITICAL]
- RISK: The .env file currently has INTERNAL_WEBHOOK_SECRET=your_long_random_webhook_secret_here.
  If someone deploys with this placeholder, the webhook is effectively wide open
  since any attacker who reads this repo will know the "secret".
- FILE: .env (line 19)
- FIX: Before any deployment, generate a real secret:
  `python -c "import secrets; print(secrets.token_urlsafe(64))"`
- SEVERITY: CRITICAL (in production)

## 4F. VULNERABILITY — SENTRY_DSN is a Placeholder [LOW RISK]
- RISK: SENTRY_DSN=https://your_sentry_dsn_here@sentry.example.com/1 will cause
  Sentry to silently fail to connect. No errors will be captured in production.
  This is not a security vulnerability per se, but it means your DLQ alerting
  is a false sense of security until a real DSN is configured.
- FILE: .env (line 22)
- FIX: Replace with the real DSN from your Sentry project settings before deployment.
- SEVERITY: LOW (observability gap, not a direct exploit vector)


# ============================================================================
# SECTION 5: API INPUT VALIDATION & AUTHORIZATION
# ============================================================================

## 5A. No Authorization on VideoStreamAPIView [FIXED]
- STATUS: FIXED. VideoStreamAPIView now calls check_stream_auth() which verifies
  enrollment or instructor/staff status. Private videos are additionally guarded
  with an explicit visibility check.
- FILE: core/views.py → VideoStreamAPIView (line 304-310)

## 5B. No Authorization on VideoKeyAPIView [FIXED]
- STATUS: FIXED. VideoKeyAPIView now mirrors the same enrollment + visibility checks.
- FILE: core/views.py → VideoKeyAPIView (line 354-360)

## 5C. VideoListAPIView Exposes All Videos [FIXED]
- STATUS: FIXED. VideoListAPIView.get_queryset() now filters by enrollment
  and visibility. Only public videos from enrolled courses are shown, plus
  the instructor's own videos. Staff sees everything.
- FILE: core/views.py → VideoListAPIView (line 379-390)

## 5D. No Upload Rate Limiting [FIXED]
- STATUS: FIXED. MultipartInitiateAPIView has throttle_classes = [UserRateThrottle].
  The global DEFAULT_THROTTLE_RATES limit is 60/minute per user.
- FILE: core/views.py → MultipartInitiateAPIView (line 88)

## 5E. No Instructor Authorization on Upload [FIXED]
- STATUS: FIXED. MultipartInitiateAPIView checks course.instructor != request.user
  and not request.user.is_staff before allowing upload.
- FILE: core/views.py → MultipartInitiateAPIView (line 99-100)

## 5F. SyncProgressAPIView Timestamp Validation [FIXED]
- STATUS: FIXED. SyncProgressAPIView now clamps timestamp to [0, video.duration].
- FILE: core/views.py → SyncProgressAPIView (line 461-464)

## 5G. VULNERABILITY — ProgressUpdateAPIView Has No Timestamp Validation [OPEN]
- RISK: While SyncProgressAPIView (5F) is now properly validated, the heartbeat
  endpoint ProgressUpdateAPIView still writes the raw timestamp from the client
  directly to Redis without any bounds checking. A malicious client could send
  timestamp: -999999 or timestamp: 99999999.
- FILE: core/views.py → ProgressUpdateAPIView (line 414, 433-436)
- FIX: Add the same bounds check as SyncProgressAPIView: clamp to [0, video.duration].
  This requires fetching the video object, which adds a DB hit per heartbeat.
  Alternative: validate only that timestamp is a positive float (cheaper).
- SEVERITY: LOW (corrupts only the attacker's own progress data)

## 5H. VULNERABILITY — VideoUpdateAPIView Allows Uncontrolled Field Updates [OPEN]
- RISK: VideoUpdateAPIView uses the full VideoSerializer for PATCH operations.
  The serializer exposes fields including status, m3u8_path, and course. A
  malicious instructor could PATCH their video's status from 'pending' to 'ready'
  without going through the transcode pipeline, or change the course to hijack
  another instructor's course.
- FILE: core/views.py → VideoUpdateAPIView (line 267-291)
- FIX: Create a dedicated VideoUpdateSerializer that only allows writable fields:
  title, description, visibility, custom_thumbnail_key. All other fields must
  be read_only_fields.
- SEVERITY: HIGH

## 5I. VULNERABILITY — MultipartAbortAPIView Reads Body on DELETE [LOW RISK]
- RISK: MultipartAbortAPIView reads upload_id from request.data on a DELETE
  request. While DRF supports this, some HTTP proxies and CDNs strip the body
  from DELETE requests. This could cause silent failures in production.
- FILE: core/views.py → MultipartAbortAPIView (line 210)
- FIX: Move upload_id to a query parameter: request.query_params.get('upload_id')
  or use a POST method with a clear action indicator.
- SEVERITY: LOW

## 5J. VULNERABILITY — No Pagination on VideoListAPIView [OPEN]
- RISK: VideoListAPIView returns all matching videos in a single response.
  As the catalog grows, this becomes a denial-of-service vector — a single
  request could force Django to serialize thousands of Video objects.
- FILE: core/views.py → VideoListAPIView (line 375)
- FIX: Add pagination_class = PageNumberPagination (or CursorPagination) and
  configure PAGE_SIZE in REST_FRAMEWORK settings.
- SEVERITY: MEDIUM


# ============================================================================
# SECTION 6: INFRASTRUCTURE & CONFIGURATION
# ============================================================================

## 6A. DEBUG Mode [FIXED]
- STATUS: FIXED. DEBUG is now controlled by environment variable with safe default:
  DEBUG = os.environ.get('DEBUG', 'False').lower() == 'true'
- FILE: config/settings.py (line 27)

## 6B. CORS_ALLOW_ALL_ORIGINS = True [OPEN]
- RISK: Any website on the internet can make authenticated API requests to
  your backend if the user has a valid JWT cookie/token.
- FILE: config/settings.py (line 166)
- FIX: Replace with CORS_ALLOWED_ORIGINS = ['https://yourdomain.com'] in
  production. Acceptable for local dev only.

## 6C. ALLOWED_HOSTS [PARTIALLY FIXED]
- STATUS: PARTIALLY FIXED. ALLOWED_HOSTS now reads from env var, but the default
  fallback is '*' (wildcard), which is equivalent to no protection.
- FILE: config/settings.py (line 28)
- CODE: ALLOWED_HOSTS = os.environ.get('ALLOWED_HOSTS', '*').split(',')
- FIX: Change default to '' so it fails closed:
  os.environ.get('ALLOWED_HOSTS', '').split(',')

## 6D. Redis Authentication [FIXED]
- STATUS: FIXED. Redis now uses --requirepass and CELERY_BROKER_URL includes
  the password in the connection string.
- FILE: docker-compose.yml (line 16), config/settings.py (line 139)

## 6E. Health Check Endpoint [FIXED]
- STATUS: FIXED. HealthCheckAPIView exists and is wired at /api/health/.
- FILE: core/views.py → HealthCheckAPIView (line 570), core/urls.py (line 35)

## 6F. VULNERABILITY — No Django Security Headers [OPEN]
- RISK: The application does not set SECURE_HSTS_SECONDS, SECURE_SSL_REDIRECT,
  SECURE_BROWSER_XSS_FILTER, X_FRAME_OPTIONS, or SECURE_CONTENT_TYPE_NOSNIFF.
  This leaves the API vulnerable to clickjacking, MIME sniffing, and protocol
  downgrade attacks in production.
- FILE: config/settings.py (entire file — these settings are missing)
- FIX: Add production security headers block:
  ```python
  SECURE_HSTS_SECONDS = 31536000  # 1 year
  SECURE_HSTS_INCLUDE_SUBDOMAINS = True
  SECURE_SSL_REDIRECT = not DEBUG
  SECURE_CONTENT_TYPE_NOSNIFF = True
  X_FRAME_OPTIONS = 'DENY'
  ```
- SEVERITY: MEDIUM (production only)

## 6G. VULNERABILITY — SECRET_KEY is Django-Insecure Prefix [OPEN]
- RISK: The SECRET_KEY in .env starts with "django-insecure-", which is the
  auto-generated placeholder from `django-admin startproject`. While this is
  loaded from .env (not hardcoded in settings.py), if someone copies this .env
  to production, session cookies and CSRF tokens are trivially forgeable.
- FILE: .env (line 23)
- FIX: Generate a production-grade secret:
  `python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"`
- SEVERITY: CRITICAL (in production)

## 6H. VULNERABILITY — Sentry traces_sample_rate=1.0 in Production [LOW RISK]
- RISK: config/settings.py sets traces_sample_rate=1.0 and profiles_sample_rate=1.0.
  In production, this means every single request is traced and profiled, which will
  significantly increase Sentry costs and add latency overhead.
- FILE: config/settings.py (line 188-189)
- FIX: Set to 0.1 (10%) or lower for production. Use environment variables:
  traces_sample_rate=float(os.environ.get('SENTRY_TRACES_SAMPLE_RATE', '0.1'))
- SEVERITY: LOW (cost/performance, not a security exploit)


# ============================================================================
# SECTION 7: WRITE-BEHIND CACHE (tasks.py) RISKS
# ============================================================================

## 7A. Progress Data Loss on Redis Crash [ACCEPTED RISK]
- RISK: If Redis crashes between heartbeat writes and the 2-minute Celery
  Beat flush, all buffered progress data is permanently lost.
- MITIGATION: This is an accepted trade-off. The sendBeacon/SyncProgressAPI
  handles the tab-close case. For a Redis crash, users simply resume from
  the last flushed checkpoint (max 2 minutes stale). The alternative
  (writing every heartbeat to PostgreSQL) would kill the database.

## 7B. SCAN + DELETE Race in flush_video_progress_to_db [FIXED]
- STATUS: FIXED. Now uses a Lua script for atomic read-and-delete.
- FILE: core/tasks.py (line 26-32, 44)

## 7C. VULNERABILITY — flush_video_progress_to_db Missing Sentry Wrapper [OPEN]
- RISK: purge_abandoned_videos is wrapped in try/except with sentry_sdk.capture_exception(),
  but flush_video_progress_to_db is NOT. If the 2-minute flush task fails
  (e.g., PostgreSQL connection timeout), it fails silently. Progress data
  that was atomically deleted from Redis is permanently lost.
- FILE: core/tasks.py → flush_video_progress_to_db (line 16-75)
- FIX: Wrap the bulk write loop in the same try/except pattern. Consider
  separating the Redis read phase from the DB write phase so that Redis
  keys are only deleted after successful DB commit.
- SEVERITY: MEDIUM (data loss on silent failure)

## 7D. VULNERABILITY — delete_s3_object Swallows Errors Silently [OPEN]
- RISK: The delete_s3_object task catches ClientError and returns a string
  instead of raising or reporting. If S3 deletion consistently fails (e.g.,
  IAM misconfiguration), orphaned objects accumulate silently forever.
- FILE: core/tasks.py → delete_s3_object (line 100-101)
- FIX: Add sentry_sdk.capture_exception(e) in the except block, and consider
  Celery retry with exponential backoff (self.retry(exc=e, countdown=60)).
- SEVERITY: LOW (cost leak, not a direct exploit)


# ============================================================================
# SECTION 8: SERIALIZER & DATA EXPOSURE
# ============================================================================

## 8A. VULNERABILITY — VideoSerializer Exposes Internal S3 Paths [OPEN]
- RISK: The VideoSerializer includes m3u8_path in the fields list. This exposes
  the internal S3 bucket structure (e.g., "uploads/<uuid>/master.m3u8") to
  every authenticated user. An attacker can use this to enumerate the S3
  bucket layout and potentially construct direct S3 URLs.
- FILE: core/serializers.py → VideoSerializer (line 15)
- FIX: Remove m3u8_path from the serializer fields. The manifest URL is
  already served through VideoStreamAPIView, which has proper auth checks.
- SEVERITY: MEDIUM

## 8B. VULNERABILITY — Thumbnail URL Bypasses Auth [OPEN]
- RISK: VideoSerializer.get_thumbnail_url() constructs a direct, unsigned URL
  to the S3/MinIO object. This URL has no expiration and no access control.
  Anyone with the URL can access the thumbnail permanently, even for private
  videos. If thumbnails contain sensitive content (e.g., medical lecture slides),
  this is a data leak.
- FILE: core/serializers.py → get_thumbnail_url() (line 17-22)
- FIX: Generate a short-lived presigned GET URL for thumbnails instead of
  a direct URL. Or accept this as a design trade-off if thumbnails are
  non-sensitive and caching is important for LCP performance.
- SEVERITY: LOW (thumbnails are typically non-sensitive)


# ============================================================================
# SECTION 9: MULTIPART UPLOAD FLOW RISKS
# ============================================================================

## 9A. VULNERABILITY — No Part Number Bounds Validation [OPEN]
- RISK: MultipartPresignAPIView accepts part_numbers from the client without
  validation. AWS S3 supports part numbers 1-10000. A malicious client could
  send part_numbers: [0, -1, 99999] to trigger S3 errors or unexpected behavior.
- FILE: core/views.py → MultipartPresignAPIView (line 132, 139)
- FIX: Validate that each part_number is an integer between 1 and 10000.
- SEVERITY: LOW (causes S3 errors, not exploitation)

## 9B. VULNERABILITY — No Upload ID Validation on Presign/Complete [OPEN]
- RISK: MultipartPresignAPIView and MultipartCompleteAPIView accept upload_id
  from the client without verifying it matches a real S3 multipart upload.
  The upload_id is passed directly to boto3. If someone sends a garbage
  upload_id, S3 will return a NoSuchUpload error, which is caught and returned
  as a 400/500, so this is not exploitable — but it wastes S3 API calls.
- STATUS: Acceptable. S3 handles the validation. Error handling exists.

## 9C. Concurrency — Double-Dispatch Prevention [FIXED]
- STATUS: FIXED. MultipartCompleteAPIView uses transaction.atomic() with
  select_for_update() and checks video.status != 'pending' before dispatching.
- FILE: core/views.py → MultipartCompleteAPIView (line 174-192)

## 9D. VULNERABILITY — 'queued' Not a Valid Status Choice [OPEN]
- RISK: MultipartCompleteAPIView sets video.status = 'queued' (line 188), but
  the Video model's STATUS_CHOICES only defines: pending, processing, ready, failed.
  Django won't raise an error at the application level (CharField doesn't enforce
  choices in save()), but the database now contains a status value that is not
  represented in the model's choices, which will cause confusion and potential
  bugs in any code that switches on STATUS_CHOICES.
- FILE: core/models.py → STATUS_CHOICES (line 21-26) vs core/views.py (line 188)
- FIX: Add ('queued', 'Queued') to STATUS_CHOICES in the Video model.
- SEVERITY: MEDIUM


# ============================================================================
# SECTION 10: GARBAGE COLLECTION & ORPHAN RISKS
# ============================================================================

## 10A. purge_abandoned_videos Sentry Integration [FIXED]
- STATUS: FIXED. Wrapped in try/except with sentry_sdk.capture_exception(e).
- FILE: core/tasks.py → purge_abandoned_videos (line 109-119)

## 10B. VULNERABILITY — purge_abandoned_videos Deletes DB but Not S3 [OPEN]
- RISK: purge_abandoned_videos deletes the Video rows from PostgreSQL, but does
  NOT delete the corresponding raw.mp4 files from S3. If the S3 Lifecycle Rule
  only targets incomplete multipart uploads (AbortIncompleteMultipartUpload),
  completed-but-never-transcoded uploads will persist in S3 forever.
- FILE: core/tasks.py → purge_abandoned_videos (line 112-115)
- FIX: Before deleting each Video record, dispatch delete_s3_object.delay(video.s3_key)
  to clean up the raw file from S3.
- SEVERITY: MEDIUM (cost leak — orphaned S3 storage grows indefinitely)

## 10C. S3 Lifecycle Rule for Incomplete Multipart [NOT VERIFIED]
- STATUS: This is an AWS Console configuration, not code. Cannot be verified
  from the codebase. Ensure DevOps has configured:
  - AbortIncompleteMultipartUpload: DaysAfterInitiation = 3
  - On the bucket specified in AWS_STORAGE_BUCKET_NAME.

## 10D. VULNERABILITY — MultipartAbortAPIView Does Not Clean Up Thumbnails [LOW RISK]
- RISK: If an instructor initiates a thumbnail upload (ThumbnailInitiateAPIView),
  then aborts the video upload (MultipartAbortAPIView), the thumbnail S3 key
  may already exist but the Video row is deleted. The thumbnail becomes an orphan.
- FILE: core/views.py → MultipartAbortAPIView (line 229 — only deletes video row)
- FIX: Check for custom_thumbnail_key before deleting the video row and dispatch
  delete_s3_object.delay() if present.
- SEVERITY: LOW (small files, 2MB max)


# ============================================================================
# SECTION 11: PRODUCTION HARDENING CHECKLIST
# ============================================================================
# These are NOT current vulnerabilities but must be addressed before deployment:
#
# [x] Enforce HTTPS/TLS 1.2+ everywhere (Django, S3, Redis, PostgreSQL)
# [x] Add Sentry error tracking for production monitoring
# [ ] Switch to AWS Secrets Manager or HashiCorp Vault for credentials
# [ ] Enable PostgreSQL SSL connections (sslmode=require)
# [ ] Add Django security headers (HSTS, X-Content-Type-Options, CSP)
# [ ] Configure Gunicorn with --workers and --timeout for production WSGI
# [ ] Set up structured logging (JSON) with request IDs for traceability
# [ ] Rotate DATABASE_ENCRYPTION_KEY procedure (re-encrypt all AES keys)
# [ ] Set up database connection pooling (pgBouncer or Django CONN_MAX_AGE)
# [ ] Replace CORS_ALLOW_ALL_ORIGINS with explicit whitelist
# [ ] Replace ALLOWED_HOSTS='*' default with fail-closed empty string
# [ ] Generate production SECRET_KEY (replace django-insecure- prefix)
# [ ] Generate production INTERNAL_WEBHOOK_SECRET (replace placeholder)
# [ ] Configure Sentry traces_sample_rate for production (0.1, not 1.0)
# [ ] Add IAM s3:DeleteObject permission for Django's AWS role
# [ ] Add pagination to VideoListAPIView
# [ ] Create a restricted VideoUpdateSerializer for PATCH operations
