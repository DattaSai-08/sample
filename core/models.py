from django.db import models
from django.contrib.auth.models import AbstractUser

class User(AbstractUser):
    pass

class Course(models.Model):
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True, null=True)
    instructor = models.ForeignKey(User, on_delete=models.CASCADE, related_name='courses')

    def __str__(self):
        return self.title

import uuid

class Video(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True, null=True)
    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('queued', 'Queued'),
        ('processing', 'Processing'),
        ('ready', 'Ready'),
        ('failed', 'Failed'),
    ]
    VISIBILITY_CHOICES = [
        ('public', 'Public'),
        ('private', 'Private'),
        ('unlisted', 'Unlisted'),
    ]
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name='videos')
    visibility = models.CharField(max_length=20, choices=VISIBILITY_CHOICES, default='private', db_index=True)
    m3u8_path = models.CharField(max_length=1024, blank=True, null=True, help_text="Path to the master.m3u8 file")
    s3_key = models.CharField(max_length=1024, blank=True, null=True, help_text="S3 key for the raw uploaded video")
    aes_key_hex = models.CharField(max_length=255, blank=True, null=True, help_text="Encrypted AES-128 key in hex")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    duration = models.FloatField(blank=True, null=True, help_text="Duration in seconds")
    width = models.IntegerField(blank=True, null=True, help_text="Video width in pixels")
    height = models.IntegerField(blank=True, null=True, help_text="Video height in pixels")
    auto_thumbnail_key = models.CharField(max_length=1024, blank=True, null=True, help_text="S3 key for FFmpeg auto-generated thumbnail")
    custom_thumbnail_key = models.CharField(max_length=1024, blank=True, null=True, help_text="S3 key for instructor custom thumbnail")
    presigned_urls_issued = models.IntegerField(default=0, help_text="Number of presigned URLs issued for this video upload")
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.title

class UserProgress(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='progress')
    video = models.ForeignKey(Video, on_delete=models.CASCADE, related_name='progress')
    timestamp = models.FloatField(default=0.0, help_text="Current playback timestamp in seconds")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ('user', 'video')

    def __str__(self):
        return f"{self.user.username} - {self.video.title} ({self.timestamp}s)"

class Enrollment(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='enrollments')
    course = models.ForeignKey(Course, on_delete=models.CASCADE, related_name='enrollments')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('user', 'course')

    def __str__(self):
        return f"{self.user.username} enrolled in {self.course.title}"
