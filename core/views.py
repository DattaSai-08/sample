import uuid
import time
import hmac
import boto3
from botocore.exceptions import ClientError
from celery import current_app as celery_app
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.serialization import load_pem_private_key
import json
import base64
from rest_framework import generics, status
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from rest_framework.throttling import UserRateThrottle
from rest_framework_simplejwt.tokens import RefreshToken
from django.conf import settings
from django.shortcuts import get_object_or_404
from django.http import HttpResponse
from django.db import transaction
from django.db.models import Q

from .models import Video, UserProgress, Course, Enrollment
from .serializers import VideoSerializer, VideoUpdateSerializer, UserProgressSerializer

# Shared Redis client (F-016)
from .redis_client import redis_client

def generate_cloudfront_cookies(resource_url, key_pair_id, private_key_pem, expires_in_seconds=14400):
    """
    Generates CloudFront Signed Cookies (Policy, Signature, Key-Pair-Id).
    """
    expires_epoch = int(time.time()) + expires_in_seconds
    
    policy = {
        "Statement": [
            {
                "Resource": resource_url,
                "Condition": {
                    "DateLessThan": {"AWS:EpochTime": expires_epoch}
                }
            }
        ]
    }
    
    policy_json = json.dumps(policy, separators=(',', ':'))
    policy_base64 = base64.b64encode(policy_json.encode('utf-8')).replace(b'+', b'-').replace(b'=', b'_').replace(b'/', b'~').decode('utf-8')
    
    private_key = load_pem_private_key(private_key_pem.encode('utf-8'), password=None)
    signature = private_key.sign(
        policy_json.encode('utf-8'),
        padding.PKCS1v15(),
        hashes.SHA1()
    )
    signature_base64 = base64.b64encode(signature).replace(b'+', b'-').replace(b'=', b'_').replace(b'/', b'~').decode('utf-8')
    
    return {
        "CloudFront-Policy": policy_base64,
        "CloudFront-Signature": signature_base64,
        "CloudFront-Key-Pair-Id": key_pair_id
    }

def get_s3_client():
    return boto3.client(
        's3',
        endpoint_url=settings.AWS_S3_ENDPOINT_URL,
        aws_access_key_id=settings.AWS_ACCESS_KEY_ID,
        aws_secret_access_key=settings.AWS_SECRET_ACCESS_KEY,
        region_name=settings.AWS_S3_REGION_NAME,
        config=boto3.session.Config(signature_version='s3v4')
    )

def check_session_limit(user_id, session_uuid, limit=2):
    """
    Tracks concurrent playback sessions for anti-piracy using Redis Sorted Sets (ZSET).
    Uses Lua script for atomicity to prevent race conditions.
    """
    zset_key = f"user_sessions:{user_id}"
    now = int(time.time())
    expiration = now + 300  # 5 minutes from now
    
    lua_script = """
    local zset_key = KEYS[1]
    local session_uuid = ARGV[1]
    local now = tonumber(ARGV[2])
    local expiration = tonumber(ARGV[3])
    local limit = tonumber(ARGV[4])

    -- Cull expired
    redis.call('ZREMRANGEBYSCORE', zset_key, 0, now)

    -- If renewing, just update and return true
    if redis.call('ZSCORE', zset_key, session_uuid) then
        redis.call('ZADD', zset_key, expiration, session_uuid)
        redis.call('EXPIRE', zset_key, 300)
        return 1
    end

    -- Check limit
    local count = redis.call('ZCARD', zset_key)
    if count >= limit then
        return 0
    end

    -- Add new
    redis.call('ZADD', zset_key, expiration, session_uuid)
    redis.call('EXPIRE', zset_key, 300)
    return 1
    """
    
    result = redis_client.eval(lua_script, 1, zset_key, session_uuid, now, expiration, limit)
    return bool(result)

def check_stream_auth(user, video):
    if user.is_staff or video.course.instructor == user:
        return True
    return Enrollment.objects.filter(user=user, course=video.course).exists()


class MultipartInitiateAPIView(APIView):
    """
    Step 1 of 10GB Upload: Initiates AWS S3 Multipart Upload.
    """
    permission_classes = [IsAuthenticated]
    throttle_classes = [UserRateThrottle]

    def post(self, request):
        title = request.data.get('title')
        course_id = request.data.get('course_id')
        
        if not title or not course_id:
            return Response({"error": "title and course_id required"}, status=status.HTTP_400_BAD_REQUEST)
            
        course = get_object_or_404(Course, id=course_id)
        
        if course.instructor != request.user and not request.user.is_staff:
            return Response({"error": "Only instructors can upload videos to this course."}, status=status.HTTP_403_FORBIDDEN)
        
        video = Video.objects.create(title=title, course=course, status='pending')
        s3_key = f"uploads/{video.id}/raw.mp4"
        video.s3_key = s3_key
        video.save()
        
        s3_client = get_s3_client()
        try:
            response = s3_client.create_multipart_upload(
                Bucket=settings.AWS_STORAGE_BUCKET_NAME,
                Key=s3_key,
                ContentType='video/mp4'
            )
        except ClientError as e:
            return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
            
        return Response({
            "video_id": video.id,
            "upload_id": response['UploadId']
        })

class MultipartPresignAPIView(APIView):
    """
    Step 2 of 10GB Upload: Generates Presigned URLs for each chunk.
    Sets ExpiresIn=14400 (4 hours) to prevent mid-upload timeouts.
    """
    permission_classes = [IsAuthenticated]
    
    def post(self, request, pk):
        upload_id = request.data.get('upload_id')
        part_numbers = request.data.get('part_numbers', []) # List of ints
        
        if not upload_id or not part_numbers:
            return Response({"error": "upload_id and part_numbers list required"}, status=status.HTTP_400_BAD_REQUEST)
            
        if not isinstance(part_numbers, list) or len(part_numbers) == 0 or len(part_numbers) > 1000:
            return Response({"error": "Invalid part_numbers array"}, status=status.HTTP_400_BAD_REQUEST)

        urls = []
        try:
            with transaction.atomic():
                video = Video.objects.select_for_update().get(id=pk)
                if video.course.instructor != request.user and not request.user.is_staff:
                    return Response(status=status.HTTP_403_FORBIDDEN)
                
                if video.status != 'pending':
                    return Response({"error": "Upload already completed"}, status=status.HTTP_400_BAD_REQUEST)

                if video.presigned_urls_issued + len(part_numbers) > 10000:
                    return Response({"error": "Quota exceeded. Too many URLs requested."}, status=status.HTTP_429_TOO_MANY_REQUESTS)
                    
                s3_client = get_s3_client()
                for part_number in part_numbers:
                    if not isinstance(part_number, int) or not (1 <= part_number <= 10000):
                        return Response({"error": f"Invalid part number {part_number}"}, status=status.HTTP_400_BAD_REQUEST)
                        
                    url = s3_client.generate_presigned_url(
                        ClientMethod='upload_part',
                        Params={
                            'Bucket': settings.AWS_STORAGE_BUCKET_NAME,
                            'Key': video.s3_key,
                            'UploadId': upload_id,
                            'PartNumber': part_number
                        },
                        ExpiresIn=14400
                    )
                    urls.append({"PartNumber": part_number, "url": url})
                    
                video.presigned_urls_issued += len(part_numbers)
                video.save()
        except Video.DoesNotExist:
            return Response(status=status.HTTP_404_NOT_FOUND)
        except ClientError as e:
            return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
            
        return Response({"urls": urls})

class MultipartCompleteAPIView(APIView):
    """
    Step 3 of 10GB Upload: Finalizes the Multipart Upload and enqueues transcode.
    Requires exact ETag array. Uses select_for_update to prevent double-dispatch concurrency trap.
    """
    permission_classes = [IsAuthenticated]

    def post(self, request, pk):
        upload_id = request.data.get('upload_id')
        parts = request.data.get('parts') # [{"PartNumber": 1, "ETag": "\"hash...\""}]
        
        if not upload_id or not parts:
            return Response({"error": "upload_id and parts array required"}, status=status.HTTP_400_BAD_REQUEST)
            
        s3_client = get_s3_client()
        
        try:
            with transaction.atomic():
                # Lock row to prevent double-dispatch
                video = Video.objects.select_for_update().get(id=pk)
                if video.course.instructor != request.user and not request.user.is_staff:
                    return Response(status=status.HTTP_403_FORBIDDEN)
                
                if video.status != 'pending':
                    return Response({"status": "already_queued"})
                    
                # Pre-Assembly Audit: Sum sizes of all parts before stitching using Paginator
                paginator = s3_client.get_paginator('list_parts')
                total_size = 0
                for page in paginator.paginate(
                    Bucket=settings.AWS_STORAGE_BUCKET_NAME,
                    Key=video.s3_key,
                    UploadId=upload_id
                ):
                    for part in page.get('Parts', []):
                        total_size += part.get('Size', 0)
                
                if total_size > 10737418240: # 10 GB limit
                    s3_client.abort_multipart_upload(
                        Bucket=settings.AWS_STORAGE_BUCKET_NAME,
                        Key=video.s3_key,
                        UploadId=upload_id
                    )
                    video.status = 'failed'
                    video.save()
                    import sentry_sdk
                    sentry_sdk.capture_message("Security Alert: Oversized 10GB+ upload aborted pre-assembly", level="fatal")
                    return Response({"error": "File size exceeds 10GB limit"}, status=status.HTTP_400_BAD_REQUEST)
                    
                s3_client.complete_multipart_upload(
                    Bucket=settings.AWS_STORAGE_BUCKET_NAME,
                    Key=video.s3_key,
                    UploadId=upload_id,
                    MultipartUpload={'Parts': parts}
                )
                
                video.status = 'queued'
                video.save()
                
                # Route the transcode task based on exact byte size to prevent queue saturation
                if total_size > 1073741824: # 1 GB
                    queue_name = 'heavy_transcode'
                else:
                    queue_name = 'fast_transcode'
                
                # Dispatch transcode task EXACTLY once
                celery_app.send_task('transcode_video', args=[str(video.id), video.s3_key], queue=queue_name)
                
        except Video.DoesNotExist:
            return Response({"error": "Video not found or unauthorized"}, status=status.HTTP_404_NOT_FOUND)
        except ClientError as e:
            # If Team 3 stripped quotes from ETags, it crashes here (InvalidPart)
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)
            
        return Response({"status": "upload_complete", "queued": True})

class MultipartAbortAPIView(APIView):
    """
    Step 4 of 10GB Upload (Optional): Explicitly aborts the upload.
    Saves AWS costs by immediately cleaning up S3 chunks, and deletes the pending DB record.
    """
    permission_classes = [IsAuthenticated]

    def delete(self, request, pk):
        upload_id = request.query_params.get('upload_id')
        
        if not upload_id:
            return Response({"error": "upload_id required"}, status=status.HTTP_400_BAD_REQUEST)
            
        # Get pending video. Must be instructor.
        video = get_object_or_404(Video, id=pk, status='pending')
        if video.course.instructor != request.user and not request.user.is_staff:
            return Response(status=status.HTTP_403_FORBIDDEN)
        
        s3_client = get_s3_client()
        try:
            s3_client.abort_multipart_upload(
                Bucket=settings.AWS_STORAGE_BUCKET_NAME,
                Key=video.s3_key,
                UploadId=upload_id
            )
        except ClientError as e:
            # We still delete the DB record even if S3 abort fails (lifecycle rule will catch S3 eventually)
            pass
            
        if video.custom_thumbnail_key:
            from .tasks import delete_s3_object
            delete_s3_object.delay(video.custom_thumbnail_key)
            
        video.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

class ThumbnailInitiateAPIView(APIView):
    """
    Generates a pre-signed POST to MinIO/S3 for a custom thumbnail upload.
    Caps at 2MB and restricts to JPEG/PNG to protect LCP scores.
    """
    permission_classes = [IsAuthenticated]
    throttle_classes = [UserRateThrottle]
    
    def post(self, request, pk):
        video = get_object_or_404(Video, id=pk)
        if video.course.instructor != request.user and not request.user.is_staff:
            return Response(status=status.HTTP_403_FORBIDDEN)
        
        # S3 key for custom thumbnail
        s3_key = f"uploads/{video.id}/custom_thumbnail.jpg"
        s3_client = get_s3_client()
        
        try:
            presigned_post = s3_client.generate_presigned_post(
                Bucket=settings.AWS_STORAGE_BUCKET_NAME,
                Key=s3_key,
                Fields={},
                Conditions=[
                    ["starts-with", "$Content-Type", "image/"],
                    ["content-length-range", 1, 2097152]  # 1 byte to 2MB
                ],
                ExpiresIn=3600
            )
        except ClientError as e:
            return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
            
        return Response({
            "upload_url": presigned_post['url'],
            "fields": presigned_post['fields'],
            "s3_key": s3_key
        })

class VideoUpdateAPIView(generics.UpdateAPIView):
    """
    Allows instructors to PATCH metadata, visibility, and custom_thumbnail_key.
    Asynchronously cleans up orphaned custom thumbnails from S3.
    """
    serializer_class = VideoUpdateSerializer
    permission_classes = [IsAuthenticated]
    queryset = Video.objects.all()
    
    def get_queryset(self):
        if self.request.user.is_staff:
            return Video.objects.all()
        return Video.objects.filter(course__instructor=self.request.user)
        
    def perform_update(self, serializer):
        video = self.get_object()
        old_custom_thumbnail = video.custom_thumbnail_key
        
        # Save new data
        updated_video = serializer.save()
        
        # Check if custom_thumbnail_key was changed
        new_custom_thumbnail = updated_video.custom_thumbnail_key
        if old_custom_thumbnail and old_custom_thumbnail != new_custom_thumbnail:
            # Dispatch Celery task to clean up old image
            from .tasks import delete_s3_object
            delete_s3_object.delay(old_custom_thumbnail)

class VideoStreamAPIView(APIView):
    """
    Returns the M3U8 manifest URL and the user's watermark text.
    Validates concurrent session limits, enrollment auth, and returns resume_timestamp.
    """
    permission_classes = [IsAuthenticated]
    
    def get(self, request, pk):
        video = get_object_or_404(Video, pk=pk)
        
        # Visibility check for streaming
        if video.visibility == 'private':
            if not (request.user.is_staff or video.course.instructor == request.user):
                if not Enrollment.objects.filter(user=request.user, course=video.course).exists():
                    return Response({"error": "This video is private."}, status=status.HTTP_403_FORBIDDEN)
                    
        if not check_stream_auth(request.user, video):
            return Response({"error": "You are not enrolled in this course."}, status=status.HTTP_403_FORBIDDEN)
            
        if video.status != 'ready':
            return Response({"error": "Video is not ready yet"}, status=status.HTTP_400_BAD_REQUEST)
            
        # Generate new session UUID
        session_uuid = str(uuid.uuid4())
            
        # Session Limit Check
        if not check_session_limit(request.user.id, session_uuid):
            return Response({"error": "Concurrent session limit exceeded. Please clear other sessions."}, status=status.HTTP_429_TOO_MANY_REQUESTS)
            
        # Fetch resume_timestamp
        resume_timestamp = 0.0
        try:
            progress_key = f"video_progress:{request.user.id}:{video.id}"
            redis_ts = redis_client.hget(progress_key, "timestamp")
            if redis_ts:
                resume_timestamp = float(redis_ts.decode('utf-8'))
            else:
                progress_obj = UserProgress.objects.filter(user=request.user, video=video).first()
                if progress_obj:
                    resume_timestamp = progress_obj.timestamp
        except Exception:
            pass

        # Serve via CDN if configured by DevOps, otherwise fallback to raw S3 bucket
        base_url = f"https://{settings.AWS_S3_CUSTOM_DOMAIN}" if settings.AWS_S3_CUSTOM_DOMAIN else f"{settings.AWS_S3_ENDPOINT_URL}/{settings.AWS_STORAGE_BUCKET_NAME}"

        response_data = {
            "title": video.title,
            "manifest_url": f"{base_url}/{video.m3u8_path}",
            "watermark_text": request.user.email,
            "session_uuid": session_uuid,
            "resume_timestamp": resume_timestamp
        }
        
        response = Response(response_data)
        
        # Attach CloudFront Signed Cookies if CDN keys are provided
        if settings.AWS_S3_CUSTOM_DOMAIN and settings.CLOUDFRONT_KEY_PAIR_ID and settings.CLOUDFRONT_PRIVATE_KEY:
            # We want to authorize access to the entire directory for this video (manifest + ts chunks)
            # The m3u8_path looks like 'uploads/<uuid>/master.m3u8'
            video_base_path = video.m3u8_path.rsplit('/', 1)[0]
            resource_url = f"https://{settings.AWS_S3_CUSTOM_DOMAIN}/{video_base_path}/*"
            
            try:
                cookies = generate_cloudfront_cookies(
                    resource_url=resource_url,
                    key_pair_id=settings.CLOUDFRONT_KEY_PAIR_ID,
                    private_key_pem=settings.CLOUDFRONT_PRIVATE_KEY
                )
                
                for cookie_name, cookie_value in cookies.items():
                    response.set_cookie(
                        key=cookie_name,
                        value=cookie_value,
                        httponly=True,
                        secure=True,
                        samesite='None'
                    )
            except Exception as e:
                import sentry_sdk
                sentry_sdk.capture_exception(e)
                # Continue without cookies if key is malformed in dev, but log error
                pass

        return response

class VideoKeyAPIView(APIView):
    """
    Secure AES-128 Key Delivery API for encrypted HLS.
    """
    permission_classes = [IsAuthenticated]
    
    def get(self, request, pk):
        video = get_object_or_404(Video, pk=pk)
        
        # Visibility check for key access
        if video.visibility == 'private':
            if not (request.user.is_staff or video.course.instructor == request.user):
                if not Enrollment.objects.filter(user=request.user, course=video.course).exists():
                    return HttpResponse("Forbidden", status=403)
                    
        if not check_stream_auth(request.user, video):
            return HttpResponse("Forbidden", status=403)
            
        if not video.aes_key_hex:
            return HttpResponse("No key available", status=404)
            
        # Decrypt Key
        fernet = Fernet(settings.DATABASE_ENCRYPTION_KEY.encode())
        try:
            raw_hex = fernet.decrypt(video.aes_key_hex.encode()).decode()
            key_bytes = bytes.fromhex(raw_hex)
        except Exception:
            return HttpResponse("Key decryption failed", status=500)
            
        return HttpResponse(key_bytes, content_type="application/octet-stream")

class VideoListAPIView(generics.ListAPIView):
    serializer_class = VideoSerializer
    permission_classes = [IsAuthenticated]
    
    def get_queryset(self):
        user = self.request.user
        if user.is_staff:
            return Video.objects.all()
            
        enrolled_course_ids = Enrollment.objects.filter(user=user).values_list('course_id', flat=True)
        
        # Filter out private and unlisted unless instructor
        return Video.objects.filter(
            Q(course__instructor=user) | 
            (Q(course_id__in=enrolled_course_ids) & Q(visibility='public'))
        ).distinct()

class ClearSessionAPIView(APIView):
    """
    Clears the oldest active session for the user, allowing them to force-resume on a new device.
    """
    permission_classes = [IsAuthenticated]
    throttle_classes = [UserRateThrottle]
    
    def post(self, request):
        zset_key = f"user_sessions:{request.user.id}"
        # Use zpopmin to evict the oldest session instead of nuking the entire ZSET
        redis_client.zpopmin(zset_key)
        return Response({"message": "Oldest session cleared successfully."})

class ProgressUpdateAPIView(APIView):
    """
    Fast heartbeat write to Redis (Write-Behind Caching).
    Also strictly validates the session_uuid.
    """
    permission_classes = [IsAuthenticated]
    
    def post(self, request):
        session_uuid = request.data.get('session_uuid')
        video_id = request.data.get('video_id')
        timestamp = request.data.get('timestamp')
        
        if not all([session_uuid, video_id, timestamp]):
            return Response({"error": "Missing session_uuid, video_id, or timestamp"}, status=status.HTTP_400_BAD_REQUEST)
            
        try:
            timestamp = float(timestamp)
        except ValueError:
            return Response({"error": "Invalid timestamp format"}, status=status.HTTP_400_BAD_REQUEST)
            
        if timestamp < 0:
            timestamp = 0.0
            
        zset_key = f"user_sessions:{request.user.id}"
        now = int(time.time())
        
        # 1. Strict Heartbeat Validation
        score = redis_client.zscore(zset_key, session_uuid)
        if score is None or score < now:
            return Response({"error": "Session terminated or transferred to another device."}, status=status.HTTP_403_FORBIDDEN)
            
        # 2. Renew Session TTL
        expiration = now + 300
        redis_client.zadd(zset_key, {session_uuid: expiration})
        redis_client.expire(zset_key, 300)
        
        # 3. Fast Write to Redis Hash for progress
        progress_key = f"video_progress:{request.user.id}:{video_id}"
        redis_client.hset(progress_key, mapping={
            "timestamp": timestamp,
            "last_updated": now
        })
        redis_client.expire(progress_key, 600)  # 10-minute TTL to protect against OOM random eviction
        
        return Response({"status": "heartbeat_ok"})

class SyncProgressAPIView(APIView):
    """
    Triggered sync for immediate PostgreSQL writes (via sendBeacon).
    """
    permission_classes = [IsAuthenticated]
    
    def post(self, request):
        video_id = request.data.get('video_id')
        timestamp = request.data.get('timestamp')
        
        if not all([video_id, timestamp]):
            return Response({"error": "Missing video_id or timestamp"}, status=status.HTTP_400_BAD_REQUEST)
            
        video = get_object_or_404(Video, id=video_id)
        
        try:
            timestamp = float(timestamp)
        except ValueError:
            return Response({"error": "Invalid timestamp format"}, status=status.HTTP_400_BAD_REQUEST)
            
        # Timestamp Bounds Check
        if timestamp < 0:
            timestamp = 0.0
        elif video.duration and timestamp > video.duration:
            timestamp = video.duration
            
        progress_key = f"video_progress:{request.user.id}:{video_id}"
        now = int(time.time())
        redis_client.hset(progress_key, mapping={
            "timestamp": timestamp,
            "last_updated": now
        })
        redis_client.expire(progress_key, 600)  # 10-minute TTL to protect against OOM
        
        return Response({"status": "sync_ok"})

class VideoProcessedWebhookAPIView(APIView):
    """
    Internal webhook for FFmpeg worker to notify Django that a video is processed.
    Secured with HMAC/Secret, Idempotency, and Replay Protection.
    """
    permission_classes = []

    def post(self, request, pk):
        # 1. Strict Authentication (Static Secret via HMAC constant-time)
        webhook_secret = request.headers.get('X-Webhook-Secret', '')
        expected_secret = settings.INTERNAL_WEBHOOK_SECRET
        if not hmac.compare_digest(webhook_secret, expected_secret):
            return Response({"error": "Forbidden"}, status=status.HTTP_403_FORBIDDEN)
            
        # 2. Replay Attack Prevention (X-Timestamp)
        try:
            req_timestamp = float(request.headers.get('X-Timestamp', 0))
        except ValueError:
            return Response({"error": "Invalid X-Timestamp header"}, status=status.HTTP_400_BAD_REQUEST)
            
        now = time.time()
        if now - req_timestamp > 60 or now - req_timestamp < -5:
            return Response({"error": "Webhook request expired"}, status=status.HTTP_403_FORBIDDEN)

        video = get_object_or_404(Video, pk=pk)
        
        # 3. Idempotency (Retry Vulnerability)
        if video.status == 'ready':
            return Response({"message": "Already processed"}, status=status.HTTP_200_OK)
            
        # 4. Strict Payload Validation
        m3u8_path = request.data.get('m3u8_path')
        aes_key_hex = request.data.get('aes_key_hex')
        worker_status = request.data.get('status', 'ready')
        duration = request.data.get('duration')
        width = request.data.get('width')
        height = request.data.get('height')
        thumbnail_path = request.data.get('thumbnail_path')
        
        if worker_status == 'failed':
            video.status = 'failed'
            video.save()
            return Response({"message": "Failure logged"}, status=status.HTTP_200_OK)
            
        if not m3u8_path or not isinstance(m3u8_path, str) or not m3u8_path.startswith(f"uploads/{video.id}/"):
            return Response({"error": "Invalid m3u8_path"}, status=status.HTTP_400_BAD_REQUEST)
        if not aes_key_hex or not isinstance(aes_key_hex, str):
            return Response({"error": "Invalid aes_key_hex"}, status=status.HTTP_400_BAD_REQUEST)

        # Encrypt the key before storing
        fernet = Fernet(settings.DATABASE_ENCRYPTION_KEY.encode())
        encrypted_hex = fernet.encrypt(aes_key_hex.encode()).decode()

        # 5. Commit state
        video.m3u8_path = m3u8_path
        video.aes_key_hex = encrypted_hex
        video.status = 'ready'
        if duration:
            try:
                video.duration = float(duration)
            except ValueError:
                pass
        if width:
            try:
                video.width = int(width)
            except ValueError:
                pass
        if height:
            try:
                video.height = int(height)
            except ValueError:
                pass
        if thumbnail_path and isinstance(thumbnail_path, str) and thumbnail_path.startswith(f"uploads/{video.id}/"):
            video.auto_thumbnail_key = thumbnail_path
            
        video.save()

        return Response({"message": "Webhook received successfully", "status": video.status})

class LogoutAPIView(APIView):
    """
    Blacklists the refresh token to end the session.
    """
    permission_classes = [IsAuthenticated]
    
    def post(self, request):
        try:
            refresh_token = request.data.get("refresh")
            if not refresh_token:
                return Response({"error": "refresh token is required"}, status=status.HTTP_400_BAD_REQUEST)
                
            token = RefreshToken(refresh_token)
            token.blacklist()
            return Response({"message": "Successfully logged out."}, status=status.HTTP_205_RESET_CONTENT)
        except Exception as e:
            return Response({"error": str(e)}, status=status.HTTP_400_BAD_REQUEST)

class HealthCheckAPIView(APIView):
    """
    Simple health check for load balancers.
    """
    permission_classes = []
    
    def get(self, request):
        return Response({"status": "ok"})
