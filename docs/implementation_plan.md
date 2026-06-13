# 4-Pillar Denial of Wallet Defense Implementation Plan

This plan outlines the architectural safeguards to protect the AWS S3 bucket from malicious, financially crippling uploads (e.g., an attacker bypassing the frontend to push a 500TB file using active presigned URLs).

## The Optimum Chunk Size
*"What should be the optimum chunk size?"*

**Recommendation: 50MB.**
- **Why?** AWS S3 requires parts to be at least 5MB, and allows a maximum of 10,000 parts per upload. For a 10GB file:
  - At 5MB/chunk, you need 2,000 parts (high HTTP overhead).
  - At 50MB/chunk, you need 200 parts. A 50MB chunk takes ~10-20 seconds on an average broadband connection, which is the perfect sweet spot. If a chunk fails, the user only loses 10 seconds of progress.
- **The Quota Math:** 200 chunks + an 800-chunk buffer for extreme rural network retries = a strict hard cap of **1,000 URLs** issued per upload. This gives users infinite retries while capping our worst-case exposure to just 50GB.

## Proposed Changes

### 1. The Pre-Sign Quota (Token Exhaustion & Race Condition Fix)
We will implement the hard URL cap using database-level locks to prevent TOCTOU race conditions.

#### [MODIFY] `core/models.py`
- Add `presigned_urls_issued = models.IntegerField(default=0)` to the `Video` model.

#### [MODIFY] `core/views.py` -> `MultipartPresignAPIView`
- Wrap the quota check in `transaction.atomic()` and lock the row with `Video.objects.select_for_update().get(id=...)`.
- If `video.presigned_urls_issued + len(part_numbers) > 1000`:
  - Instantly reject the request with `HTTP_429_TOO_MANY_REQUESTS`.
- Otherwise, generate the URLs, update `presigned_urls_issued`, and save.

### 2. The Pre-Assembly Audit (The Trapdoor)
We will audit the exact chunk sizes *before* telling AWS to stitch them, bypassing the massive compute billing trap of assembling oversized files.

#### [MODIFY] `core/views.py` -> `MultipartCompleteAPIView`
- Before calling `complete_multipart_upload`, call `s3_client.list_parts(...)`.
- Sum the `Size` of all chunks in the response.
- If `total_size > 10737418240` (10GB):
  1. Instantly call `s3_client.abort_multipart_upload()` to wipe the unstitched chunks.
  2. Set `video.status = 'failed'` and save.
  3. Log to Sentry: `"Security Alert: Oversized 10GB+ upload aborted pre-assembly"`.
  4. Return `HTTP_400_BAD_REQUEST`.

### 3. The S3 Lifecycle Janitor (No Code Required)
As identified, AWS handles this natively.
- **DevOps Action:** Configure the S3 Bucket Lifecycle Rule: `AbortIncompleteMultipartUpload` set to **3 Days**. This will silently reap any orphaned chunks.

### 4. Cloud Billing Alarms (No Code Required)
As identified, this is an infrastructure failsafe.
- **DevOps Action:** Configure AWS Budgets to trigger an SNS alert if S3 costs spike. 

## Verification Plan
1. **Automated Validation:** Run `makemigrations` and `migrate` to apply the new `presigned_urls_issued` integer field.
2. **Manual Quota Test:** Hit `MultipartPresignAPIView` with a request for 300 parts. Verify it returns a `429 Too Many Requests` and refuses to issue URLs.
