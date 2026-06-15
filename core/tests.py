from django.test import TestCase
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient
from .models import User, Course, Video, UserProgress

class CoreAppTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user(username='testuser', password='testpassword')
        self.client.force_authenticate(user=self.user)

        self.course = Course.objects.create(title="Django Mastery", instructor=self.user)
        self.video = Video.objects.create(
            title="Intro to Django",
            course=self.course,
            m3u8_path="/media/videos/1/master.m3u8"
        )

    def test_video_list(self):
        url = reverse('video-list')
        response = self.client.get(url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(response.data), 1)
        self.assertEqual(response.data[0]['title'], "Intro to Django")

    def test_progress_update_creates_new(self):
        url = reverse('progress-update')
        data = {'video_id': self.video.id, 'timestamp': 15.5}
        response = self.client.post(url, data, format='json')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        
        progress = UserProgress.objects.get(user=self.user, video=self.video)
        self.assertEqual(progress.timestamp, 15.5)

    def test_progress_update_modifies_existing(self):
        UserProgress.objects.create(user=self.user, video=self.video, timestamp=10.0)
        
        url = reverse('progress-update')
        data = {'video_id': self.video.id, 'timestamp': 20.0}
        response = self.client.post(url, data, format='json')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED) # update_or_create from APIView returns 201 
        
        progress = UserProgress.objects.get(user=self.user, video=self.video)
        self.assertEqual(progress.timestamp, 20.0)
