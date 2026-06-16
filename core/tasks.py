from celery import shared_task
from django.core.cache import cache
from django.conf import settings
from django.contrib.auth import get_user_model
from django.utils import timezone
import datetime
import boto3
from botocore.exceptions import ClientError
import sentry_sdk

from .models import Video, UserProgress

# Shared Redis client (F-016)
from .redis_client import redis_client

User = get_user_model()

@shared_task
def flush_video_progress_to_db():
    """
    Scans Redis for all video_progress keys and bulk updates PostgreSQL.
    Runs asynchronously via Celery Beat to protect DB I/O.
    """
    try:
        # Use SCAN to safely iterate over progress keys in background task
        cursor = 0  # F-018: Must be integer, not string
        progress_data = {}
    
        # Lua script for atomic read-and-delete to prevent race conditions
        read_and_delete_script = """
        local data = redis.call('HGETALL', KEYS[1])
        if #data > 0 then
            redis.call('DEL', KEYS[1])
        end
        return data
        """
        
        while True:
            cursor, keys = redis_client.scan(cursor=cursor, match='video_progress:*', count=100)
            for key in keys:
                key_str = key.decode('utf-8')
                parts = key_str.split(':')
                if len(parts) != 3:
                    continue
                _, user_id, video_id = parts
                
                # Atomically get the hash data and delete the key
                raw_data = redis_client.eval(read_and_delete_script, 1, key)
                
                if not raw_data:
                    continue
                    
                # raw_data from HGETALL via Lua comes as a flat list: [key1, val1, key2, val2]
                data = {raw_data[i]: raw_data[i+1] for i in range(0, len(raw_data), 2)}
                
                if b'timestamp' in data:
                    timestamp = float(data[b'timestamp'].decode('utf-8'))
                    
                    if user_id not in progress_data:
                        progress_data[user_id] = {}
                    progress_data[user_id][video_id] = timestamp
            
            if cursor == 0:
                break
                
        # Bulk write to DB
        for user_id, videos in progress_data.items():
            user = User.objects.filter(id=user_id).first()
            if not user:
                continue
                
            for video_id, timestamp in videos.items():
                video = Video.objects.filter(id=video_id).first()
                if not video:
                    continue
                    
                UserProgress.objects.update_or_create(
                    user=user,
                    video=video,
                    defaults={'timestamp': timestamp}
                )
        return f"Progress Flushed for {len(progress_data)} users"
    except Exception as e:
        sentry_sdk.capture_exception(e)
        raise e

@shared_task(bind=True)
def delete_s3_object(self, s3_key):
    """
    Asynchronously deletes an object from S3 to prevent orphaned files.
    """
    if not s3_key:
        return
        
    s3_client = boto3.client(
        's3',
        endpoint_url=settings.AWS_S3_ENDPOINT_URL,
        aws_access_key_id=settings.AWS_ACCESS_KEY_ID,
        aws_secret_access_key=settings.AWS_SECRET_ACCESS_KEY,
        region_name=settings.AWS_S3_REGION_NAME,
        config=boto3.session.Config(signature_version='s3v4')
    )
    
    try:
        s3_client.delete_object(
            Bucket=settings.AWS_STORAGE_BUCKET_NAME,
            Key=s3_key
        )
        return f"Deleted {s3_key}"
    except ClientError as e:
        sentry_sdk.capture_exception(e)
        self.retry(exc=e, countdown=60, max_retries=3)

@shared_task
def purge_abandoned_videos():
    """
    Garbage collection for PostgreSQL. Deletes Video records that have been stuck
    in 'pending' for more than 3 days, matching the S3 Lifecycle rule.
    """
    try:
        threshold = timezone.now() - datetime.timedelta(days=3)
        # Find abandoned videos
        abandoned = Video.objects.filter(status='pending', created_at__lt=threshold)
        count = abandoned.count()
        if count > 0:
            for video in abandoned:
                # S3 Lifecycle rule handles the un-assembled multipart chunks, but we must delete the custom thumbnail
                if video.custom_thumbnail_key:
                    delete_s3_object.delay(video.custom_thumbnail_key)
            abandoned.delete()
        return f"Purged {count} abandoned video records"
    except Exception as e:
        sentry_sdk.capture_exception(e)
        raise e
