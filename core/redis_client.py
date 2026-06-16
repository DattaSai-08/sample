"""
Shared Redis client for the application (F-016).

Provides a single, shared Redis connection pool instead of creating
independent connections in views.py, serializers.py, and tasks.py.
"""
import redis
from django.conf import settings

redis_client = redis.from_url(
    getattr(settings, 'CELERY_BROKER_URL', 'redis://127.0.0.1:6379/0'),
    decode_responses=False
)
