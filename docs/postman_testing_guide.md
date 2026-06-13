# Comprehensive Postman Testing Guide

This guide assumes **nothing** has been done yet. It walks you through starting the servers, preparing the database, and testing every single feature and API endpoint using Postman to verify the entire lifecycle of the Video Platform.

---

## Phase 1: Server Initialization & Data Prep

Before using Postman, the local environment must be running, and you need a user and a course in the database.

### Step 1.1: Start the Infrastructure
Open a WSL terminal and start Docker (for Redis & MinIO) and the Django development server.
```bash
cd /mnt/d/Video\ Infra
docker-compose up -d
pipenv run python manage.py runserver
```

### Step 1.2: Create a Superuser
Open a **second** WSL terminal:
```bash
cd /mnt/d/Video\ Infra
pipenv run python manage.py createsuperuser
# Enter credentials (e.g., username: admin, password: password123)
```

### Step 1.3: Create a Course in the Database
1. Open your browser and go to `http://127.0.0.1:8000/admin/`
2. Log in with the superuser credentials.
3. Click on **Courses** -> **Add Course**.
4. Set the **Title** to `Postman Testing Course`.
5. Select your superuser as the **Instructor**, and click **Save**.
*(Note the ID of the course in the URL, usually it is `1`)*.

---

## Phase 2: Postman API Testing

Open Postman. You will create a series of requests.

### 1. Get JWT Access Token (Login)
*   **Method:** `POST`
*   **URL:** `http://127.0.0.1:8000/api/token/`
*   **Body (raw JSON):**
    ```json
    {
        "username": "admin",
        "password": "password123"
    }
    ```
*   **Action:** Click **Send**.
*   **Verification:** You should receive a 200 OK with `access` and `refresh` tokens.
*   **Crucial Step:** Copy the `access` token string. You will need it for the next steps!

---

### 2. Initiate Video Upload (Multipart)
*   **Method:** `POST`
*   **URL:** `http://127.0.0.1:8000/api/videos/upload/multipart/initiate/`
*   **Headers:**
    *   `Authorization`: `Bearer YOUR_COPIED_ACCESS_TOKEN`
*   **Body (raw JSON):**
    ```json
    {
        "title": "My Postman Test Video",
        "course_id": 1
    }
    ```
*   **Action:** Click **Send**.
*   **Verification:** You should receive a 200 OK containing a `video_id` (a UUID like `123e...`) and an `upload_id` (a long AWS string).
*   **Crucial Step:** Copy the `video_id` and `upload_id`! You will use them for the rest of the guide.

---

### 3. Generate Presigned URLs for Chunks
*   **Method:** `POST`
*   **URL:** `http://127.0.0.1:8000/api/videos/YOUR_VIDEO_UUID/upload/multipart/presign/`
*   **Headers:**
    *   `Authorization`: `Bearer YOUR_COPIED_ACCESS_TOKEN`
*   **Body (raw JSON):**
    ```json
    {
        "upload_id": "YOUR_COPIED_UPLOAD_ID",
        "part_numbers": [1]
    }
    ```
*   **Action:** Click **Send**.
*   **Verification:** You should receive a 200 OK with an array of URLs for the requested parts. Copy the `url` for `PartNumber: 1`.

---

### 3.5 Upload Chunk to MinIO/S3 (HTTP PUT)
*   **Method:** `PUT`
*   **URL:** Paste the `url` you got from the previous step.
*   **Headers:**
    *   *Delete any Authorization headers.*
*   **Body:** Select **binary** and select any MP4 video from your computer.
*   **Action:** Click **Send**.
*   **Verification:** You should receive a `200 OK`. 
*   **Crucial Step:** Open the response **Headers** tab in Postman. Look for the `ETag` header. Copy its value EXACTLY as it appears, including the literal double quotes (e.g., `"hash123"`).

---

### 3.7 Complete Multipart Upload
Now that the chunk is physically in MinIO, tell Django to stitch it and enqueue the task.
*   **Method:** `POST`
*   **URL:** `http://127.0.0.1:8000/api/videos/YOUR_VIDEO_UUID/upload/multipart/complete/`
*   **Headers:**
    *   `Authorization`: `Bearer YOUR_COPIED_ACCESS_TOKEN`
*   **Body (raw JSON):**
    ```json
    {
        "upload_id": "YOUR_COPIED_UPLOAD_ID",
        "parts": [
            {"PartNumber": 1, "ETag": "PASTE_THE_COPIED_ETAG_WITH_QUOTES"}
        ]
    }
    ```
*   **Action:** Click **Send**.
*   **Verification:** You should receive a 200 OK with `{"status": "upload_complete", "queued": true}`. The video is now queued for Celery processing!

---

### 4. Trigger Internal Webhook (Simulate FFmpeg)
At this point, the video status is `queued`. We need to simulate the FFmpeg worker telling Django it is finished.
*   **Method:** `POST`
*   **URL:** `http://127.0.0.1:8000/api/videos/YOUR_VIDEO_UUID/webhook/processed/`
*   **Headers:**
    *   `X-Webhook-Secret`: `2lppZrvsq2Uuh2K2DvatnG8WQlr1-Xq4g_FUSLOyrkgmbmXpXIhf5JG2XKqjLUf6Pz5s5V9Cvxks27qEDGRcPA` *(This must exactly match INTERNAL_WEBHOOK_SECRET in your .env file).*
    *   `X-Timestamp`: `{{$timestamp}}` *(Postman will automatically fill this with the current Unix timestamp to prevent Replay Attacks)*.
*   **Body (raw JSON):**
    ```json
    {
        "m3u8_path": "uploads/YOUR_VIDEO_UUID/master.m3u8",
        "aes_key_hex": "1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d",
        "status": "ready",
        "duration": 120.5
    }
    ```
*   **Action:** Click **Send**.
*   **Verification:** You should receive `{"message": "Video ... processed successfully", "status": "ready"}`.
*(You can verify in the Django Admin panel that the video is now marked as Ready).*

---

### 5. Test Video Playback (Stream API & Watermark)
*   **Method:** `GET`
*   **URL:** `http://127.0.0.1:8000/api/videos/YOUR_VIDEO_UUID/stream/`
*   **Headers:**
    *   `Authorization`: `Bearer YOUR_COPIED_ACCESS_TOKEN`
*   **Action:** Click **Send**.
*   **Verification:** You should receive a 200 OK containing the `manifest_url`, your email in `watermark_text`, a newly generated `session_uuid`, and your `resume_timestamp`.
*   **Crucial Step:** Copy the `session_uuid`. You must use this exact UUID to send progress heartbeats!

---

### 6. Test AES Decryption Key Delivery
*   **Method:** `GET`
*   **URL:** `http://127.0.0.1:8000/api/videos/YOUR_VIDEO_UUID/key/`
*   **Headers:**
    *   `Authorization`: `Bearer YOUR_COPIED_ACCESS_TOKEN`
*   **Action:** Click **Send**.
*   **Verification:** Postman should download or display raw binary bytes. This proves the API securely delivers the AES key to the video player.

---

### 7. Test Heartbeat / Progress Tracking
*   **Method:** `POST`
*   **URL:** `http://127.0.0.1:8000/api/progress/`
*   **Headers:**
    *   `Authorization`: `Bearer YOUR_COPIED_ACCESS_TOKEN`
*   **Body (raw JSON):**
    ```json
    {
        "video_id": "YOUR_VIDEO_UUID",
        "timestamp": 45.5,
        "session_uuid": "PASTE_THE_SESSION_UUID_FROM_STEP_5"
    }
    ```
*   **Action:** Click **Send**.
*   **Verification:** You should receive a 200 OK with `{"status": "heartbeat_ok"}`. *(Note: This writes to a Redis Hash with a strict 10-minute TTL to protect against OOM eviction. It will be safely flushed to PostgreSQL every 2 minutes by Celery Beat).*

---

### 7.5 Test Beacon Progress Sync (Tab Close)
When a user closes their tab, the browser fires a `sendBeacon` request to securely save the final progress to the Redis cache.
*   **Method:** `POST`
*   **URL:** `http://127.0.0.1:8000/api/progress/sync/`
*   **Headers:**
    *   `Authorization`: `Bearer YOUR_COPIED_ACCESS_TOKEN`
*   **Body (raw JSON):**
    ```json
    {
        "video_id": "YOUR_VIDEO_UUID",
        "timestamp": 49.0
    }
    ```
*   **Action:** Click **Send**.
*   **Verification:** You receive a 200 OK. This heartbeat is safely stored in Redis and will be flushed to PostgreSQL by Celery Beat within the next 2 minutes.

---

### 8. Test Anti-Piracy (Session Locking)
Let's verify the Redis concurrency locks work.
1. Repeatedly hit the **Stream API (Step 5)** 3 or 4 times very quickly in Postman.
2. Because the session limit is set to `2`, on your 3rd request, the Redis ZSET lock will trigger.
3. **Verification:** You will receive a `429 Too Many Requests` error with the message `"Concurrent session limit exceeded"`. This proves your anti-piracy system successfully caught someone trying to share their account!

---

### 8.5 Test Force-Terminate (Ghost Session Recovery)
If you get locked out by the 429 error because your old device died, you need to clear the ghost sessions.
*   **Method:** `POST`
*   **URL:** `http://127.0.0.1:8000/api/sessions/clear/`
*   **Headers:**
    *   `Authorization`: `Bearer YOUR_COPIED_ACCESS_TOKEN`
*   **Action:** Click **Send**.
*   **Verification:** You receive a `200 OK`. If you try Step 5 (Stream API) again, it will now succeed because the oldest session in your Redis ZSET was evicted using ZPOPMIN!

---

### 9. Test Logout (Token Blacklist)
*   **Method:** `POST`
*   **URL:** `http://127.0.0.1:8000/api/token/blacklist/`
*   **Headers:**
    *   `Authorization`: `Bearer YOUR_COPIED_ACCESS_TOKEN`
*   **Body (raw JSON):**
    ```json
    {
        "refresh": "PASTE_YOUR_REFRESH_TOKEN_FROM_STEP_1"
    }
    ```
*   **Action:** Click **Send**.
*   **Verification:** You should receive a `205 Reset Content`. This proves the refresh token is securely blacklisted and the session is terminated.
