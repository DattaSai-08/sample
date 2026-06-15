from rest_framework import serializers
from .models import Video, UserProgress

import redis
from django.conf import settings

redis_client = redis.from_url(getattr(settings, 'CELERY_BROKER_URL', 'redis://127.0.0.1:6379/0'))

class VideoSerializer(serializers.ModelSerializer):
    progress = serializers.SerializerMethodField()
    thumbnail_url = serializers.SerializerMethodField()

    class Meta:
        model = Video
        fields = ['id', 'title', 'description', 'course', 'status', 'duration', 'progress', 'created_at', 'visibility', 'width', 'height', 'thumbnail_url']

    def get_thumbnail_url(self, obj):
        # Auto-fallback logic
        key = obj.custom_thumbnail_key or obj.auto_thumbnail_key
        if key:
            return f"{settings.AWS_S3_ENDPOINT_URL}/{settings.AWS_STORAGE_BUCKET_NAME}/{key}"
        return None

    def get_progress(self, obj):
        request = self.context.get('request')
        if not request or not request.user.is_authenticated:
            return 0.0

        user_id = request.user.id
        progress_key = f"video_progress:{user_id}:{obj.id}"
        
        try:
            timestamp = redis_client.hget(progress_key, "timestamp")
            if timestamp:
                return float(timestamp.decode('utf-8'))
        except Exception:
            pass

        progress_obj = UserProgress.objects.filter(user_id=user_id, video=obj).first()
        if progress_obj:
            return progress_obj.timestamp
            
        return 0.0

class VideoUpdateSerializer(serializers.ModelSerializer):
    class Meta:
        model = Video
        fields = ['title', 'description', 'visibility', 'custom_thumbnail_key']

class UserProgressSerializer(serializers.ModelSerializer):
    video_id = serializers.PrimaryKeyRelatedField(
        queryset=Video.objects.all(), source='video', write_only=True
    )
    
    class Meta:
        model = UserProgress
        fields = ['video_id', 'timestamp']

    def create(self, validated_data):
        user = self.context['request'].user
        video = validated_data.pop('video')
        timestamp = validated_data.get('timestamp', 0)
        
        progress, created = UserProgress.objects.update_or_create(
            user=user, video=video,
            defaults={'timestamp': timestamp}
        )
        return progress
