from django.urls import path
from .views import (
    VideoListAPIView, 
    ProgressUpdateAPIView,
    MultipartInitiateAPIView,
    MultipartPresignAPIView,
    MultipartCompleteAPIView,
    MultipartAbortAPIView,
    ThumbnailInitiateAPIView,
    VideoUpdateAPIView,
    VideoStreamAPIView,
    VideoKeyAPIView,
    VideoProcessedWebhookAPIView,
    ClearSessionAPIView,
    SyncProgressAPIView,
    LogoutAPIView,
    HealthCheckAPIView
)

urlpatterns = [
    path('videos/', VideoListAPIView.as_view(), name='video-list'),
    path('videos/<uuid:pk>/', VideoUpdateAPIView.as_view(), name='video-update'),
    path('videos/upload/multipart/initiate/', MultipartInitiateAPIView.as_view(), name='upload-multipart-initiate'),
    path('videos/<uuid:pk>/upload/multipart/presign/', MultipartPresignAPIView.as_view(), name='upload-multipart-presign'),
    path('videos/<uuid:pk>/upload/multipart/complete/', MultipartCompleteAPIView.as_view(), name='upload-multipart-complete'),
    path('videos/<uuid:pk>/upload/multipart/abort/', MultipartAbortAPIView.as_view(), name='upload-multipart-abort'),
    path('videos/<uuid:pk>/thumbnail/initiate/', ThumbnailInitiateAPIView.as_view(), name='thumbnail-initiate'),
    path('videos/<uuid:pk>/stream/', VideoStreamAPIView.as_view(), name='video-stream'),
    path('videos/<uuid:pk>/key/', VideoKeyAPIView.as_view(), name='video-key'),
    path('videos/<uuid:pk>/webhook/processed/', VideoProcessedWebhookAPIView.as_view(), name='video-webhook'),
    path('progress/', ProgressUpdateAPIView.as_view(), name='progress-update'),
    path('progress/sync/', SyncProgressAPIView.as_view(), name='progress-sync'),
    path('sessions/clear/', ClearSessionAPIView.as_view(), name='session-clear'),
    path('token/blacklist/', LogoutAPIView.as_view(), name='token-blacklist'),
    path('health/', HealthCheckAPIView.as_view(), name='health-check'),
]
