# Production-Grade Video Streaming Platform — Technical Report

## Part 1: End-to-End Architecture

---

### 1.1 System Overview

A production video streaming platform is composed of several interconnected subsystems. Before diving into each, here is the high-level architecture:

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                           CLIENT LAYER                                      │
│  ┌──────────┐  ┌──────────┐  ┌──────────────┐  ┌───────────────────────┐   │
│  │  Upload   │  │  Video   │  │  Auth/Session │  │  Analytics Beacon    │   │
│  │  Client   │  │  Player  │  │  Manager      │  │  (telemetry sender)  │   │
│  └────┬─────┘  └────┬─────┘  └──────┬───────┘  └──────────┬────────────┘   │
│       │              │               │                      │               │
└───────┼──────────────┼───────────────┼──────────────────────┼───────────────┘
        │              │               │                      │
        ▼              ▼               ▼                      ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│                         EDGE / CDN LAYER                                    │
│  ┌────────────────────────────────────────────────────────────────────┐     │
│  │  CDN (CloudFront / Cloudflare / Akamai / Fastly)                  │     │
│  │  - Caches video segments at edge PoPs                             │     │
│  │  - Validates signed URLs / signed cookies                         │     │
│  │  - Terminates TLS                                                 │     │
│  │  - Geographic routing                                             │     │
│  └────────────────────────────────────────────────────────────────────┘     │
└─────────────────────────────────────────────────────────────────────────────┘
        │              │               │                      │
        ▼              ▼               ▼                      ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│                      APPLICATION LAYER (Django)                             │
│                                                                             │
│  ┌──────────┐  ┌──────────────┐  ┌────────────┐  ┌──────────────────┐      │
│  │  Upload   │  │  Streaming   │  │   Auth     │  │   Analytics      │      │
│  │  API      │  │  API         │  │   Service  │  │   Ingestion API  │      │
│  └────┬─────┘  └──────┬───────┘  └─────┬──────┘  └────────┬─────────┘      │
│       │               │                │                   │                │
│  ┌────┴───────────────┴────────────────┴───────────────────┴──────────┐     │
│  │                    Django ORM / PostgreSQL                          │     │
│  └────────────────────────────────────────────────────────────────────┘     │
└─────────────────────────────────────────────────────────────────────────────┘
        │                                                     │
        ▼                                                     ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│                    PROCESSING LAYER (Async Workers)                         │
│                                                                             │
│  ┌──────────────────┐  ┌─────────────────┐  ┌────────────────────────┐     │
│  │  Celery Workers   │  │  FFmpeg          │  │  DRM Packaging         │     │
│  │  (task queue)     │  │  Transcoder      │  │  (Shaka Packager)      │     │
│  └────────┬─────────┘  └────────┬─────────┘  └──────────┬────────────┘     │
│           │                     │                        │                  │
│  ┌────────┴─────────────────────┴────────────────────────┴──────────────┐   │
│  │                   Redis (Broker + Result Backend + Cache)             │   │
│  └──────────────────────────────────────────────────────────────────────┘   │
└─────────────────────────────────────────────────────────────────────────────┘
        │
        ▼
┌─────────────────────────────────────────────────────────────────────────────┐
│                        STORAGE LAYER                                        │
│                                                                             │
│  ┌──────────────────┐  ┌─────────────────┐  ┌────────────────────────┐     │
│  │  Object Storage   │  │  PostgreSQL      │  │  Logging / Metrics    │     │
│  │  (S3/MinIO/R2)   │  │  (metadata DB)   │  │  (ELK / Prometheus)   │     │
│  │                   │  │                  │  │                       │     │
│  │  - Source videos  │  │  - Video records │  │  - Playback events    │     │
│  │  - HLS segments   │  │  - User data     │  │  - Error logs         │     │
│  │  - Thumbnails     │  │  - Permissions   │  │  - CDN logs           │     │
│  │  - Subtitles      │  │  - Analytics     │  │  - Transcoding logs   │     │
│  └──────────────────┘  └─────────────────┘  └────────────────────────┘     │
└─────────────────────────────────────────────────────────────────────────────┘
```

---

### 1.2 Video Upload Workflow

#### What Problem Does It Solve?

Users need to upload large video files (often 1–50 GB for high-quality content). The upload system must handle unreliable networks, resume interrupted uploads, validate files, and trigger downstream processing — all without blocking the web server.

#### How It Works Internally

```
┌──────────┐     ┌─────────────┐     ┌──────────────┐     ┌──────────────┐
│  Creator  │────▶│  Django API  │────▶│  Object      │────▶│  Celery      │
│  Browser  │     │  (upload     │     │  Storage     │     │  Worker      │
│           │     │   endpoint)  │     │  (S3/MinIO)  │     │  (transcode) │
└──────────┘     └─────────────┘     └──────────────┘     └──────────────┘
     │                  │                    │                     │
     │  1. Request      │                    │                     │
     │  presigned URL   │                    │                     │
     │─────────────────▶│                    │                     │
     │                  │                    │                     │
     │  2. Return       │                    │                     │
     │  presigned URL   │                    │                     │
     │◀─────────────────│                    │                     │
     │                  │                    │                     │
     │  3. Upload file directly to S3        │                     │
     │  (multipart, resumable)               │                     │
     │──────────────────────────────────────▶│                     │
     │                  │                    │                     │
     │  4. S3 confirms  │                    │                     │
     │  upload complete │                    │                     │
     │◀─────────────────────────────────────│                     │
     │                  │                    │                     │
     │  5. Notify API   │                    │                     │
     │  upload done     │                    │                     │
     │─────────────────▶│                    │                     │
     │                  │  6. Validate &     │                     │
     │                  │  dispatch          │                     │
     │                  │  transcode task    │                     │
     │                  │───────────────────────────────────────▶ │
     │                  │                    │                     │
     │  7. Status:      │                    │                     │
     │  "Processing"    │                    │                     │
     │◀─────────────────│                    │                     │
```

**Step-by-step:**

1. **Initiate Upload**: The client (browser) sends a request to `POST /api/v1/videos/upload/initiate/` with metadata (title, description, content type, file size). Django validates the user's permissions and quota, creates a `Video` record in the database with status `UPLOAD_PENDING`, and generates an S3 presigned URL (or multipart upload ID for large files).

2. **Presigned URL Generation**: Django uses `boto3` to create a presigned `PUT` URL with a short TTL (e.g., 15 minutes). This URL allows the client to upload directly to S3 without routing bytes through Django. For files >100 MB, use S3 Multipart Upload: initiate with `create_multipart_upload()`, generate presigned URLs for each 10 MB part, and complete with `complete_multipart_upload()`.

3. **Direct Upload to S3**: The browser uploads the file directly to S3 using the presigned URL. This is critical — Django never touches the raw video bytes. Benefits:
   - Django's WSGI/ASGI workers are not blocked holding multi-GB uploads
   - S3 handles resumability natively for multipart uploads
   - Network bandwidth is between client and S3, not through your servers
   - You can scale uploads independently of your application

4. **Upload Completion**: After all parts are uploaded, the client calls `POST /api/v1/videos/upload/complete/` with the upload ID and ETags of each part. Django calls S3's `complete_multipart_upload()`, verifies the object exists, and updates the Video record status to `UPLOAD_COMPLETE`.

5. **Validation**: Django dispatches a Celery task that:
   - Downloads the first few MB of the file from S3
   - Uses `ffprobe` (from FFmpeg) to validate it's a genuine video file (not a renamed ZIP, malware, etc.)
   - Extracts metadata: duration, resolution, codec, frame rate, audio tracks
   - Checks against size/duration limits
   - Runs a virus scan (ClamAV) if configured
   - Updates the Video record with extracted metadata

6. **Dispatch Transcoding**: If validation passes, status becomes `PROCESSING` and the transcoding pipeline is triggered (see Section 1.4).

#### What Happens When It Fails?

| Failure Mode | Recovery Strategy |
|---|---|
| Upload interrupted mid-way | S3 multipart upload allows resuming from the last successful part. Client retries only failed parts. Incomplete multipart uploads are cleaned up by S3 lifecycle policy after 24 hours. |
| Presigned URL expires | Client requests a new presigned URL. The Video record already exists, so this is idempotent. |
| S3 is unreachable | Client-side retry with exponential backoff. Show user "Upload service temporarily unavailable." |
| File validation fails | Video status set to `VALIDATION_FAILED`. User notified with specific error (unsupported format, corrupted file, exceeds limits). Source file deleted from S3 after 7 days. |
| Celery worker crashes mid-validation | Celery's `acks_late=True` ensures the task is retried. The worker that picks it up re-downloads and re-validates. Idempotent design ensures no duplicate records. |
| Duplicate upload | Hash the file (SHA-256) after upload. Check against existing hashes. If duplicate, point to existing processed video instead of re-transcoding. |

#### Django Implementation Notes

```python
# Pseudocode for the upload initiation endpoint
class VideoUploadInitiateView(APIView):
    permission_classes = [IsAuthenticated, HasUploadPermission]
    
    def post(self, request):
        serializer = VideoUploadSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        
        # Check user quota
        user_storage = Video.objects.filter(
            uploader=request.user
        ).aggregate(total=Sum('file_size'))['total'] or 0
        
        if user_storage + serializer.validated_data['file_size'] > request.user.storage_quota:
            return Response({'error': 'Storage quota exceeded'}, status=413)
        
        # Create video record
        video = Video.objects.create(
            uploader=request.user,
            title=serializer.validated_data['title'],
            file_size=serializer.validated_data['file_size'],
            content_type=serializer.validated_data['content_type'],
            status=VideoStatus.UPLOAD_PENDING,
            source_key=f"uploads/{request.user.id}/{uuid4()}/{filename}",
        )
        
        # Generate presigned URL for direct S3 upload
        if video.file_size > MULTIPART_THRESHOLD:  # 100 MB
            upload_id = s3_client.create_multipart_upload(
                Bucket=BUCKET, Key=video.source_key,
                ContentType=video.content_type,
            )['UploadId']
            
            part_urls = []
            num_parts = math.ceil(video.file_size / PART_SIZE)
            for part_number in range(1, num_parts + 1):
                url = s3_client.generate_presigned_url(
                    'upload_part',
                    Params={
                        'Bucket': BUCKET, 'Key': video.source_key,
                        'UploadId': upload_id, 'PartNumber': part_number,
                    },
                    ExpiresIn=3600,
                )
                part_urls.append({'part_number': part_number, 'url': url})
            
            return Response({
                'video_id': video.id,
                'upload_type': 'multipart',
                'upload_id': upload_id,
                'part_urls': part_urls,
            })
        else:
            url = s3_client.generate_presigned_url(
                'put_object',
                Params={'Bucket': BUCKET, 'Key': video.source_key,
                        'ContentType': video.content_type},
                ExpiresIn=900,
            )
            return Response({
                'video_id': video.id,
                'upload_type': 'single',
                'upload_url': url,
            })
```

---

### 1.3 Storage Architecture

#### What Problem Does It Solve?

A video platform generates enormous amounts of data. A single 1080p source video of 1 hour might be 5 GB. After transcoding to multiple quality levels (360p, 480p, 720p, 1080p), generating HLS segments, creating thumbnails, and extracting subtitles, that single video might consume 15–20 GB. At 10,000 videos, you're looking at 150–200 TB. You need storage that is:
- Infinitely scalable (petabyte-scale)
- Highly durable (11 nines — 99.999999999%)
- Cost-optimized (hot/warm/cold tiers)
- Accessible from CDN edge nodes globally
- Capable of serving thousands of concurrent reads

#### Storage Tiers

```
┌─────────────────────────────────────────────────────────────┐
│                    STORAGE ARCHITECTURE                      │
│                                                             │
│  ┌─────────────────────────────────────────────────────┐    │
│  │           HOT STORAGE (S3 Standard / R2)            │    │
│  │                                                     │    │
│  │  /output/{video_id}/hls/                            │    │
│  │    ├── master.m3u8           (master manifest)      │    │
│  │    ├── 1080p/                                       │    │
│  │    │   ├── playlist.m3u8    (quality manifest)      │    │
│  │    │   ├── segment_000.ts   (2-6 sec segments)      │    │
│  │    │   ├── segment_001.ts                           │    │
│  │    │   └── ...                                      │    │
│  │    ├── 720p/                                        │    │
│  │    ├── 480p/                                        │    │
│  │    ├── 360p/                                        │    │
│  │    └── audio/                                       │    │
│  │        ├── en/playlist.m3u8                         │    │
│  │        └── es/playlist.m3u8                         │    │
│  │                                                     │    │
│  │  /output/{video_id}/thumbnails/                     │    │
│  │    ├── poster.jpg                                   │    │
│  │    ├── sprite.jpg           (seek preview sprite)   │    │
│  │    └── timeline/                                    │    │
│  │        ├── thumb_0001.jpg                           │    │
│  │        └── ...                                      │    │
│  │                                                     │    │
│  │  /output/{video_id}/subtitles/                      │    │
│  │    ├── en.vtt                                       │    │
│  │    └── es.vtt                                       │    │
│  │                                                     │    │
│  │  TTL: Indefinite for active content                 │    │
│  │  Served via: CDN (CloudFront/Cloudflare)            │    │
│  └─────────────────────────────────────────────────────┘    │
│                                                             │
│  ┌─────────────────────────────────────────────────────┐    │
│  │        WARM STORAGE (S3 Infrequent Access)          │    │
│  │                                                     │    │
│  │  /sources/{video_id}/original.*                     │    │
│  │                                                     │    │
│  │  Original source files kept for re-transcoding      │    │
│  │  if new codecs emerge (e.g., AV1) or if the         │    │
│  │  transcoding profile changes.                       │    │
│  │                                                     │    │
│  │  Lifecycle: Move to IA after 30 days                │    │
│  │  Cost: ~40% cheaper than Standard                   │    │
│  └─────────────────────────────────────────────────────┘    │
│                                                             │
│  ┌─────────────────────────────────────────────────────┐    │
│  │          COLD STORAGE (S3 Glacier)                  │    │
│  │                                                     │    │
│  │  /archive/{video_id}/original.*                     │    │
│  │                                                     │    │
│  │  Videos not accessed in 90+ days.                   │    │
│  │  Retrieval time: 1-12 hours.                        │    │
│  │  Cost: ~80% cheaper than Standard                   │    │
│  └─────────────────────────────────────────────────────┘    │
│                                                             │
│  ┌─────────────────────────────────────────────────────┐    │
│  │             TEMPORARY STORAGE                       │    │
│  │                                                     │    │
│  │  /tmp/transcode/{job_id}/                           │    │
│  │                                                     │    │
│  │  Working directory for FFmpeg during transcoding.    │    │
│  │  Lives on fast local NVMe or EBS io2 volumes.       │    │
│  │  Cleaned up after job completion.                    │    │
│  │                                                     │    │
│  │  Lifecycle: Delete after 24 hours                   │    │
│  └─────────────────────────────────────────────────────┘    │
└─────────────────────────────────────────────────────────────┘
```

#### Bucket Policy & Security

- **No public access** — All buckets have `BlockPublicAccess` enabled.
- **Access only via signed URLs** generated by Django, or via CloudFront Origin Access Identity (OAI) / Origin Access Control (OAC).
- **Server-side encryption** — AES-256 (SSE-S3) or AWS KMS (SSE-KMS) for sensitive content.
- **Versioning disabled** on output buckets (segments are immutable once written).
- **CORS** configured only for your domain's upload client.

#### Cost Optimization

| Strategy | Savings | Implementation |
|---|---|---|
| S3 Intelligent-Tiering | 20–40% | Automatic, no retrieval fees |
| Lifecycle policies (IA → Glacier) | 40–80% | S3 lifecycle rules |
| Cloudflare R2 (zero egress) | 50–70% on bandwidth | Drop-in S3 replacement |
| Delete failed/abandoned uploads | Variable | S3 lifecycle: abort incomplete multipart after 24h |
| Single-codec strategy initially | 50% on storage | Encode only H.264; add AV1 later |

---

### 1.4 Video Processing Pipeline

#### What Problem Does It Solve?

Uploaded videos come in every imaginable format, resolution, codec, and quality. The processing pipeline normalizes all input into a standardized set of outputs optimized for streaming.

#### Pipeline Architecture

```
                          ┌──────────────────────────┐
                          │     S3 Source Bucket       │
                          │  /sources/{id}/original.*  │
                          └────────────┬─────────────┘
                                       │
                                       ▼
                          ┌──────────────────────────┐
                          │      Celery Worker        │
                          │   (task: process_video)   │
                          └────────────┬─────────────┘
                                       │
                          ┌────────────┴─────────────┐
                          │                          │
                          ▼                          ▼
               ┌──────────────────┐       ┌──────────────────┐
               │   PROBE STAGE    │       │  THUMBNAIL STAGE  │
               │                  │       │                   │
               │  ffprobe → JSON  │       │  ffmpeg → JPEGs   │
               │  - duration      │       │  - poster frame   │
               │  - resolution    │       │  - sprite sheet   │
               │  - codec info    │       │  - timeline tiles │
               │  - audio tracks  │       │                   │
               │  - subtitle      │       │                   │
               │    streams       │       │                   │
               └────────┬─────────┘       └────────┬──────────┘
                        │                          │
                        ▼                          │
               ┌──────────────────┐                │
               │ TRANSCODE STAGE  │                │
               │                  │                │
               │ For each quality │                │
               │ ladder rung:     │                │
               │                  │                │
               │ Source ──▶ FFmpeg │                │
               │   ├─▶ 1080p H.264│                │
               │   ├─▶ 720p  H.264│                │
               │   ├─▶ 480p  H.264│                │
               │   └─▶ 360p  H.264│                │
               │                  │                │
               │ + Audio-only     │                │
               │   AAC 128kbps    │                │
               └────────┬─────────┘                │
                        │                          │
                        ▼                          │
               ┌──────────────────┐                │
               │ SEGMENTING STAGE │                │
               │                  │                │
               │ Each quality     │                │
               │ variant ──▶      │                │
               │  HLS segments    │                │
               │  (.ts files)     │                │
               │  + playlist      │                │
               │  (.m3u8)         │                │
               │                  │                │
               │ Generate master  │                │
               │ manifest         │                │
               └────────┬─────────┘                │
                        │                          │
                        ▼                          ▼
               ┌──────────────────────────────────────┐
               │         S3 Output Bucket              │
               │  /output/{id}/hls/                    │
               │  /output/{id}/thumbnails/             │
               │  /output/{id}/subtitles/              │
               └──────────────────────────────────────┘
                        │
                        ▼
               ┌──────────────────┐
               │  Update Database  │
               │  status = READY   │
               │  + output paths   │
               │  + quality info   │
               └──────────────────┘
```

#### Transcoding Quality Ladder

The "quality ladder" defines which renditions to produce. Never transcode to a higher resolution than the source — it wastes storage and bandwidth without improving quality.

| Label | Resolution | Video Bitrate | Audio Bitrate | Notes |
|---|---|---|---|---|
| 360p | 640×360 | 800 kbps | 96 kbps | Mobile on poor networks |
| 480p | 854×480 | 1,400 kbps | 128 kbps | Standard definition |
| 720p | 1280×720 | 2,800 kbps | 128 kbps | HD — most common playback |
| 1080p | 1920×1080 | 5,000 kbps | 192 kbps | Full HD |
| 1440p | 2560×1440 | 8,000 kbps | 192 kbps | 2K (if source supports) |
| 2160p | 3840×2160 | 16,000 kbps | 192 kbps | 4K (if source supports) |

#### FFmpeg Commands (Real Production Examples)

**Probe the source file:**
```bash
ffprobe -v quiet -print_format json -show_format -show_streams input.mp4
```

**Transcode to 720p H.264 with HLS segmentation in one pass:**
```bash
ffmpeg -i input.mp4 \
  -vf "scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2" \
  -c:v libx264 -preset medium -b:v 2800k -maxrate 3200k -bufsize 5600k \
  -profile:v high -level 4.0 \
  -c:a aac -b:a 128k -ar 48000 -ac 2 \
  -g 48 -keyint_min 48 -sc_threshold 0 \
  -f hls \
  -hls_time 6 \
  -hls_playlist_type vod \
  -hls_segment_filename "720p/segment_%04d.ts" \
  720p/playlist.m3u8
```

Key flags explained:
- `-g 48 -keyint_min 48`: Force a keyframe every 48 frames (2 seconds at 24fps). This ensures segments align across all quality levels, which is **critical** for adaptive bitrate switching.
- `-sc_threshold 0`: Disable scene-change detection for keyframe insertion — we want deterministic keyframe placement.
- `-hls_time 6`: Target 6-second segments. Shorter segments = faster quality switching but more HTTP requests. 4–6 seconds is the industry standard.
- `-preset medium`: Balance between encoding speed and compression efficiency. Use `slow` for better quality at the same bitrate if transcoding time is not critical.
- `-maxrate` and `-bufsize`: Constrain the bitrate to prevent spikes that would overflow client buffers.
- `-profile:v high -level 4.0`: Maximum compatibility with web browsers and mobile devices for H.264.

**Generate thumbnail sprite sheet:**
```bash
# Extract one frame every 10 seconds
ffmpeg -i input.mp4 -vf "fps=1/10,scale=160:90" -q:v 5 thumb_%04d.jpg

# Use ImageMagick to stitch into a sprite sheet
montage thumb_*.jpg -tile 10x -geometry 160x90+0+0 sprite.jpg
```

**Generate a master playlist (master.m3u8):**
```m3u8
#EXTM3U
#EXT-X-VERSION:3

#EXT-X-STREAM-INF:BANDWIDTH=896000,RESOLUTION=640x360
360p/playlist.m3u8

#EXT-X-STREAM-INF:BANDWIDTH=1528000,RESOLUTION=854x480
480p/playlist.m3u8

#EXT-X-STREAM-INF:BANDWIDTH=2928000,RESOLUTION=1280x720
720p/playlist.m3u8

#EXT-X-STREAM-INF:BANDWIDTH=5192000,RESOLUTION=1920x1080
1080p/playlist.m3u8
```

#### What Happens When It Fails?

| Failure Mode | Recovery |
|---|---|
| FFmpeg crashes mid-transcode | Celery retries the task (max 3 retries). Partial output is cleaned up. Each retry starts from scratch since video transcoding is not easily resumable at the application level. |
| Worker runs out of disk space | Monitor `/tmp` usage. Alert at 80%. Auto-kill jobs exceeding workspace limits. Use separate EBS volumes for transcoding scratch space. |
| S3 upload of segments fails | Retry individual segment uploads. Segments are small (1–5 MB) so retries are fast. Use `boto3` retry configuration. |
| Source file is corrupted | `ffprobe` catches this during the probe stage. Video status set to `PROCESSING_FAILED` with a reason. |
| Memory exhaustion (OOM) on 4K video | Limit concurrent transcoding jobs per worker. Use `ulimit` to cap memory per FFmpeg process. Scale horizontally with more workers instead of vertically. |

---

### 1.5 Streaming Architecture

#### What Problem Does It Solve?

You cannot serve a single massive MP4 file efficiently to thousands of concurrent users across the globe. Streaming architecture solves:
- **Bandwidth efficiency**: Deliver only the quality the user's connection can handle
- **Startup latency**: Begin playback after downloading just a few seconds of video, not the whole file
- **Seek performance**: Jump to any point without downloading everything in between
- **Scalability**: Serve from CDN edge caches, not your origin servers
- **Adaptability**: Switch quality on-the-fly as network conditions change

#### Streaming Request Flow

```
┌──────────┐                                                    
│  Browser  │                                                    
│  (HLS.js) │                                                    
└─────┬─────┘                                                    
      │                                                          
      │  1. GET /api/v1/videos/{id}/stream/                     
      │     Authorization: Bearer <JWT>                          
      ▼                                                          
┌──────────┐                                                    
│  Django   │  2. Validate JWT, check permissions                
│  API      │  3. Generate signed CloudFront URL for manifest    
│           │  4. Return { manifest_url: "https://cdn.../...m3u8?
│           │     Policy=...&Signature=...&Key-Pair-Id=..." }    
└─────┬─────┘                                                    
      │                                                          
      │  5. Redirect/return signed manifest URL                  
      ▼                                                          
┌──────────┐                                                    
│  CDN Edge │  6. Validate signed URL                            
│  (CF/CFl) │  7. If cached → serve directly                     
│           │  8. If not cached → fetch from S3 origin           
└─────┬─────┘                                                    
      │                                                          
      │  9. Return master.m3u8                                   
      ▼                                                          
┌──────────┐                                                    
│  Browser  │  10. Parse master.m3u8                             
│  (HLS.js) │  11. Select quality based on bandwidth estimate    
│           │  12. Fetch quality playlist (e.g., 720p/playlist.m3u8)
│           │  13. Fetch video segments sequentially              
│           │  14. Decode and render frames                       
│           │                                                    
│           │  Ongoing: Monitor bandwidth, switch quality         
│           │  as needed (adaptive bitrate)                       
└──────────┘                                                    
```

#### CDN Architecture

```
                    ┌─────────────────────┐
                    │   S3 Origin Bucket   │
                    │   (source of truth)  │
                    └──────────┬──────────┘
                               │
                    ┌──────────┴──────────┐
                    │   CDN Origin Shield  │
                    │   (optional middle   │
                    │    caching tier)     │
                    └──────────┬──────────┘
                               │
              ┌────────────────┼────────────────┐
              │                │                │
     ┌────────┴───────┐ ┌─────┴──────┐ ┌──────┴───────┐
     │  Edge PoP      │ │  Edge PoP  │ │  Edge PoP    │
     │  (US-East)     │ │  (EU-West) │ │  (AP-South)  │
     │                │ │            │ │              │
     │  Local cache   │ │ Local cache│ │ Local cache  │
     │  of segments   │ │ of segments│ │ of segments  │
     └────────┬───────┘ └─────┬──────┘ └──────┬───────┘
              │               │               │
         ┌────┴───┐      ┌───┴───┐      ┌───┴────┐
         │ Users  │      │ Users │      │ Users  │
         │ in NA  │      │ in EU │      │ in Asia│
         └────────┘      └───────┘      └────────┘
```

**CDN Configuration Essentials:**

1. **Cache Policy**: Cache video segments (`.ts`, `.m4s`) aggressively (TTL: 1 year) — they are immutable content-addressed files. Cache manifests (`.m3u8`) with shorter TTL (60 seconds for VOD, 1–2 seconds for live).

2. **Origin Shield**: An intermediate cache layer between edge PoPs and the origin. Without it, if 50 edge PoPs all have a cache miss simultaneously, your origin gets 50 requests. With Origin Shield, only 1 request reaches the origin.

3. **Signed URLs/Cookies**: CloudFront Signed URLs with time-limited access. Use Signed Cookies for HLS because a single playback session involves dozens of requests (manifest + segments), and signing each individually is impractical.

4. **Geographic Restrictions**: If you have licensing restrictions by region, CDN geo-restriction blocks requests from specific countries.

5. **Cache Hit Ratio Target**: Aim for >95% cache hit ratio. Below 90% indicates a problem (too many unique videos, TTLs too short, or insufficient edge capacity).

---

### 1.6 Authentication and Authorization Flow

```
┌──────────┐     ┌──────────┐     ┌──────────┐     ┌──────────┐
│  Browser  │────▶│  Django   │────▶│  Redis    │────▶│  CDN     │
│           │     │  Auth API │     │  (session │     │  (signed │
│           │     │           │     │   cache)  │     │   URLs)  │
└──────────┘     └──────────┘     └──────────┘     └──────────┘

Flow:
1. User logs in → Django issues JWT (short-lived, 15 min access + 7-day refresh)
2. Client stores tokens in httpOnly secure cookies (NOT localStorage)
3. For each video request:
   a. Client sends JWT in Authorization header
   b. Django validates JWT signature + expiry
   c. Django checks user's subscription/purchase status for this video
   d. Django checks concurrent stream limit (Redis counter)
   e. If authorized → generate signed CDN URL (or signed cookie)
   f. Return signed URL to client
4. Client uses signed URL to fetch from CDN
5. CDN validates the signature and serves content
```

**Authorization Checks:**

```python
def authorize_video_access(user, video):
    """
    Returns True if the user is authorized to watch this video.
    This is called for every stream request.
    """
    # 1. Is the video published and available?
    if video.status != VideoStatus.READY:
        raise VideoNotAvailable()
    
    # 2. Is the video free or does it require purchase?
    if video.access_type == AccessType.FREE:
        return True
    
    if video.access_type == AccessType.SUBSCRIPTION:
        if not user.has_active_subscription():
            raise SubscriptionRequired()
    
    if video.access_type == AccessType.PURCHASE:
        if not Purchase.objects.filter(user=user, video=video).exists():
            raise PurchaseRequired()
    
    # 3. Check concurrent stream limit
    active_streams = redis_client.scard(f"streams:{user.id}")
    if active_streams >= user.max_concurrent_streams:
        raise ConcurrentStreamLimitExceeded()
    
    # 4. Check geo-restrictions
    if video.geo_restrictions:
        user_country = get_country_from_ip(request.META['REMOTE_ADDR'])
        if user_country not in video.allowed_countries:
            raise GeoRestricted()
    
    return True
```

---

### 1.7 Playback Request Lifecycle

This is the complete sequence from when a user clicks "Play" to when frames appear on screen:

```
Time ──────────────────────────────────────────────────────────────────▶

 0ms     50ms      200ms      400ms     600ms    1000ms    2000ms+
  │        │          │          │         │         │         │
  ▼        ▼          ▼          ▼         ▼         ▼         ▼
┌─────┐ ┌──────┐ ┌────────┐ ┌───────┐ ┌───────┐ ┌───────┐ ┌────────┐
│Click│ │Django│ │Manifest│ │Select │ │Fetch  │ │Decode │ │Playback│
│Play │ │Auth  │ │Fetch   │ │Quality│ │First  │ │First  │ │Begins  │
│     │ │+ Sign│ │(CDN)   │ │Level  │ │2 Segs │ │Frames │ │        │
│     │ │URL   │ │        │ │       │ │(CDN)  │ │       │ │        │
└─────┘ └──────┘ └────────┘ └───────┘ └───────┘ └───────┘ └────────┘

Total Time to First Frame (TTFF): 1-3 seconds (target: <2 seconds)
```

**Detailed Steps:**

1. **User clicks Play** (0ms): JavaScript event handler fires. Player enters `LOADING` state. Show loading spinner.

2. **Auth + Signed URL** (0–200ms): Player calls `GET /api/v1/videos/{id}/stream/`. Django validates JWT, checks permissions, generates signed CloudFront URL/cookie. Returns manifest URL.

3. **Manifest Fetch** (200–400ms): Player (HLS.js) fetches the master manifest from CDN. Parses it to discover available quality levels, audio tracks, and subtitles.

4. **Quality Selection** (400–450ms): Player estimates available bandwidth (initially based on the manifest download speed or a saved estimate from previous sessions). Selects the appropriate quality level. Conservative strategy: start with a lower quality for fast startup, then upgrade.

5. **Quality Manifest Fetch** (450–550ms): Player fetches the selected quality's playlist (e.g., `720p/playlist.m3u8`). This contains the list of all segments and their durations.

6. **First Segment Fetch** (550–1000ms): Player downloads the first 1–2 segments (6–12 seconds of video). These are typically 0.5–3 MB each.

7. **Decode + Render** (1000–1500ms): Browser's Media Source Extensions (MSE) API receives the segment data. The browser's built-in decoder (hardware-accelerated H.264) decodes the first few frames. First frame is rendered to the `<video>` element.

8. **Playback Begins** (1500–2000ms): Once enough data is decoded to sustain playback, the player transitions from `LOADING` to `PLAYING`. Audio and video synchronization begins. The loading spinner disappears.

9. **Ongoing Buffering**: While playing, the player continuously fetches upcoming segments to maintain a buffer of 10–30 seconds ahead of the current playback position.

---

### 1.8 Monitoring and Analytics Architecture

```
┌──────────────────────────────────────────────────────────────┐
│                    DATA COLLECTION                            │
│                                                              │
│  ┌─────────────┐  ┌──────────────┐  ┌──────────────────┐    │
│  │ Player       │  │ Django App   │  │ CDN Logs         │    │
│  │ Telemetry    │  │ Logs         │  │ (access logs,    │    │
│  │              │  │              │  │  error logs)     │    │
│  │ Events:      │  │ Events:      │  │                  │    │
│  │ - play       │  │ - API calls  │  │ Fields:          │    │
│  │ - pause      │  │ - auth       │  │ - cache hit/miss │    │
│  │ - seek       │  │ - errors     │  │ - status codes   │    │
│  │ - buffer     │  │ - uploads    │  │ - bytes served   │    │
│  │ - error      │  │ - transcode  │  │ - response time  │    │
│  │ - quality    │  │   status     │  │ - geo location   │    │
│  │   change     │  │              │  │                  │    │
│  │ - bitrate    │  │              │  │                  │    │
│  │ - stall      │  │              │  │                  │    │
│  │ - TTFF       │  │              │  │                  │    │
│  └──────┬──────┘  └──────┬───────┘  └────────┬─────────┘    │
│         │                │                    │              │
└─────────┼────────────────┼────────────────────┼──────────────┘
          │                │                    │
          ▼                ▼                    ▼
┌──────────────────────────────────────────────────────────────┐
│                    DATA PIPELINE                             │
│                                                              │
│  ┌─────────────────────────────────────────────────────┐     │
│  │              Message Queue (Kafka / Redis Streams)   │     │
│  └───────────────────────┬─────────────────────────────┘     │
│                          │                                   │
│              ┌───────────┼───────────┐                       │
│              ▼           ▼           ▼                       │
│  ┌───────────────┐ ┌──────────┐ ┌──────────────┐            │
│  │ Elasticsearch  │ │Prometheus│ │ PostgreSQL   │            │
│  │ (full-text     │ │(metrics  │ │ (structured  │            │
│  │  search, logs) │ │ time     │ │  analytics)  │            │
│  │               │ │ series)  │ │              │            │
│  └───────┬───────┘ └────┬─────┘ └──────┬───────┘            │
│          │              │              │                     │
│          ▼              ▼              ▼                     │
│  ┌──────────┐    ┌──────────┐   ┌──────────────┐            │
│  │ Kibana   │    │ Grafana  │   │ Django Admin │            │
│  │ (logs)   │    │ (metrics)│   │ (reports)    │            │
│  └──────────┘    └──────────┘   └──────────────┘            │
└──────────────────────────────────────────────────────────────┘
```

**Key Metrics to Track:**

| Category | Metric | Target | Alert Threshold |
|---|---|---|---|
| Quality of Experience | Time to First Frame (TTFF) | < 2s | > 4s |
| Quality of Experience | Rebuffering ratio | < 0.5% | > 2% |
| Quality of Experience | Average bitrate | Maximized | Sudden drop |
| Infrastructure | CDN cache hit ratio | > 95% | < 90% |
| Infrastructure | Origin request rate | Minimal | Spike > 2× baseline |
| Infrastructure | Transcoding queue depth | < 10 | > 50 |
| Infrastructure | Storage growth rate | Predictable | > 2× projected |
| Business | Concurrent viewers | N/A | > capacity plan |
| Business | Video completion rate | > 60% | < 30% |
| Business | Error rate (4xx/5xx) | < 0.1% | > 1% |
| Security | Failed auth attempts | Low | Spike > 10× baseline |
| Security | Concurrent streams per user | ≤ limit | Exceeds limit |

---

---

## Part 2: Video Fundamentals

Understanding video technology at a fundamental level is essential for designing a streaming platform. Every architectural decision — from storage costs to playback quality to CDN bandwidth — is directly influenced by these fundamentals.

---

### 2.1 Containers

A video **container** (also called a wrapper or mux format) is a file format that holds video, audio, subtitles, metadata, and chapter information together in a single file. The container does not define how the video/audio is encoded — it just packages the encoded streams.

Think of it as a ZIP file that holds different streams with synchronization information.

#### Common Containers

| Container | Extension | Used By | Streaming Support | DRM Support | Notes |
|---|---|---|---|---|---|
| **MP4** (MPEG-4 Part 14) | `.mp4`, `.m4v`, `.m4a` | YouTube, Netflix, virtually everyone | Excellent (DASH, HLS with fMP4) | Yes (CENC) | The universal standard. Best browser support. Based on ISO Base Media File Format (ISOBMFF). |
| **MPEG-TS** (Transport Stream) | `.ts` | Traditional HLS, broadcast TV | HLS legacy format | Yes (sample AES) | Designed for unreliable transport (broadcast). Each segment is self-contained. Higher overhead than fMP4 (~10% larger). Being replaced by fMP4 in modern HLS. |
| **fMP4** (Fragmented MP4) | `.m4s`, `.mp4` | Modern HLS, DASH, MSE | Excellent | Yes (CENC, Widevine, FairPlay) | MP4 split into independently decodable fragments. The modern standard for both HLS and DASH. Enables a single set of segments for both protocols. |
| **WebM** | `.webm` | YouTube (VP9/AV1 tracks) | DASH | Limited | Google-backed. Container for VP8/VP9/AV1 video + Vorbis/Opus audio. Good browser support in Chrome/Firefox, limited in Safari. |
| **MKV** (Matroska) | `.mkv` | Plex, Kodi, enthusiast media | Poor (not designed for streaming) | No | Extremely flexible container supporting virtually any codec. Not suitable for web streaming — primarily for local playback and archiving. |

#### Why Containers Matter for Streaming

1. **Fragmented MP4 is the modern standard**: Use fMP4 segments for both HLS and DASH. This means you produce a single set of segments and serve them with two different manifest formats, halving your storage and transcoding costs.

2. **MPEG-TS is legacy**: Apple originally mandated `.ts` segments for HLS, but since 2016 (HLS version 7) supports fMP4. Avoid `.ts` for new platforms — it has ~10% overhead per segment due to transport stream headers.

3. **Container choice affects browser compatibility**: Safari natively plays HLS in `<video>` tags. Chrome/Firefox require Media Source Extensions (MSE) with libraries like HLS.js. fMP4 works with MSE in all browsers.

---

### 2.2 Codecs

A **codec** (coder-decoder) is an algorithm that compresses and decompresses video or audio data. The codec determines the visual quality at a given file size (compression efficiency), the computational cost of encoding/decoding, and hardware support.

#### Video Codecs

| Codec | Standard | Compression Efficiency | Encoding Cost | Decoding Support | Royalty | Notes |
|---|---|---|---|---|---|---|
| **H.264** (AVC) | MPEG-4 Part 10 | Baseline (1×) | Low | Universal — every device since ~2010 | Yes (via MPEG-LA, effectively free for streaming) | The safe default. Hardware decode on every phone, tablet, laptop, smart TV, and browser. |
| **H.265** (HEVC) | MPEG-H Part 2 | ~40% better than H.264 | 5–10× H.264 | Good on Apple devices, Windows; limited in browsers (Chrome/Firefox don't support natively) | Yes (complex, expensive patent pools) | Netflix uses it for 4K. Patent licensing complexity makes it risky for smaller companies. No native support in Chrome without platform decoders. |
| **VP9** | Google/WebM | ~35% better than H.264 | 5–10× H.264 | Chrome, Firefox, Edge, Android; no Safari | Royalty-free | YouTube uses VP9 for most content. Good choice if you don't need Safari support or use H.264 as fallback. |
| **AV1** | Alliance for Open Media | ~50% better than H.264, ~20% better than HEVC | 50–100× H.264 | Chrome 70+, Firefox 67+, Edge 79+; Safari 17+; hardware decode on recent chips (2022+) | Royalty-free | The future standard. Netflix, YouTube, and Meta are pushing adoption. Encoding is extremely slow — use hardware encoders (SVT-AV1) or cloud encoding services. Not practical for real-time encoding yet. |

**Practical recommendation for a new platform:**
- **Start with H.264** (High profile, Level 4.0–4.1). Universal support, fast encoding, hardware decode everywhere.
- **Add AV1 later** when hardware decode support is widespread and encoding costs drop. Target high-value content first (most-watched videos).
- **Avoid HEVC** unless you specifically need Apple 4K HDR — the patent situation is a legal minefield.

#### How Video Compression Works (Conceptual)

Video compression exploits three types of redundancy:

1. **Spatial redundancy** (within a single frame): Large areas of similar color (sky, walls) can be represented efficiently. The codec divides each frame into macroblocks (16×16 pixels in H.264) and predicts each block from neighboring blocks. Only the prediction error (residual) is stored.

2. **Temporal redundancy** (between frames): Most frames are very similar to the previous frame. Instead of storing every pixel of every frame, the codec stores only the differences. A reference frame (I-frame) is fully encoded, and subsequent frames (P-frames, B-frames) store only motion vectors and residual differences.

3. **Perceptual redundancy**: Human vision is less sensitive to high-frequency details, especially during motion. The codec quantizes high-frequency components more aggressively (lossy compression) because viewers won't notice.

```
Frame Types:

I-frame (Intra):     Full frame, no references. Large size (~100 KB).
                      Serves as seek point and recovery point.
                      
P-frame (Predicted): References previous I or P frame. Medium size (~30 KB).
                      Stores motion vectors + residual.
                      
B-frame (Bi-dir):    References both previous and next frames. Small size (~15 KB).
                      Best compression but adds decode latency.
                      
GOP (Group of Pictures):  I  B  B  P  B  B  P  B  B  P  B  B  I
                          └─────────────── GOP ───────────────┘
```

#### Audio Codecs

| Codec | Bitrate Range | Quality | Browser Support | Notes |
|---|---|---|---|---|
| **AAC-LC** | 96–256 kbps | Excellent | Universal | The safe default. Use 128 kbps for standard content, 192 kbps for music-focused content. |
| **Opus** | 32–256 kbps | Superior at low bitrates | Chrome, Firefox, Edge; Safari 16+ | Better than AAC below 96 kbps. Great for bandwidth-constrained scenarios. |
| **MP3** | 128–320 kbps | Good | Universal | Legacy. No reason to use for new content. |
| **AC-3/E-AC-3** (Dolby Digital) | 192–640 kbps | Surround sound | Safari (Apple devices), some smart TVs | For premium content with 5.1 surround. Requires Dolby licensing. |

**Practical recommendation**: Use AAC-LC at 128 kbps stereo for standard content. It is universally supported and efficient.

---

### 2.3 Bitrate, Resolution, FPS

#### Bitrate

**Bitrate** is the number of bits used to represent one second of video (measured in kbps or Mbps). Higher bitrate = more data = better quality, but also more bandwidth and storage.

- **CBR (Constant Bitrate)**: Every second gets the same number of bits. Simple but wasteful — static scenes get more bits than they need, complex scenes get fewer than they need.
- **VBR (Variable Bitrate)**: Bits are allocated dynamically based on scene complexity. More bits for action scenes, fewer for talking heads. Better quality-per-bit but makes bandwidth prediction harder.
- **CRF (Constant Rate Factor)**: Targets a constant perceptual quality (not constant bitrate). FFmpeg's CRF mode produces the best quality-per-bit but the output size is unpredictable. Not ideal for streaming where you need predictable bitrates for ABR.
- **Capped VBR (CBR with VBR)**: The practical compromise for streaming. Set a target bitrate with a maximum cap (`-b:v 2800k -maxrate 3200k`). Allows variation but prevents spikes that would overflow client buffers.

#### Resolution

Resolution determines the frame dimensions in pixels. Higher resolution requires proportionally more bitrate to maintain quality.

The key insight: **resolution without adequate bitrate looks worse than lower resolution with adequate bitrate**. A well-encoded 720p video at 2.8 Mbps looks significantly better than a poorly-encoded 1080p video at 2.8 Mbps. This is why adaptive bitrate streaming exists — the player should choose the best resolution that the available bandwidth can sustain at good quality.

#### FPS (Frames Per Second)

| FPS | Use Case | Notes |
|---|---|---|
| 24 fps | Cinema, film | The standard for movies and most entertainment content |
| 25 fps | PAL regions (Europe) | Broadcast standard |
| 30 fps | NTSC regions (Americas, Japan) | Common for web video, vlogs |
| 48 fps | Some modern films | Peter Jackson's "The Hobbit" |
| 60 fps | Gaming, sports, screen recordings | Noticeably smoother motion |

**For streaming platforms**: Accept whatever FPS the source has. Do not change the frame rate during transcoding (it causes judder and sync issues). Encode the output at the same FPS as the input.

---

### 2.4 GOP Structure and Keyframes

#### What Problem Does GOP Solve?

A **GOP (Group of Pictures)** is the sequence of frames between two consecutive I-frames. GOP structure directly affects:

1. **Seeking**: Users can only seek to I-frames (keyframes). If your GOP is 10 seconds, seeking is only accurate to 10-second intervals (the player must decode from the nearest I-frame to the desired position).

2. **Segment alignment**: HLS/DASH segments must start at keyframe boundaries. If keyframes aren't placed at predictable intervals, segments will have variable durations, breaking adaptive bitrate switching.

3. **Compression efficiency**: Longer GOPs = better compression (more temporal redundancy is exploited). Shorter GOPs = more I-frames = larger file but better random access.

4. **Error recovery**: If a packet is lost during streaming, the decoder can recover at the next I-frame. Shorter GOPs = faster recovery from errors.

#### Production Settings

For a streaming platform, you want **fixed-interval keyframes aligned across all quality levels**:

```
GOP = 2 seconds (48 frames at 24fps, 60 frames at 30fps)

FFmpeg flags:
  -g 48          # GOP size in frames (for 24fps content: 48/24 = 2 seconds)
  -keyint_min 48 # Minimum GOP size (prevent short GOPs)
  -sc_threshold 0 # Disable scene-change keyframes (deterministic placement)
```

**Why `-sc_threshold 0` is critical**: By default, FFmpeg inserts keyframes at scene changes (cuts, fades). This is great for local playback but disastrous for streaming because:
- Keyframe positions vary between quality levels
- Segment boundaries no longer align
- The player cannot switch quality seamlessly mid-segment

With scene detection disabled, keyframes are placed at exactly every N frames across all quality renditions, ensuring perfect segment alignment.

---

### 2.5 Subtitle Formats

| Format | Extension | Features | Browser Support | Notes |
|---|---|---|---|---|
| **WebVTT** | `.vtt` | Styling, positioning, karaoke | Universal (via `<track>` element and HLS/DASH) | The standard for web streaming. Use this. |
| **SRT** | `.srt` | Basic timing + text only | Must convert to VTT for web | Simple and widely used for authoring. Convert to VTT for delivery. |
| **TTML/IMSC** | `.ttml`, `.xml` | Rich styling, regions, Ruby text | DASH, some HLS | Used by Netflix for complex subtitles (positioned captions, multiple regions). |
| **SSA/ASS** | `.ass` | Complex styling, animation, karaoke | Not supported natively | Used by anime community. Must burn in (hardcode) or convert to VTT. |
| **CEA-608/708** | Embedded in video | Legacy closed captions | Embedded in MPEG-TS | US broadcast standard. Extracted during transcoding and converted to VTT. |

**Implementation approach**:
1. Accept SRT, VTT, or TTML uploads
2. Convert all to WebVTT during processing (FFmpeg can do this)
3. Reference VTT files in HLS/DASH manifests
4. Serve from CDN alongside video segments

```
# FFmpeg: Convert SRT to WebVTT
ffmpeg -i subtitles.srt subtitles.vtt
```

**HLS manifest with subtitles:**
```m3u8
#EXTM3U
#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="English",DEFAULT=YES,
  AUTOSELECT=YES,FORCED=NO,LANGUAGE="en",URI="subtitles/en.m3u8"
#EXT-X-MEDIA:TYPE=SUBTITLES,GROUP-ID="subs",NAME="Spanish",DEFAULT=NO,
  AUTOSELECT=NO,FORCED=NO,LANGUAGE="es",URI="subtitles/es.m3u8"

#EXT-X-STREAM-INF:BANDWIDTH=2928000,RESOLUTION=1280x720,SUBTITLES="subs"
720p/playlist.m3u8
```

---

---

## Part 3: Streaming Technologies

---

### 3.1 Progressive Download

#### How It Works

Progressive download is the simplest approach: the browser downloads the entire video file from start to finish using a standard HTTP request, and playback begins as soon as enough data has been downloaded. The `<video>` element handles this natively.

```html
<video src="https://cdn.example.com/video.mp4" controls></video>
```

The browser sends a standard `GET` request. The server responds with the full MP4 file. The browser uses HTTP Range requests to seek:

```
GET /video.mp4 HTTP/1.1
Range: bytes=0-

HTTP/1.1 200 OK
Content-Type: video/mp4
Content-Length: 524288000
Accept-Ranges: bytes
```

For seeking:
```
GET /video.mp4 HTTP/1.1
Range: bytes=104857600-

HTTP/1.1 206 Partial Content
Content-Range: bytes 104857600-524287999/524288000
```

#### Critical MP4 Requirement: `moov` Atom Placement

An MP4 file has a `moov` atom (metadata block) that contains the index of all frames, their positions in the file, timing information, and codec parameters. Without the `moov` atom, the browser cannot parse the video.

**Problem**: By default, FFmpeg places the `moov` atom at the **end** of the file. This means the browser must download the entire file before it can even begin parsing and playing. For a 2 GB file, this is catastrophic.

**Solution**: Move the `moov` atom to the **beginning** of the file:

```bash
ffmpeg -i input.mp4 -c copy -movflags +faststart output.mp4
```

The `-movflags +faststart` flag rewrites the file with the `moov` atom before the `mdat` (media data) atom, enabling instant playback start.

#### Limitations

| Limitation | Impact |
|---|---|
| No adaptive quality | If the user's bandwidth drops, the video stalls. No automatic quality downgrade. |
| Full file download | The user downloads the entire file, even if they watch only 30 seconds. Wasted bandwidth and storage costs. |
| Single quality | You serve one resolution to everyone — waste bandwidth for mobile users on cellular, insufficient quality for users on fiber. |
| Poor scalability | Each user downloads a unique stream of the full file. CDN caching is less efficient because the entire file must be cached as one object. |
| Easy to download | Right-click → Save As. Trivially piratable. |
| No DRM | Cannot apply Widevine/FairPlay/PlayReady to progressive downloads. |

**Verdict**: Acceptable for prototyping or free, non-sensitive content. Unacceptable for any production platform that cares about quality, cost, or content protection.

---

### 3.2 HTTP Live Streaming (HLS)

#### Overview

HLS (HTTP Live Streaming) was created by Apple in 2009 and is the most widely supported adaptive streaming protocol. It works by breaking a video into small HTTP-downloadable files (segments) and serving a playlist (manifest) that describes the segments.

#### How It Works Internally

```
┌─────────────────────────────────────────────────────────────┐
│                    HLS Architecture                          │
│                                                             │
│  1. MASTER PLAYLIST (master.m3u8)                          │
│     Lists all available quality levels                      │
│                                                             │
│     ┌─────────────────────────────────────────────────┐     │
│     │ #EXTM3U                                         │     │
│     │ #EXT-X-STREAM-INF:BANDWIDTH=800000,             │     │
│     │   RESOLUTION=640x360                            │     │
│     │ 360p/playlist.m3u8                              │     │
│     │                                                 │     │
│     │ #EXT-X-STREAM-INF:BANDWIDTH=2800000,            │     │
│     │   RESOLUTION=1280x720                           │     │
│     │ 720p/playlist.m3u8                              │     │
│     │                                                 │     │
│     │ #EXT-X-STREAM-INF:BANDWIDTH=5000000,            │     │
│     │   RESOLUTION=1920x1080                          │     │
│     │ 1080p/playlist.m3u8                             │     │
│     └─────────────────────────────────────────────────┘     │
│                          │                                  │
│            ┌─────────────┼─────────────┐                    │
│            ▼             ▼             ▼                    │
│                                                             │
│  2. MEDIA PLAYLISTS (per quality level)                     │
│                                                             │
│     ┌──────────────┐ ┌──────────────┐ ┌──────────────┐     │
│     │360p/playlist │ │720p/playlist │ │1080p/playlist│     │
│     │              │ │              │ │              │     │
│     │#EXTM3U       │ │#EXTM3U       │ │#EXTM3U       │     │
│     │#EXT-X-VERSION│ │#EXT-X-VERSION│ │#EXT-X-VERSION│     │
│     │#EXT-X-TARGET-│ │#EXT-X-TARGET-│ │#EXT-X-TARGET-│     │
│     │DURATION:6    │ │DURATION:6    │ │DURATION:6    │     │
│     │#EXTINF:6.0,  │ │#EXTINF:6.0,  │ │#EXTINF:6.0,  │     │
│     │seg_000.ts    │ │seg_000.ts    │ │seg_000.ts    │     │
│     │#EXTINF:6.0,  │ │#EXTINF:6.0,  │ │#EXTINF:6.0,  │     │
│     │seg_001.ts    │ │seg_001.ts    │ │seg_001.ts    │     │
│     │...           │ │...           │ │...           │     │
│     │#EXT-X-ENDLIST│ │#EXT-X-ENDLIST│ │#EXT-X-ENDLIST│     │
│     └──────────────┘ └──────────────┘ └──────────────┘     │
│            │              │              │                   │
│            ▼              ▼              ▼                   │
│                                                             │
│  3. SEGMENTS (actual video data)                            │
│                                                             │
│     360p/seg_000.ts  720p/seg_000.ts  1080p/seg_000.ts     │
│     360p/seg_001.ts  720p/seg_001.ts  1080p/seg_001.ts     │
│     ...              ...              ...                   │
│                                                             │
│  Each segment: 2-6 seconds of video, independently          │
│  decodable (starts with a keyframe)                         │
└─────────────────────────────────────────────────────────────┘
```

#### Key HLS Features

1. **Adaptive Bitrate Streaming (ABR)**: The player monitors download speed and switches between quality levels segment-by-segment. If the network slows down, the next segment is fetched at a lower quality. If the network speeds up, quality improves.

2. **fMP4 Segments (Modern)**: HLS originally required MPEG-TS segments. Since 2016, HLS supports fMP4 segments with the `#EXT-X-MAP` tag. Use fMP4 for modern deployments.

3. **AES-128 Encryption**: HLS supports encrypting segments with AES-128-CBC. The key URL is included in the manifest. This is **not DRM** — the key is visible in the manifest. It prevents casual downloading but not determined pirates.

4. **DRM**: HLS with fMP4 segments supports FairPlay DRM (Apple) and Widevine DRM via Common Encryption (CENC).

5. **Subtitles**: WebVTT subtitles are referenced as separate media playlists.

6. **Multiple Audio Tracks**: Alternative audio tracks (languages, commentary) are referenced in the master playlist.

#### Browser Support

| Browser | Native HLS | HLS via MSE (HLS.js) |
|---|---|---|
| Safari (macOS/iOS) | ✅ Yes (`<video>` tag) | ✅ Also works |
| Chrome | ❌ No | ✅ Yes (HLS.js required) |
| Firefox | ❌ No | ✅ Yes (HLS.js required) |
| Edge | ❌ No | ✅ Yes (HLS.js required) |

**HLS.js** is the standard open-source library for HLS playback in non-Apple browsers. It uses the Media Source Extensions (MSE) API to feed video data to the browser's `<video>` element. It handles manifest parsing, segment downloading, quality switching, and buffer management.

---

### 3.3 MPEG-DASH (Dynamic Adaptive Streaming over HTTP)

#### Overview

DASH is an ISO standard (ISO/IEC 23009-1) for adaptive streaming. Unlike HLS (which is Apple's proprietary standard later adopted broadly), DASH was designed as an open, codec-agnostic, DRM-agnostic standard from the start.

#### How It Works

DASH uses an XML-based manifest called an **MPD (Media Presentation Description)** instead of HLS's `.m3u8` playlists.

```xml
<?xml version="1.0" encoding="UTF-8"?>
<MPD xmlns="urn:mpeg:dash:schema:mpd:2011"
     type="static"
     mediaPresentationDuration="PT1H23M45S"
     minBufferTime="PT2S"
     profiles="urn:mpeg:dash:profile:isoff-on-demand:2011">
  
  <Period duration="PT1H23M45S">
    <!-- Video Adaptation Set -->
    <AdaptationSet mimeType="video/mp4" segmentAlignment="true"
                   startWithSAP="1">
      
      <!-- 360p Representation -->
      <Representation id="360p" bandwidth="800000"
                      width="640" height="360" codecs="avc1.4d401e">
        <SegmentTemplate timescale="90000" duration="540000"
                         media="360p/segment_$Number$.m4s"
                         initialization="360p/init.mp4"/>
      </Representation>
      
      <!-- 720p Representation -->
      <Representation id="720p" bandwidth="2800000"
                      width="1280" height="720" codecs="avc1.4d401f">
        <SegmentTemplate timescale="90000" duration="540000"
                         media="720p/segment_$Number$.m4s"
                         initialization="720p/init.mp4"/>
      </Representation>
      
      <!-- 1080p Representation -->
      <Representation id="1080p" bandwidth="5000000"
                      width="1920" height="1080" codecs="avc1.640028">
        <SegmentTemplate timescale="90000" duration="540000"
                         media="1080p/segment_$Number$.m4s"
                         initialization="1080p/init.mp4"/>
      </Representation>
    </AdaptationSet>
    
    <!-- Audio Adaptation Set -->
    <AdaptationSet mimeType="audio/mp4" lang="en"
                   segmentAlignment="true">
      <Representation id="audio_en" bandwidth="128000"
                      codecs="mp4a.40.2" audioSamplingRate="48000">
        <SegmentTemplate timescale="48000" duration="288000"
                         media="audio/en/segment_$Number$.m4s"
                         initialization="audio/en/init.mp4"/>
      </Representation>
    </AdaptationSet>
    
    <!-- Subtitle Adaptation Set -->
    <AdaptationSet mimeType="text/vtt" lang="en">
      <Representation id="subs_en" bandwidth="1000">
        <BaseURL>subtitles/en.vtt</BaseURL>
      </Representation>
    </AdaptationSet>
  </Period>
</MPD>
```

#### DASH Concepts Mapped to HLS Equivalents

| DASH Term | HLS Equivalent | Description |
|---|---|---|
| MPD | Master Playlist (`.m3u8`) | Top-level manifest |
| Period | N/A (single period for VOD) | Time range within the presentation |
| AdaptationSet | N/A (implicit grouping) | Group of related representations (e.g., all video qualities) |
| Representation | `#EXT-X-STREAM-INF` variant | One quality level |
| Segment | `.ts` or `.m4s` file | One chunk of media data |
| Initialization Segment | `#EXT-X-MAP` | Codec initialization data (moov/ftyp atoms) |

#### Browser Support

| Browser | DASH via MSE (dash.js/Shaka Player) |
|---|---|
| Chrome | ✅ Yes |
| Firefox | ✅ Yes |
| Edge | ✅ Yes |
| Safari | ⚠️ Partial (MSE support since Safari 13, but some limitations) |

**dash.js** and **Shaka Player** (by Google) are the standard libraries for DASH playback.

---

### 3.4 HLS vs. DASH vs. Progressive — Full Comparison

| Feature | Progressive MP4 | HLS | MPEG-DASH |
|---|---|---|---|
| **Adaptive Bitrate** | ❌ No | ✅ Yes | ✅ Yes |
| **Segment-based** | ❌ No (single file) | ✅ Yes | ✅ Yes |
| **Standard** | N/A | Apple proprietary (widely adopted) | ISO standard |
| **Manifest format** | N/A | `.m3u8` (plaintext) | `.mpd` (XML) |
| **Segment format** | Single MP4 | `.ts` or `.m4s` (fMP4) | `.m4s` (fMP4) |
| **DRM support** | ❌ No | ✅ FairPlay, Widevine (with fMP4) | ✅ Widevine, PlayReady (CENC) |
| **Codec flexibility** | Any | H.264, HEVC, AV1 (with fMP4) | Any (codec-agnostic) |
| **Safari native** | ✅ Yes | ✅ Yes (native `<video>`) | ❌ Requires MSE library |
| **iOS native** | ✅ Yes | ✅ Yes | ❌ No MSE on iOS Safari |
| **Chrome/Firefox** | ✅ Yes | ✅ Yes (via HLS.js) | ✅ Yes (via dash.js) |
| **Live streaming** | ❌ No | ✅ Yes (sliding window) | ✅ Yes (dynamic MPD) |
| **Low latency** | N/A | ✅ LL-HLS (2-5s) | ✅ LL-DASH (2-5s) |
| **CDN caching** | ⚠️ Poor (large single file) | ✅ Excellent (small segments) | ✅ Excellent (small segments) |
| **Security** | ❌ Easily downloadable | ⚠️ AES-128 + DRM | ⚠️ CENC + DRM |
| **Player library needed** | ❌ No | ✅ HLS.js (non-Apple) | ✅ dash.js / Shaka Player |
| **Maturity** | Oldest | Very mature | Mature |
| **Cost of implementation** | Lowest | Medium | Medium-High |
| **Scalability** | Poor | Excellent | Excellent |
| **Seek performance** | ⚠️ Range requests | ✅ Segment-level | ✅ Segment-level |

#### What Should You Choose?

**For a new platform targeting web browsers with Django backend: Use HLS with fMP4 segments.**

Reasons:
1. **Universal playback**: Safari plays HLS natively. Chrome/Firefox/Edge use HLS.js (mature, well-maintained, 13K+ GitHub stars). One protocol covers all browsers.
2. **Future iOS support**: When you add mobile apps, iOS requires HLS. No additional server-side work needed.
3. **fMP4 segments**: If you later want to add DASH support (for Widevine DRM on Android apps), you can reuse the same segments and just generate an MPD manifest alongside the M3U8 manifests — zero re-encoding.
4. **DRM**: HLS with fMP4 supports both FairPlay (Safari/iOS) and Widevine (Chrome/Firefox/Android) via CENC.
5. **Ecosystem**: FFmpeg, Shaka Packager, AWS MediaConvert, and virtually every video tool supports HLS natively.

---

### 3.5 Adaptive Bitrate Streaming (ABR) — Deep Dive

#### What Problem Does It Solve?

Users have wildly different network conditions — and those conditions change during playback. A user on WiFi might have 50 Mbps initially, then switch to cellular with 2 Mbps, then enter an elevator with 0 Mbps. ABR ensures the best possible viewing experience across all these conditions.

#### How ABR Works

```
                    Available bandwidth
                    ────────────────────────────────────────▶
                    
Bitrate             50 Mbps    2 Mbps    0.5 Mbps   10 Mbps
Selected:           1080p      720p      360p       720p→1080p
                    
                    ┌──────┐ ┌──────┐ ┌──────┐ ┌──────┐
Segment fetch:      │1080p │ │720p  │ │360p  │ │720p  │
                    │seg 1 │ │seg 2 │ │seg 3 │ │seg 4 │
                    └──────┘ └──────┘ └──────┘ └──────┘
                    
Buffer level:       ████████ ██████   ███      ████████
                    (30s)    (20s)    (8s)     (25s)
                    
Quality to viewer:  High     Good     Low      Good→High
```

#### ABR Algorithms

| Algorithm | Description | Used By |
|---|---|---|
| **Throughput-based** | Estimates available bandwidth from recent segment download speeds. Selects the highest quality whose bitrate is below estimated bandwidth (with a safety margin, typically 0.7×). | HLS.js (default), most basic players |
| **Buffer-based (BBA)** | Ignores bandwidth estimates. Instead, maps the current buffer level directly to a quality level. Low buffer → low quality (safe). High buffer → high quality. Avoids the instability of bandwidth estimation. | Netflix (variant of BBA) |
| **Hybrid (BOLA)** | Combines buffer level and throughput data. Uses Lyapunov optimization to maximize QoE while minimizing rebuffering. | dash.js (default ABR) |
| **MPC (Model Predictive Control)** | Predicts future bandwidth and buffer levels using a model. Optimizes a multi-step lookahead to find the sequence of quality decisions that maximizes QoE. Complex but very effective. | Research, some Netflix variants |

**Key ABR Metrics:**

1. **Throughput estimate**: Exponential moving average of recent segment download speeds. More recent samples weighted more heavily.
2. **Buffer level**: How many seconds of video are buffered ahead of the current playback position.
3. **Startup behavior**: During startup, use a conservative strategy (start at low/medium quality) to minimize Time to First Frame. Upgrade aggressively once the buffer is healthy.
4. **Quality oscillation**: Frequent switching between quality levels is distracting. Good ABR algorithms have hysteresis — they require bandwidth to be sustainably higher before upgrading, and don't downgrade on a single slow segment.

---

### 3.6 Segment Generation and Delivery

#### Segment Size Tradeoffs

| Segment Duration | Advantages | Disadvantages |
|---|---|---|
| **2 seconds** | Fast quality switching, lower latency for live, less data wasted when user abandons | More HTTP requests, more CDN edge connections, more manifest entries, slightly worse compression (more keyframes) |
| **4 seconds** | Good balance | Good balance |
| **6 seconds** | Better compression, fewer HTTP requests, more efficient CDN caching | Slower quality adaptation, more data wasted on abandon |
| **10 seconds** | Best compression, fewest requests | Too slow for quality switching, poor user experience during network fluctuations |

**Industry standard: 4–6 seconds for VOD, 2–4 seconds for live streaming.**

**Apple's recommendation for HLS: 6 seconds for VOD.** Netflix uses 4-second segments. YouTube uses very short segments (2 seconds or even sub-second with chunked transfer).

#### How Segments Are Generated

During transcoding, FFmpeg produces segments directly:

```bash
# Generate HLS with fMP4 segments (modern approach)
ffmpeg -i input.mp4 \
  -c:v libx264 -b:v 2800k -maxrate 3200k -bufsize 5600k \
  -vf scale=1280:720 \
  -c:a aac -b:a 128k \
  -g 48 -keyint_min 48 -sc_threshold 0 \
  -f hls \
  -hls_time 6 \
  -hls_playlist_type vod \
  -hls_flags independent_segments \
  -hls_segment_type fmp4 \
  -hls_fmp4_init_filename init.mp4 \
  -hls_segment_filename "segment_%04d.m4s" \
  playlist.m3u8
```

**Key flags for fMP4:**
- `-hls_segment_type fmp4`: Generate fMP4 segments instead of MPEG-TS
- `-hls_fmp4_init_filename init.mp4`: Separate initialization segment (codec info)
- `-hls_flags independent_segments`: Each segment is independently decodable

#### Chunk Delivery Optimization

1. **HTTP/2 multiplexing**: Multiple segment requests over a single TCP connection. Reduces connection overhead.
2. **Preload hints**: HLS supports `#EXT-X-PRELOAD-HINT` to tell the player which segment to fetch next before the current one finishes playing.
3. **CDN edge caching**: Segments are immutable content. Set `Cache-Control: max-age=31536000, immutable` on segment files. The CDN caches them at the edge indefinitely.
4. **Manifest caching**: For VOD, manifests are also immutable. Cache them aggressively. For live, cache for 1 segment duration.
5. **Compression**: Manifests (`.m3u8`, `.mpd`) should be served with `Content-Encoding: gzip`. They're plain text and compress well. Segments are already compressed video data — do not gzip them.
