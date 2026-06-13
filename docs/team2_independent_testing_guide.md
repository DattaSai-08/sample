# Team 2 Independent Testing Guide (Celery + FFmpeg)

Since Team 1's Django API and PostgreSQL database will **not** be running during your local development, you need a way to mock Django's behavior. 

Django essentially does three things for your pipeline: 
1. Provides the Redis queue.
2. Uploads the raw video to MinIO.
3. Triggers the Celery task.
4. Receives your Webhook.

Here is how you can mock all of that and test your FFmpeg worker in complete isolation.

---

### Step 1: Start the Shared Infrastructure (No Django)
You don't need Postgres or Django, but you **do** need the message broker (Redis) and object storage (MinIO). Run this from the root of the shared repository:
```bash
docker-compose up -d redis minio
```

### Step 2: Manually Upload a Raw Video (Mocking the Frontend)
Since you don't have the Django API to generate pre-signed upload URLs, you can upload a file manually:
1. Open your browser and go to the MinIO console: `http://127.0.0.1:9001`
2. Log in with `minioadmin` / `minioadmin`.
3. Create a bucket named `video-streaming-platform` (if it doesn't exist).
4. Inside the bucket, create a folder structure like `uploads/test-uuid-1234/`.
5. Upload a raw `.mp4` file into that folder and name it `raw.mp4`.

### Step 3: Trigger the Celery Queue (Mocking Django's Orchestrator)
Django normally uses `celery.send_task()` to push the job to Redis. You can simulate this by creating a simple `trigger_test.py` script in your local environment.

Create `trigger_test.py`:
```python
from celery import Celery

# Connect directly to the local Redis container
app = Celery('video_tasks', broker='redis://127.0.0.1:6379/0')

video_uuid = 'test-uuid-1234'
s3_key = 'uploads/test-uuid-1234/raw.mp4'

print(f"Mocking Django... Enqueueing task for {video_uuid}")

# Fire the task exactly how Django would
app.send_task('transcode_video', args=[video_uuid, s3_key])

print("Task sent to Redis!")
```

Run your Celery worker in one terminal, and run `python trigger_test.py` in another. Your worker will instantly pick up the job, pull the video from MinIO, and start transcoding!

### Step 4: Catch the Webhook (Mocking Django's API)
When your FFmpeg worker finishes, it will try to POST a webhook. If Django isn't running, you will get a `Connection Refused` error, and your worker's exponential backoff loop will retry forever.

**The Fix:**
1. Go to [webhook.site](https://webhook.site/).
2. It will give you a unique, temporary URL.
3. In your `.env` or worker code, temporarily set your `WEBHOOK_URL` to that `webhook.site` address.

When your worker finishes, you can watch the `webhook.site` dashboard in real-time. You will see your exact JSON payload appear, proving that your worker successfully fired the webhook, and `webhook.site` will return a `200 OK` to successfully terminate your retry loop.
