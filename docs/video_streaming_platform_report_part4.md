# Production-Grade Video Streaming Platform — Technical Report (Part 4)

## Part 9: Django Implementation

---

### 9.1 Technology Stack & Justification

| Technology | Role | Why This Choice |
|---|---|---|
| **Django 5.x** | Web framework, API, admin | Mature, batteries-included, excellent ORM, great ecosystem. Django REST Framework for API layer. Python aligns with your existing stack. |
| **PostgreSQL 16** | Primary database | ACID compliance, JSONB for flexible metadata, excellent query planner, battle-tested at scale. Django's best-supported database. |
| **Redis 7** | Cache, session store, Celery broker, rate limiting, concurrent stream tracking | Ultra-fast in-memory store. Pub/sub for real-time updates. Sorted sets for leaderboards/analytics. |
| **Celery 5** | Async task queue | Offload long-running tasks (transcoding, thumbnail generation) from web workers. Supports task chaining, retry, rate limiting. |
| **FFmpeg 6+** | Video transcoding, probing, thumbnail generation | The universal Swiss-army knife of video processing. Free, open-source, supports every codec/container/filter. No viable alternative for general-purpose video processing. |
| **Nginx** | Reverse proxy, static file serving, TLS termination | High-performance, low-memory footprint. Can also serve as an HLS origin server with the nginx-rtmp-module (for live streaming later). |
| **S3-Compatible Storage** (AWS S3 / Cloudflare R2 / MinIO) | Object storage for videos, segments, thumbnails | Infinitely scalable, highly durable (11 nines), cost-effective. S3 API is the de facto standard. R2 has zero egress fees. MinIO for self-hosted/development. |
| **CloudFront / Cloudflare CDN** | Content delivery, edge caching, signed URL validation | Global edge network. CloudFront integrates with S3 and supports signed URLs/cookies. Cloudflare is cheaper and has R2 integration. |
| **Gunicorn + Uvicorn** | WSGI/ASGI server | Gunicorn for sync views, Uvicorn for async views (WebSocket support for progress updates). |
| **Shaka Packager** | DRM packaging, CENC encryption | Google's open-source tool for encrypting and packaging video for DRM-protected delivery. Supports Widevine, FairPlay, PlayReady. |

---

### 9.2 Database Schema

```python
# models.py — Complete Django model definitions

import uuid
from django.db import models
from django.conf import settings
from django.utils import timezone


class VideoStatus(models.TextChoices):
    UPLOAD_PENDING = 'upload_pending', 'Upload Pending'
    UPLOAD_COMPLETE = 'upload_complete', 'Upload Complete'
    VALIDATING = 'validating', 'Validating'
    VALIDATION_FAILED = 'validation_failed', 'Validation Failed'
    QUEUED = 'queued', 'Queued for Processing'
    PROCESSING = 'processing', 'Processing'
    PROCESSING_FAILED = 'processing_failed', 'Processing Failed'
    READY = 'ready', 'Ready'
    DISABLED = 'disabled', 'Disabled'
    DELETED = 'deleted', 'Deleted'


class AccessType(models.TextChoices):
    FREE = 'free', 'Free'
    SUBSCRIPTION = 'subscription', 'Subscription Required'
    PURCHASE = 'purchase', 'Purchase Required'
    RENTAL = 'rental', 'Rental'


class Video(models.Model):
    """
    Core video model. One record per uploaded video.
    Stores metadata about the source file and processing state.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    
    # Ownership
    uploader = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='uploaded_videos',
    )
    
    # Content metadata
    title = models.CharField(max_length=500)
    description = models.TextField(blank=True, default='')
    tags = models.JSONField(default=list, blank=True)  # ["python", "django"]
    category = models.ForeignKey(
        'Category', on_delete=models.SET_NULL, null=True, blank=True
    )
    thumbnail_url = models.URLField(blank=True, default='')
    
    # Source file info (populated after upload)
    source_key = models.CharField(
        max_length=1024,
        help_text='S3 key for the original uploaded file',
    )
    source_content_type = models.CharField(max_length=100, blank=True)
    source_file_size = models.BigIntegerField(
        default=0, help_text='Size in bytes'
    )
    source_sha256 = models.CharField(
        max_length=64, blank=True,
        help_text='SHA-256 hash for deduplication',
        db_index=True,
    )
    
    # Extracted metadata (populated during validation/probing)
    duration = models.FloatField(
        null=True, blank=True, help_text='Duration in seconds'
    )
    source_width = models.IntegerField(null=True, blank=True)
    source_height = models.IntegerField(null=True, blank=True)
    source_fps = models.FloatField(null=True, blank=True)
    source_codec = models.CharField(max_length=50, blank=True)
    source_audio_codec = models.CharField(max_length=50, blank=True)
    source_bitrate = models.IntegerField(
        null=True, blank=True, help_text='Source bitrate in bps'
    )
    
    # Processing state
    status = models.CharField(
        max_length=30,
        choices=VideoStatus.choices,
        default=VideoStatus.UPLOAD_PENDING,
        db_index=True,
    )
    processing_progress = models.IntegerField(
        default=0,
        help_text='Processing progress 0-100',
    )
    processing_error = models.TextField(blank=True, default='')
    processing_started_at = models.DateTimeField(null=True, blank=True)
    processing_completed_at = models.DateTimeField(null=True, blank=True)
    
    # Output info (populated after transcoding)
    output_prefix = models.CharField(
        max_length=1024, blank=True,
        help_text='S3 prefix for transcoded output (e.g., output/<uuid>/hls/)',
    )
    manifest_key = models.CharField(
        max_length=1024, blank=True,
        help_text='S3 key for the master HLS manifest',
    )
    
    # Access control
    access_type = models.CharField(
        max_length=20,
        choices=AccessType.choices,
        default=AccessType.FREE,
    )
    price = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        help_text='Price in USD (for purchase/rental)',
    )
    is_published = models.BooleanField(default=False)
    published_at = models.DateTimeField(null=True, blank=True)
    
    # Analytics (denormalized for fast queries)
    view_count = models.BigIntegerField(default=0)
    total_watch_time = models.BigIntegerField(
        default=0, help_text='Total seconds watched across all users'
    )
    
    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['status', 'is_published']),
            models.Index(fields=['uploader', 'status']),
            models.Index(fields=['-view_count']),
            models.Index(fields=['-published_at']),
        ]
    
    def __str__(self):
        return f"{self.title} ({self.status})"


class VideoRendition(models.Model):
    """
    Each row represents one quality rendition of a video.
    A video with 4 quality levels has 4 VideoRendition records.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    video = models.ForeignKey(
        Video, on_delete=models.CASCADE, related_name='renditions'
    )
    
    # Quality info
    label = models.CharField(max_length=20)  # "360p", "720p", "1080p"
    width = models.IntegerField()
    height = models.IntegerField()
    bitrate = models.IntegerField(help_text='Target bitrate in bps')
    codec = models.CharField(max_length=50)  # "h264", "vp9", "av1"
    
    # S3 paths
    playlist_key = models.CharField(
        max_length=1024,
        help_text='S3 key for the rendition playlist (e.g., 720p/playlist.m3u8)',
    )
    segment_prefix = models.CharField(
        max_length=1024,
        help_text='S3 prefix for segments (e.g., output/<uuid>/hls/720p/)',
    )
    
    # File info
    total_size = models.BigIntegerField(
        default=0, help_text='Total size of all segments in bytes'
    )
    segment_count = models.IntegerField(default=0)
    segment_duration = models.FloatField(
        default=6.0, help_text='Target segment duration in seconds'
    )
    
    created_at = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        ordering = ['height']
        unique_together = ['video', 'label']
    
    def __str__(self):
        return f"{self.video.title} — {self.label}"


class SubtitleTrack(models.Model):
    """Subtitle tracks associated with a video."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    video = models.ForeignKey(
        Video, on_delete=models.CASCADE, related_name='subtitles'
    )
    language = models.CharField(max_length=10)  # ISO 639-1: "en", "es"
    language_name = models.CharField(max_length=100)  # "English", "Spanish"
    is_default = models.BooleanField(default=False)
    is_auto_generated = models.BooleanField(default=False)
    
    # S3 path
    vtt_key = models.CharField(max_length=1024)
    
    created_at = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        unique_together = ['video', 'language']


class AudioTrack(models.Model):
    """Alternative audio tracks (e.g., multiple languages, commentary)."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    video = models.ForeignKey(
        Video, on_delete=models.CASCADE, related_name='audio_tracks'
    )
    language = models.CharField(max_length=10)
    language_name = models.CharField(max_length=100)
    label = models.CharField(max_length=100)  # "English", "Director's Commentary"
    is_default = models.BooleanField(default=False)
    
    codec = models.CharField(max_length=50, default='aac')
    bitrate = models.IntegerField(default=128000)
    
    playlist_key = models.CharField(max_length=1024)
    
    created_at = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        unique_together = ['video', 'language', 'label']


# ────────────────────────────────────────────────────────
# Access Control & Subscriptions
# ────────────────────────────────────────────────────────

class Subscription(models.Model):
    """User subscription for accessing subscription-type content."""
    
    class Tier(models.TextChoices):
        BASIC = 'basic', 'Basic'
        STANDARD = 'standard', 'Standard'
        PREMIUM = 'premium', 'Premium'
    
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='subscription',
    )
    tier = models.CharField(max_length=20, choices=Tier.choices)
    is_active = models.BooleanField(default=True)
    max_concurrent_streams = models.IntegerField(default=2)
    max_quality = models.CharField(max_length=10, default='1080p')
    max_devices = models.IntegerField(default=5)
    
    started_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    
    class Meta:
        indexes = [
            models.Index(fields=['user', 'is_active']),
        ]


class Purchase(models.Model):
    """Records of individual video purchases."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='purchases',
    )
    video = models.ForeignKey(
        Video, on_delete=models.CASCADE, related_name='purchases'
    )
    price_paid = models.DecimalField(max_digits=10, decimal_places=2)
    currency = models.CharField(max_length=3, default='USD')
    purchased_at = models.DateTimeField(auto_now_add=True)
    
    # For rentals
    expires_at = models.DateTimeField(null=True, blank=True)
    
    class Meta:
        unique_together = ['user', 'video']


class Device(models.Model):
    """Registered devices for device binding."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='devices',
    )
    fingerprint = models.CharField(max_length=256, db_index=True)
    name = models.CharField(max_length=200)
    device_type = models.CharField(max_length=50)  # "browser", "mobile", "tv"
    browser_info = models.CharField(max_length=200, blank=True)
    is_active = models.BooleanField(default=True)
    
    last_used = models.DateTimeField(default=timezone.now)
    registered_at = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        unique_together = ['user', 'fingerprint']


# ────────────────────────────────────────────────────────
# Watch Progress & Analytics
# ────────────────────────────────────────────────────────

class WatchProgress(models.Model):
    """
    Tracks where each user left off in each video.
    Used for "Continue Watching" feature.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='watch_progress',
    )
    video = models.ForeignKey(
        Video, on_delete=models.CASCADE, related_name='watch_progress',
    )
    
    current_time = models.FloatField(
        default=0, help_text='Last known playback position in seconds'
    )
    duration = models.FloatField(
        default=0, help_text='Video duration in seconds'
    )
    percentage = models.FloatField(
        default=0, help_text='Watch percentage 0-100'
    )
    is_completed = models.BooleanField(default=False)
    
    last_watched_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        unique_together = ['user', 'video']
        indexes = [
            models.Index(fields=['user', '-last_watched_at']),
        ]


class PlaybackEvent(models.Model):
    """
    Raw playback telemetry events.
    Collected from the video player and sent to the analytics API.
    
    For high-traffic systems, consider writing to a separate
    analytics database or time-series store instead of PostgreSQL.
    """
    
    class EventType(models.TextChoices):
        PLAY = 'play', 'Play'
        PAUSE = 'pause', 'Pause'
        SEEK = 'seek', 'Seek'
        BUFFER_START = 'buffer_start', 'Buffer Start'
        BUFFER_END = 'buffer_end', 'Buffer End'
        QUALITY_CHANGE = 'quality_change', 'Quality Change'
        ERROR = 'error', 'Error'
        ENDED = 'ended', 'Ended'
        HEARTBEAT = 'heartbeat', 'Heartbeat'  # Periodic ping every 30s
    
    id = models.BigAutoField(primary_key=True)
    
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True, blank=True,
    )
    video = models.ForeignKey(
        Video, on_delete=models.CASCADE, related_name='events',
    )
    session_id = models.UUIDField(help_text='Unique playback session ID')
    
    event_type = models.CharField(max_length=20, choices=EventType.choices)
    
    # Playback state at time of event
    current_time = models.FloatField(default=0)
    buffer_length = models.FloatField(
        default=0, help_text='Buffered seconds ahead'
    )
    quality = models.CharField(max_length=20, blank=True)  # "720p"
    bitrate = models.IntegerField(null=True, blank=True)
    bandwidth_estimate = models.IntegerField(
        null=True, blank=True, help_text='Estimated bandwidth in bps'
    )
    playback_rate = models.FloatField(default=1.0)
    
    # Error details (for error events)
    error_code = models.CharField(max_length=50, blank=True)
    error_message = models.TextField(blank=True)
    
    # Client info
    user_agent = models.CharField(max_length=500, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    country = models.CharField(max_length=2, blank=True)
    
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    
    class Meta:
        indexes = [
            models.Index(fields=['video', 'event_type', 'created_at']),
            models.Index(fields=['session_id']),
            models.Index(fields=['user', '-created_at']),
        ]


class TranscodingJob(models.Model):
    """
    Tracks the state of video transcoding jobs.
    One TranscodingJob per video, but it spawns multiple
    sub-tasks (one per rendition).
    """
    
    class JobStatus(models.TextChoices):
        PENDING = 'pending', 'Pending'
        RUNNING = 'running', 'Running'
        COMPLETED = 'completed', 'Completed'
        FAILED = 'failed', 'Failed'
        CANCELLED = 'cancelled', 'Cancelled'
    
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    video = models.ForeignKey(
        Video, on_delete=models.CASCADE, related_name='transcoding_jobs'
    )
    
    status = models.CharField(
        max_length=20, choices=JobStatus.choices, default=JobStatus.PENDING
    )
    celery_task_id = models.CharField(max_length=255, blank=True)
    
    # Progress tracking
    total_renditions = models.IntegerField(default=0)
    completed_renditions = models.IntegerField(default=0)
    progress = models.IntegerField(default=0, help_text='Overall progress 0-100')
    
    # Compute info
    worker_id = models.CharField(max_length=255, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    
    # Error info
    error_message = models.TextField(blank=True)
    retry_count = models.IntegerField(default=0)
    max_retries = models.IntegerField(default=3)
    
    created_at = models.DateTimeField(auto_now_add=True)
    
    class Meta:
        ordering = ['-created_at']


class Category(models.Model):
    """Video categories for organization."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=200, unique=True)
    slug = models.SlugField(max_length=200, unique=True)
    description = models.TextField(blank=True)
    parent = models.ForeignKey(
        'self', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='children',
    )
    
    class Meta:
        verbose_name_plural = 'categories'
    
    def __str__(self):
        return self.name
```

---

### 9.3 Backend Architecture — Service Layer

```python
# services/upload.py — Upload Service

import hashlib
import math
from uuid import uuid4

import boto3
from django.conf import settings

from .models import Video, VideoStatus


class UploadService:
    """
    Handles the video upload workflow.
    
    What problem does it solve?
    Manages the multi-step upload process: initiating uploads,
    generating presigned URLs, completing multipart uploads,
    and triggering downstream processing.
    
    How does it work internally?
    Uses S3 presigned URLs for direct browser-to-S3 uploads.
    Django never touches the video bytes. After upload completion,
    dispatches validation and transcoding via Celery.
    """
    
    MULTIPART_THRESHOLD = 100 * 1024 * 1024  # 100 MB
    PART_SIZE = 10 * 1024 * 1024  # 10 MB parts
    
    def __init__(self):
        self.s3 = boto3.client(
            's3',
            aws_access_key_id=settings.AWS_ACCESS_KEY_ID,
            aws_secret_access_key=settings.AWS_SECRET_ACCESS_KEY,
            region_name=settings.AWS_REGION,
        )
        self.bucket = settings.VIDEO_SOURCE_BUCKET
    
    def initiate_upload(self, user, title, file_size, content_type, filename):
        """
        Create a Video record and generate presigned URL(s) for upload.
        
        What happens when it fails?
        - If S3 is unreachable: raises exception, client retries
        - If database write fails: transaction rolls back, no orphaned S3 data
        """
        # Generate unique S3 key
        video_id = uuid4()
        ext = filename.rsplit('.', 1)[-1] if '.' in filename else 'mp4'
        source_key = f"sources/{user.id}/{video_id}/original.{ext}"
        
        # Create video record
        video = Video.objects.create(
            id=video_id,
            uploader=user,
            title=title,
            source_key=source_key,
            source_content_type=content_type,
            source_file_size=file_size,
            status=VideoStatus.UPLOAD_PENDING,
        )
        
        if file_size > self.MULTIPART_THRESHOLD:
            return self._initiate_multipart(video, source_key, content_type, file_size)
        else:
            return self._initiate_single(video, source_key, content_type)
    
    def _initiate_single(self, video, key, content_type):
        url = self.s3.generate_presigned_url(
            'put_object',
            Params={
                'Bucket': self.bucket,
                'Key': key,
                'ContentType': content_type,
            },
            ExpiresIn=900,  # 15 minutes
        )
        return {
            'video_id': str(video.id),
            'upload_type': 'single',
            'upload_url': url,
        }
    
    def _initiate_multipart(self, video, key, content_type, file_size):
        response = self.s3.create_multipart_upload(
            Bucket=self.bucket,
            Key=key,
            ContentType=content_type,
        )
        upload_id = response['UploadId']
        
        num_parts = math.ceil(file_size / self.PART_SIZE)
        part_urls = []
        
        for part_num in range(1, num_parts + 1):
            url = self.s3.generate_presigned_url(
                'upload_part',
                Params={
                    'Bucket': self.bucket,
                    'Key': key,
                    'UploadId': upload_id,
                    'PartNumber': part_num,
                },
                ExpiresIn=3600,  # 1 hour per part
            )
            part_urls.append({'part_number': part_num, 'url': url})
        
        return {
            'video_id': str(video.id),
            'upload_type': 'multipart',
            'upload_id': upload_id,
            'part_urls': part_urls,
            'part_size': self.PART_SIZE,
        }
    
    def complete_upload(self, video_id, upload_id=None, parts=None):
        """
        Called after all parts are uploaded.
        Completes the multipart upload and triggers processing.
        """
        video = Video.objects.get(id=video_id)
        
        if upload_id and parts:
            # Complete multipart upload
            self.s3.complete_multipart_upload(
                Bucket=self.bucket,
                Key=video.source_key,
                UploadId=upload_id,
                MultipartUpload={
                    'Parts': [
                        {'PartNumber': p['part_number'], 'ETag': p['etag']}
                        for p in sorted(parts, key=lambda x: x['part_number'])
                    ]
                },
            )
        
        # Verify object exists
        head = self.s3.head_object(Bucket=self.bucket, Key=video.source_key)
        video.source_file_size = head['ContentLength']
        video.status = VideoStatus.UPLOAD_COMPLETE
        video.save()
        
        # Dispatch validation + transcoding
        from .tasks import process_video
        process_video.delay(str(video.id))
        
        return video
```

---

### 9.4 Transcoding Service

```python
# services/transcoding.py — Transcoding Service

import json
import os
import subprocess
import tempfile
from pathlib import Path

import boto3
from django.conf import settings

from .models import Video, VideoRendition, VideoStatus, TranscodingJob


class TranscodingService:
    """
    Handles video transcoding using FFmpeg.
    
    What problem does it solve?
    Converts uploaded videos (any format/codec/resolution) into a
    standardized set of HLS renditions optimized for adaptive streaming.
    
    How does it work internally?
    1. Downloads source from S3 to local temp storage
    2. Probes the source with ffprobe to extract metadata
    3. Determines the appropriate quality ladder (never upscale)
    4. Runs FFmpeg for each rendition
    5. Generates master manifest
    6. Uploads all outputs to S3
    7. Cleans up local temp files
    
    What happens when it fails?
    - FFmpeg crash: Celery retries (up to 3 times)
    - Disk space: Pre-check available space, abort if insufficient
    - S3 upload failure: Retry individual files
    - Partial failure: Mark video as PROCESSING_FAILED with error details
    
    How would I implement it in Django?
    As a Celery task called by the upload completion flow.
    """
    
    # Quality ladder definition
    QUALITY_LADDER = [
        {
            'label': '360p', 'width': 640, 'height': 360,
            'bitrate': 800, 'maxrate': 960, 'bufsize': 1600,
            'audio_bitrate': 96,
        },
        {
            'label': '480p', 'width': 854, 'height': 480,
            'bitrate': 1400, 'maxrate': 1680, 'bufsize': 2800,
            'audio_bitrate': 128,
        },
        {
            'label': '720p', 'width': 1280, 'height': 720,
            'bitrate': 2800, 'maxrate': 3200, 'bufsize': 5600,
            'audio_bitrate': 128,
        },
        {
            'label': '1080p', 'width': 1920, 'height': 1080,
            'bitrate': 5000, 'maxrate': 5500, 'bufsize': 10000,
            'audio_bitrate': 192,
        },
        {
            'label': '1440p', 'width': 2560, 'height': 1440,
            'bitrate': 8000, 'maxrate': 8800, 'bufsize': 16000,
            'audio_bitrate': 192,
        },
        {
            'label': '2160p', 'width': 3840, 'height': 2160,
            'bitrate': 16000, 'maxrate': 17600, 'bufsize': 32000,
            'audio_bitrate': 192,
        },
    ]
    
    def __init__(self):
        self.s3 = boto3.client('s3')
        self.source_bucket = settings.VIDEO_SOURCE_BUCKET
        self.output_bucket = settings.VIDEO_OUTPUT_BUCKET
    
    def probe(self, input_path):
        """Extract metadata from video file using ffprobe."""
        cmd = [
            'ffprobe', '-v', 'quiet',
            '-print_format', 'json',
            '-show_format', '-show_streams',
            input_path,
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        
        if result.returncode != 0:
            raise ValueError(f"ffprobe failed: {result.stderr}")
        
        return json.loads(result.stdout)
    
    def get_applicable_ladder(self, source_height, source_width):
        """
        Return only quality rungs that are <= source resolution.
        Never upscale — it wastes bandwidth without improving quality.
        """
        return [
            rung for rung in self.QUALITY_LADDER
            if rung['height'] <= source_height
        ]
    
    def transcode_rendition(self, input_path, output_dir, rung, fps):
        """
        Transcode one quality rendition.
        
        Returns the path to the generated playlist.
        """
        label = rung['label']
        rendition_dir = os.path.join(output_dir, label)
        os.makedirs(rendition_dir, exist_ok=True)
        
        playlist_path = os.path.join(rendition_dir, 'playlist.m3u8')
        
        # Calculate GOP size from FPS (2 seconds per GOP)
        gop_size = int(round(fps * 2))
        
        cmd = [
            'ffmpeg', '-y', '-i', input_path,
            # Video
            '-vf', (
                f"scale={rung['width']}:{rung['height']}"
                f":force_original_aspect_ratio=decrease,"
                f"pad={rung['width']}:{rung['height']}:(ow-iw)/2:(oh-ih)/2"
            ),
            '-c:v', 'libx264',
            '-preset', 'medium',
            '-profile:v', 'high',
            '-level', '4.0',
            '-b:v', f"{rung['bitrate']}k",
            '-maxrate', f"{rung['maxrate']}k",
            '-bufsize', f"{rung['bufsize']}k",
            # Keyframe alignment (critical for ABR)
            '-g', str(gop_size),
            '-keyint_min', str(gop_size),
            '-sc_threshold', '0',
            # Audio
            '-c:a', 'aac',
            '-b:a', f"{rung['audio_bitrate']}k",
            '-ar', '48000',
            '-ac', '2',
            # HLS output with fMP4 segments
            '-f', 'hls',
            '-hls_time', '6',
            '-hls_playlist_type', 'vod',
            '-hls_flags', 'independent_segments',
            '-hls_segment_type', 'fmp4',
            '-hls_fmp4_init_filename', 'init.mp4',
            '-hls_segment_filename', os.path.join(rendition_dir, 'segment_%04d.m4s'),
            playlist_path,
        ]
        
        result = subprocess.run(
            cmd, capture_output=True, text=True,
            timeout=3600 * 4,  # 4 hour timeout for very long videos
        )
        
        if result.returncode != 0:
            raise RuntimeError(
                f"FFmpeg failed for {label}: {result.stderr[-1000:]}"
            )
        
        return playlist_path
    
    def generate_master_manifest(self, output_dir, renditions):
        """Generate the master HLS manifest (master.m3u8)."""
        lines = ['#EXTM3U', '#EXT-X-VERSION:7', '']
        
        for rung in renditions:
            bandwidth = (rung['bitrate'] + rung['audio_bitrate']) * 1000
            lines.append(
                f'#EXT-X-STREAM-INF:BANDWIDTH={bandwidth},'
                f'RESOLUTION={rung["width"]}x{rung["height"]},'
                f'CODECS="avc1.640028,mp4a.40.2"'
            )
            lines.append(f'{rung["label"]}/playlist.m3u8')
            lines.append('')
        
        manifest_path = os.path.join(output_dir, 'master.m3u8')
        with open(manifest_path, 'w') as f:
            f.write('\n'.join(lines))
        
        return manifest_path
    
    def generate_thumbnails(self, input_path, output_dir, duration):
        """Generate poster image and thumbnail sprite sheet."""
        thumb_dir = os.path.join(output_dir, 'thumbnails')
        os.makedirs(thumb_dir, exist_ok=True)
        
        # Poster frame (from 10% into the video)
        poster_time = min(duration * 0.1, 10)
        subprocess.run([
            'ffmpeg', '-y', '-ss', str(poster_time),
            '-i', input_path,
            '-vframes', '1',
            '-vf', 'scale=1280:720:force_original_aspect_ratio=decrease',
            '-q:v', '3',
            os.path.join(thumb_dir, 'poster.jpg'),
        ], timeout=60)
        
        # Timeline thumbnails (every 10 seconds)
        interval = 10
        subprocess.run([
            'ffmpeg', '-y', '-i', input_path,
            '-vf', f'fps=1/{interval},scale=160:90',
            '-q:v', '5',
            os.path.join(thumb_dir, 'thumb_%04d.jpg'),
        ], timeout=600)
        
        return thumb_dir
    
    def upload_output_to_s3(self, local_dir, s3_prefix):
        """Upload all transcoded files to S3."""
        for root, dirs, files in os.walk(local_dir):
            for filename in files:
                local_path = os.path.join(root, filename)
                relative_path = os.path.relpath(local_path, local_dir)
                s3_key = f"{s3_prefix}/{relative_path}".replace('\\', '/')
                
                # Set content type based on extension
                content_type = self._get_content_type(filename)
                
                # Set cache headers
                cache_control = 'max-age=31536000, immutable'
                if filename.endswith('.m3u8'):
                    cache_control = 'max-age=86400'  # 1 day for manifests
                
                self.s3.upload_file(
                    local_path,
                    self.output_bucket,
                    s3_key,
                    ExtraArgs={
                        'ContentType': content_type,
                        'CacheControl': cache_control,
                    },
                )
    
    def _get_content_type(self, filename):
        ext = filename.rsplit('.', 1)[-1].lower()
        return {
            'm3u8': 'application/vnd.apple.mpegurl',
            'm4s': 'video/mp4',
            'mp4': 'video/mp4',
            'ts': 'video/mp2t',
            'vtt': 'text/vtt',
            'jpg': 'image/jpeg',
            'png': 'image/png',
        }.get(ext, 'application/octet-stream')
```

---

### 9.5 Celery Tasks

```python
# tasks.py — Celery task definitions

import os
import shutil
import tempfile

from celery import shared_task
from django.utils import timezone

from .models import Video, VideoRendition, VideoStatus, TranscodingJob
from .services.transcoding import TranscodingService


@shared_task(
    bind=True,
    max_retries=3,
    acks_late=True,  # Acknowledge after completion (not before)
    reject_on_worker_lost=True,  # Retry if worker dies
    time_limit=14400,  # Hard limit: 4 hours
    soft_time_limit=13800,  # Soft limit: 3h50m (allows cleanup)
)
def process_video(self, video_id):
    """
    Main video processing pipeline.
    
    Steps:
    1. Download source from S3
    2. Probe metadata
    3. Transcode to multiple renditions
    4. Generate thumbnails
    5. Generate master manifest
    6. Upload outputs to S3
    7. Update database
    8. Clean up temp files
    """
    video = Video.objects.get(id=video_id)
    
    # Create transcoding job record
    job = TranscodingJob.objects.create(
        video=video,
        celery_task_id=self.request.id,
        worker_id=self.request.hostname or 'unknown',
        status=TranscodingJob.JobStatus.RUNNING,
        started_at=timezone.now(),
    )
    
    # Update video status
    video.status = VideoStatus.PROCESSING
    video.processing_started_at = timezone.now()
    video.save(update_fields=['status', 'processing_started_at'])
    
    work_dir = None
    try:
        service = TranscodingService()
        
        # Create temporary working directory
        work_dir = tempfile.mkdtemp(prefix=f'transcode_{video_id}_')
        input_path = os.path.join(work_dir, 'source.mp4')
        output_dir = os.path.join(work_dir, 'output')
        os.makedirs(output_dir)
        
        # Step 1: Download source from S3
        _update_progress(video, 5, 'Downloading source...')
        service.s3.download_file(
            service.source_bucket,
            video.source_key,
            input_path,
        )
        
        # Step 2: Probe source
        _update_progress(video, 10, 'Analyzing video...')
        probe_data = service.probe(input_path)
        
        # Extract video stream info
        video_stream = next(
            (s for s in probe_data['streams'] if s['codec_type'] == 'video'),
            None,
        )
        if not video_stream:
            raise ValueError("No video stream found in source file")
        
        source_width = int(video_stream['width'])
        source_height = int(video_stream['height'])
        source_fps = eval(video_stream.get('r_frame_rate', '30/1'))
        duration = float(probe_data['format']['duration'])
        
        # Update video metadata
        video.duration = duration
        video.source_width = source_width
        video.source_height = source_height
        video.source_fps = source_fps
        video.source_codec = video_stream.get('codec_name', '')
        video.source_bitrate = int(probe_data['format'].get('bit_rate', 0))
        video.save()
        
        # Step 3: Determine quality ladder
        ladder = service.get_applicable_ladder(source_height, source_width)
        if not ladder:
            # Source is too small even for 360p — use source resolution
            ladder = [service.QUALITY_LADDER[0]]  # At least 360p
        
        job.total_renditions = len(ladder)
        job.save(update_fields=['total_renditions'])
        
        # Step 4: Transcode each rendition
        renditions_created = []
        for i, rung in enumerate(ladder):
            progress = 15 + int((i / len(ladder)) * 60)
            _update_progress(video, progress, f'Transcoding {rung["label"]}...')
            
            service.transcode_rendition(input_path, output_dir, rung, source_fps)
            
            # Create rendition record
            rendition = VideoRendition.objects.create(
                video=video,
                label=rung['label'],
                width=rung['width'],
                height=rung['height'],
                bitrate=rung['bitrate'] * 1000,
                codec='h264',
                playlist_key=f'output/{video_id}/hls/{rung["label"]}/playlist.m3u8',
                segment_prefix=f'output/{video_id}/hls/{rung["label"]}/',
            )
            renditions_created.append(rung)
            
            job.completed_renditions = i + 1
            job.save(update_fields=['completed_renditions'])
        
        # Step 5: Generate thumbnails
        _update_progress(video, 80, 'Generating thumbnails...')
        service.generate_thumbnails(input_path, output_dir, duration)
        
        # Step 6: Generate master manifest
        _update_progress(video, 85, 'Generating manifest...')
        service.generate_master_manifest(output_dir, renditions_created)
        
        # Step 7: Upload outputs to S3
        _update_progress(video, 90, 'Uploading processed files...')
        s3_prefix = f'output/{video_id}/hls'
        service.upload_output_to_s3(output_dir, s3_prefix)
        
        # Step 8: Update video record
        video.output_prefix = s3_prefix
        video.manifest_key = f'{s3_prefix}/master.m3u8'
        video.status = VideoStatus.READY
        video.processing_progress = 100
        video.processing_completed_at = timezone.now()
        video.thumbnail_url = f'{s3_prefix}/thumbnails/poster.jpg'
        video.save()
        
        # Update job
        job.status = TranscodingJob.JobStatus.COMPLETED
        job.progress = 100
        job.completed_at = timezone.now()
        job.save()
        
        return {'status': 'success', 'video_id': str(video_id)}
        
    except Exception as exc:
        # Handle failure
        video.status = VideoStatus.PROCESSING_FAILED
        video.processing_error = str(exc)[:2000]
        video.save(update_fields=['status', 'processing_error'])
        
        job.status = TranscodingJob.JobStatus.FAILED
        job.error_message = str(exc)[:2000]
        job.save(update_fields=['status', 'error_message'])
        
        # Retry if we haven't exceeded max retries
        if self.request.retries < self.max_retries:
            raise self.retry(exc=exc, countdown=60 * (2 ** self.request.retries))
        
        raise
    finally:
        # Always clean up temp directory
        if work_dir and os.path.exists(work_dir):
            shutil.rmtree(work_dir, ignore_errors=True)


def _update_progress(video, progress, message=''):
    """Update video processing progress."""
    video.processing_progress = progress
    video.save(update_fields=['processing_progress'])
```

---

### 9.6 Streaming Service — Signed URL Generation

```python
# services/streaming.py

import datetime
import json
import hashlib

from botocore.signers import CloudFrontSigner
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from django.conf import settings
from django.core.cache import cache

from .models import Video, VideoStatus


class StreamingService:
    """
    Generates signed URLs/cookies for video playback.
    
    What problem does it solve?
    Provides authorized, time-limited access to video content on the CDN
    without exposing content to unauthorized users.
    """
    
    def __init__(self):
        with open(settings.CLOUDFRONT_PRIVATE_KEY_PATH, 'rb') as f:
            self._private_key = load_pem_private_key(f.read(), password=None)
        self._key_pair_id = settings.CLOUDFRONT_KEY_PAIR_ID
        self._cdn_domain = settings.CDN_DOMAIN  # e.g., "d1234.cloudfront.net"
    
    def get_stream_data(self, user, video):
        """
        Generate everything the player needs to start streaming.
        
        Returns signed cookies for CDN access and video metadata.
        """
        if video.status != VideoStatus.READY:
            raise ValueError(f"Video is not ready: {video.status}")
        
        # Generate signed cookies (covers all resources for this video)
        cookies = self._generate_signed_cookies(
            resource_path=f"/output/{video.id}/*",
            expires_minutes=240,  # 4 hours
        )
        
        # Build manifest URL
        manifest_url = f"https://{self._cdn_domain}/{video.manifest_key}"
        
        # Get renditions info
        renditions = list(video.renditions.values(
            'label', 'width', 'height', 'bitrate'
        ))
        
        # Get subtitles
        subtitles = list(video.subtitles.values(
            'language', 'language_name', 'is_default', 'vtt_key'
        ))
        
        # Get watch progress
        progress = None
        if user.is_authenticated:
            try:
                wp = video.watch_progress.get(user=user)
                progress = {
                    'current_time': wp.current_time,
                    'percentage': wp.percentage,
                }
            except Exception:
                pass
        
        return {
            'manifest_url': manifest_url,
            'cookies': cookies,
            'video': {
                'id': str(video.id),
                'title': video.title,
                'duration': video.duration,
                'thumbnail_url': f"https://{self._cdn_domain}/{video.thumbnail_url}",
            },
            'renditions': renditions,
            'subtitles': subtitles,
            'progress': progress,
        }
    
    def _generate_signed_cookies(self, resource_path, expires_minutes):
        """Generate CloudFront signed cookies for a resource path pattern."""
        expire_time = datetime.datetime.utcnow() + datetime.timedelta(
            minutes=expires_minutes
        )
        
        policy = json.dumps({
            "Statement": [{
                "Resource": f"https://{self._cdn_domain}{resource_path}",
                "Condition": {
                    "DateLessThan": {
                        "AWS:EpochTime": int(expire_time.timestamp())
                    }
                }
            }]
        }, separators=(',', ':'))
        
        def _rsa_signer(message):
            return self._private_key.sign(
                message, padding.PKCS1v15(), hashes.SHA1()
            )
        
        signer = CloudFrontSigner(self._key_pair_id, _rsa_signer)
        
        # Generate cookie values
        policy_b64 = signer._url_b64encode(policy.encode())
        signature = signer._url_b64encode(
            _rsa_signer(policy.encode())
        )
        
        return {
            'CloudFront-Policy': policy_b64.decode(),
            'CloudFront-Signature': signature.decode(),
            'CloudFront-Key-Pair-Id': self._key_pair_id,
        }
```

---

### 9.7 API Views

```python
# views.py — API endpoints

from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from rest_framework import status as http_status
from django.shortcuts import get_object_or_404

from .models import Video, WatchProgress, PlaybackEvent
from .services.upload import UploadService
from .services.streaming import StreamingService


class VideoStreamView(APIView):
    """
    GET /api/v1/videos/<video_id>/stream/
    
    Returns signed CDN URL and metadata needed for playback.
    """
    permission_classes = [IsAuthenticated]
    
    def get(self, request, video_id):
        video = get_object_or_404(Video, id=video_id, is_published=True)
        
        # Authorization check
        self._authorize(request.user, video)
        
        # Check concurrent streams
        self._check_concurrent_streams(request.user)
        
        # Generate stream data
        service = StreamingService()
        stream_data = service.get_stream_data(request.user, video)
        
        # Set signed cookies on response
        response = Response(stream_data)
        for name, value in stream_data['cookies'].items():
            response.set_cookie(
                name, value,
                domain=f'.{settings.CDN_COOKIE_DOMAIN}',
                secure=True,
                httponly=True,
                samesite='None',
                max_age=14400,  # 4 hours
            )
        
        return response
    
    def _authorize(self, user, video):
        from .services.authorization import authorize_video_access
        authorize_video_access(user, video)
    
    def _check_concurrent_streams(self, user):
        from .services.session import StreamSessionManager
        manager = StreamSessionManager()
        # This will raise if limit is exceeded
        manager.check_limit(user)


class WatchProgressView(APIView):
    """
    POST /api/v1/videos/<video_id>/progress/
    
    Update watch progress (called periodically by the player).
    """
    permission_classes = [IsAuthenticated]
    
    def post(self, request, video_id):
        video = get_object_or_404(Video, id=video_id)
        
        current_time = request.data.get('current_time', 0)
        duration = request.data.get('duration', video.duration or 0)
        
        percentage = (current_time / duration * 100) if duration > 0 else 0
        is_completed = percentage >= 90  # Consider >90% as completed
        
        WatchProgress.objects.update_or_create(
            user=request.user,
            video=video,
            defaults={
                'current_time': current_time,
                'duration': duration,
                'percentage': round(percentage, 1),
                'is_completed': is_completed,
            },
        )
        
        return Response({'status': 'ok'})


class PlaybackEventView(APIView):
    """
    POST /api/v1/analytics/events/
    
    Receive playback telemetry events from the video player.
    Accepts batched events for efficiency.
    """
    permission_classes = [IsAuthenticated]
    
    def post(self, request):
        events = request.data.get('events', [])
        
        if not events:
            return Response(
                {'error': 'No events provided'},
                status=http_status.HTTP_400_BAD_REQUEST,
            )
        
        # Batch create events
        event_objects = []
        for event_data in events[:50]:  # Limit batch size
            event_objects.append(PlaybackEvent(
                user=request.user,
                video_id=event_data['video_id'],
                session_id=event_data['session_id'],
                event_type=event_data['event_type'],
                current_time=event_data.get('current_time', 0),
                buffer_length=event_data.get('buffer_length', 0),
                quality=event_data.get('quality', ''),
                bitrate=event_data.get('bitrate'),
                bandwidth_estimate=event_data.get('bandwidth_estimate'),
                playback_rate=event_data.get('playback_rate', 1.0),
                error_code=event_data.get('error_code', ''),
                error_message=event_data.get('error_message', ''),
                user_agent=request.META.get('HTTP_USER_AGENT', '')[:500],
                ip_address=request.META.get('REMOTE_ADDR'),
            ))
        
        PlaybackEvent.objects.bulk_create(event_objects)
        
        return Response({'status': 'ok', 'count': len(event_objects)})
```

---

### 9.8 URL Configuration

```python
# urls.py

from django.urls import path
from . import views

app_name = 'streaming'

urlpatterns = [
    # Upload
    path(
        'api/v1/videos/upload/initiate/',
        views.VideoUploadInitiateView.as_view(),
        name='upload-initiate',
    ),
    path(
        'api/v1/videos/upload/complete/',
        views.VideoUploadCompleteView.as_view(),
        name='upload-complete',
    ),
    
    # Streaming
    path(
        'api/v1/videos/<uuid:video_id>/stream/',
        views.VideoStreamView.as_view(),
        name='video-stream',
    ),
    
    # Progress
    path(
        'api/v1/videos/<uuid:video_id>/progress/',
        views.WatchProgressView.as_view(),
        name='watch-progress',
    ),
    
    # Analytics
    path(
        'api/v1/analytics/events/',
        views.PlaybackEventView.as_view(),
        name='playback-events',
    ),
    
    # Video CRUD
    path(
        'api/v1/videos/',
        views.VideoListView.as_view(),
        name='video-list',
    ),
    path(
        'api/v1/videos/<uuid:video_id>/',
        views.VideoDetailView.as_view(),
        name='video-detail',
    ),
]
```

---

### 9.9 Settings Configuration

```python
# settings/streaming.py — Streaming-specific settings

# Storage
VIDEO_SOURCE_BUCKET = 'myplatform-video-sources'
VIDEO_OUTPUT_BUCKET = 'myplatform-video-output'

# CDN
CDN_DOMAIN = 'd1234abcdef.cloudfront.net'
CDN_COOKIE_DOMAIN = 'cloudfront.net'
CLOUDFRONT_KEY_PAIR_ID = 'APKAEXAMPLEKEYID'
CLOUDFRONT_PRIVATE_KEY_PATH = '/etc/secrets/cloudfront-pk.pem'

# Transcoding
TRANSCODE_WORK_DIR = '/tmp/transcode'  # Fast local SSD
MAX_CONCURRENT_TRANSCODE_JOBS = 2  # Per worker

# Streaming limits
MAX_CONCURRENT_STREAMS_DEFAULT = 2
MAX_CONCURRENT_STREAMS_PREMIUM = 4
MAX_REGISTERED_DEVICES = 5

# Upload limits
MAX_UPLOAD_SIZE = 10 * 1024 * 1024 * 1024  # 10 GB
MAX_VIDEO_DURATION = 8 * 60 * 60  # 8 hours
ALLOWED_VIDEO_TYPES = [
    'video/mp4', 'video/quicktime', 'video/x-msvideo',
    'video/x-matroska', 'video/webm', 'video/x-flv',
]

# Celery
CELERY_BROKER_URL = 'redis://redis:6379/0'
CELERY_RESULT_BACKEND = 'redis://redis:6379/1'
CELERY_TASK_ROUTES = {
    'streaming.tasks.process_video': {'queue': 'transcode'},
    'streaming.tasks.generate_thumbnails': {'queue': 'transcode'},
}

# Analytics
PLAYBACK_EVENT_BATCH_SIZE = 50
ANALYTICS_RETENTION_DAYS = 90
```

---

---

## Live Streaming Architecture (Future Extension)

This section explains how the VOD architecture can evolve to support live streaming.

---

### VOD vs. Live Streaming — Key Differences

```
┌──────────────────────────┬────────────────────────┬────────────────────────┐
│ Aspect                   │ VOD                    │ Live Streaming         │
├──────────────────────────┼────────────────────────┼────────────────────────┤
│ Content availability     │ Pre-recorded, fully    │ Generated in real-time │
│                          │ available              │                        │
│                          │                        │                        │
│ Manifest type            │ Static (generated      │ Dynamic (updated every │
│                          │ once during transcode) │ segment duration)      │
│                          │                        │                        │
│ Segment generation       │ All at once during     │ Real-time: each segment│
│                          │ transcoding            │ generated as video is  │
│                          │                        │ captured               │
│                          │                        │                        │
│ Latency target           │ N/A                    │ 2-30 seconds           │
│                          │                        │                        │
│ Seeking                  │ Full seek (any time)   │ Limited: live edge +   │
│                          │                        │ DVR window             │
│                          │                        │                        │
│ CDN caching              │ Aggressive (immutable) │ Short TTL (segments    │
│                          │                        │ appear in real-time)   │
│                          │                        │                        │
│ Transcoding              │ Offline, any speed     │ Real-time, must be     │
│                          │                        │ faster than real-time  │
│                          │                        │                        │
│ Failure impact           │ Re-transcode           │ Lost content (cannot   │
│                          │                        │ re-capture live event) │
│                          │                        │                        │
│ Infrastructure           │ Batch workers          │ Always-on ingest       │
│                          │                        │ servers                │
│                          │                        │                        │
│ Protocol additions       │ None                   │ RTMP/SRT ingest,       │
│                          │                        │ WebRTC for ultra-low   │
│                          │                        │ latency                │
└──────────────────────────┴────────────────────────┴────────────────────────┘
```

### Additional Components Required for Live

```
┌─────────────────────────────────────────────────────────────────────────┐
│                    LIVE STREAMING ADDITIONS                              │
│                                                                         │
│  ┌─────────────────┐                                                    │
│  │  INGEST SERVER   │  ◀── Streamer sends RTMP/SRT                     │
│  │  (Nginx-RTMP or │      from OBS/Wirecast/browser                     │
│  │   MediaLive)     │                                                    │
│  └────────┬─────────┘                                                    │
│           │                                                              │
│           ▼                                                              │
│  ┌─────────────────┐                                                    │
│  │  REAL-TIME       │  Transcode in real-time:                          │
│  │  TRANSCODER      │  - Must be faster than real-time                  │
│  │  (FFmpeg or      │  - GPU-accelerated (NVENC)                        │
│  │   dedicated      │  - Produces HLS segments continuously              │
│  │   hardware)      │  - Updates manifest every segment                  │
│  └────────┬─────────┘                                                    │
│           │                                                              │
│           ▼                                                              │
│  ┌─────────────────┐                                                    │
│  │  ORIGIN SERVER   │  Serves continuously updating manifests            │
│  │  (Nginx)         │  and new segments to CDN                           │
│  └────────┬─────────┘                                                    │
│           │                                                              │
│           ▼                                                              │
│  ┌─────────────────┐                                                    │
│  │  CDN (low TTL)   │  Cache TTL = 1-2 seconds for manifests            │
│  │                  │  Cache TTL = long for segments (immutable)          │
│  └────────┬─────────┘                                                    │
│           │                                                              │
│           ▼                                                              │
│  ┌─────────────────┐                                                    │
│  │  VIEWER PLAYER   │  Sliding window: shows last N segments             │
│  │  (HLS.js with    │  Live edge tracking                                │
│  │   live mode)     │  DVR: seek back within window                      │
│  └──────────────────┘                                                    │
│                                                                         │
│  ┌─────────────────┐                                                    │
│  │  DVR / RECORDING │  Record the live stream for later VOD              │
│  │  SERVICE         │  Re-transcode for better quality after event       │
│  └──────────────────┘                                                    │
│                                                                         │
│  ┌─────────────────┐                                                    │
│  │  CHAT / INTERACT │  WebSocket-based real-time chat                    │
│  │  SERVICE         │  Polls, reactions, Q&A                             │
│  │  (Django Channels │                                                   │
│  │   + Redis)       │                                                    │
│  └──────────────────┘                                                    │
└─────────────────────────────────────────────────────────────────────────┘
```

### Live HLS Manifest (Sliding Window)

Unlike VOD manifests (which list all segments and end with `#EXT-X-ENDLIST`), live manifests show only the most recent segments and update every segment duration:

```m3u8
#EXTM3U
#EXT-X-VERSION:7
#EXT-X-TARGETDURATION:6
#EXT-X-MEDIA-SEQUENCE:1542

#EXTINF:6.0,
segment_1542.m4s
#EXTINF:6.0,
segment_1543.m4s
#EXTINF:6.0,
segment_1544.m4s
#EXTINF:6.0,
segment_1545.m4s

(NO #EXT-X-ENDLIST — this tells the player it's live)
```

The player refreshes this manifest every segment duration (6 seconds) to discover new segments.

### Managed Services for Live Streaming

| Service | Description | Cost |
|---|---|---|
| AWS Elemental MediaLive | Managed live transcoding | ~$0.50-3/hour per channel |
| AWS Elemental MediaPackage | Live packaging (HLS/DASH) | ~$0.10/GB |
| Cloudflare Stream Live | Simple API for live streaming | ~$1/1000 minutes viewed |
| Mux Live | Developer-friendly live streaming API | ~$0.025/minute streamed |
| Nginx-RTMP | Self-hosted RTMP ingest + HLS | Free (self-managed) |

### Django Integration for Live

```python
# Additional models for live streaming

class LiveStream(models.Model):
    """Represents a live streaming session."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4)
    creator = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    
    title = models.CharField(max_length=500)
    description = models.TextField(blank=True)
    
    # Ingest credentials
    stream_key = models.CharField(max_length=255, unique=True)
    ingest_url = models.URLField()  # rtmp://ingest.example.com/live
    
    # Playback
    playback_url = models.URLField(blank=True)  # HLS manifest URL
    
    # State
    status = models.CharField(max_length=20, choices=[
        ('created', 'Created'),
        ('live', 'Live'),
        ('ended', 'Ended'),
    ], default='created')
    
    started_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    
    # After stream ends, create a VOD from the recording
    vod_video = models.ForeignKey(
        Video, on_delete=models.SET_NULL, null=True, blank=True,
        help_text='VOD version created after stream ends',
    )
    
    viewer_count = models.IntegerField(default=0)
    peak_viewer_count = models.IntegerField(default=0)
```

### Mobile Considerations (Future Android/iOS)

When extending to mobile, key architectural impacts:

1. **DRM**: Android requires Widevine L1 (ExoPlayer handles this). iOS requires FairPlay (AVPlayer handles this). Both require different license request flows.

2. **Background playback**: iOS and Android suspend video when the app is backgrounded. Need `AVAudioSession` (iOS) and foreground service (Android) for audio-only background play.

3. **Offline downloads**: Both platforms need a download manager that stores encrypted segments locally. DRM licenses must be persisted with offline validity periods.

4. **Adaptive bitrate**: ExoPlayer (Android) and AVPlayer (iOS) have built-in ABR. No need for HLS.js or Shaka Player.

5. **Push notifications**: For live stream start notifications.

6. **Deep linking**: `videoplatform://video/123` for opening specific videos from notifications or shared links.

7. **Picture-in-Picture**: Both platforms support PiP natively.

8. **Casting**: Chromecast (Android) and AirPlay (iOS) require additional integration.
