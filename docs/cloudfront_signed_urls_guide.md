# CloudFront Secure Delivery Guide

Currently, the local development environment relies on MinIO (an S3 emulator). When serving video chunks locally, the easiest approach is to have Nginx route requests to MinIO or generate standard S3 Pre-signed URLs for delivery.

However, when you move to **AWS Production**, serving video chunks directly from S3 is too slow and too expensive. You must put **CloudFront (CDN)** in front of S3. 

To prevent piracy, you cannot leave the CloudFront distribution public. You must lock it down so only authenticated users can fetch the `.m3u8` playlists and `.ts` video chunks. 

Here is the exact guide on how your Django backend will handle CloudFront Signed Cookies when you transition to AWS.

---

## Why Signed Cookies instead of Signed URLs?

Video streaming uses HLS, which means a single video consists of a manifest file (`master.m3u8`) which references hundreds of chunk files (`chunk_001.ts`, `chunk_002.ts`). 

If you use Signed URLs, your Django backend would have to calculate and append a unique cryptographic signature to **every single `.ts` file URL** inside the manifest. This breaks caching and is extremely difficult to manage.

**Signed Cookies** solve this. You generate one set of cookies that grants access to an entire directory (e.g., `/videos/video_123/*`). The browser automatically attaches these cookies to every request it makes for the manifest and the subsequent `.ts` chunks.

---

## 1. AWS Configuration (Infra Team)

Before Django can generate signed cookies, the infrastructure team must do three things in AWS:
1.  **Create a CloudFront Key Pair**: They generate an RSA key pair in the AWS Console specific to CloudFront.
2.  **Provide Credentials**: They must securely give:
    *   The **Key Pair ID** (a public identifier string).
    *   The **Private Key** (a `.pem` file).
3.  **Configure the CDN**: They must set the CloudFront distribution behaviors to restrict viewer access (require signed URLs or signed cookies).

---

## 2. Django Setup

You will need the `cryptography` and `botocore` libraries to generate the RSA signatures.

```bash
pip install cryptography botocore
```

Add the AWS credentials to your `.env` and `settings.py`:

```python
# settings.py
CLOUDFRONT_KEY_PAIR_ID = env('CLOUDFRONT_KEY_PAIR_ID')
CLOUDFRONT_PRIVATE_KEY_PATH = env('CLOUDFRONT_PRIVATE_KEY_PATH')
CDN_DOMAIN = 'd1234abcd.cloudfront.net'
```

---

## 3. The Signing Service

Create a service in your Django app (e.g., `services/cloudfront.py`) that handles the cryptography.

```python
import datetime
import json
from botocore.signers import CloudFrontSigner
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from django.conf import settings

class CloudFrontService:
    def __init__(self):
        # Load the RSA private key securely from the file system
        with open(settings.CLOUDFRONT_PRIVATE_KEY_PATH, 'rb') as f:
            self.private_key = load_pem_private_key(f.read(), password=None)
            
        self.key_pair_id = settings.CLOUDFRONT_KEY_PAIR_ID

    def _rsa_signer(self, message):
        """The cryptographic function required by botocore."""
        return self.private_key.sign(
            message, 
            padding.PKCS1v15(), 
            hashes.SHA1()
        )

    def generate_signed_cookies(self, resource_path, expires_in_minutes=240):
        """
        Generates the 3 required CloudFront cookies granting access to a path.
        Example resource_path: "https://d1234abcd.cloudfront.net/videos/42/*"
        """
        expire_time = datetime.datetime.utcnow() + datetime.timedelta(minutes=expires_in_minutes)
        
        # Create a custom policy dictating exactly what path is allowed and when it expires
        policy = json.dumps({
            "Statement": [{
                "Resource": resource_path,
                "Condition": {
                    "DateLessThan": {
                        "AWS:EpochTime": int(expire_time.timestamp())
                    }
                }
            }]
        }, separators=(',', ':'))
        
        # Initialize the botocore signer
        signer = CloudFrontSigner(self.key_pair_id, self._rsa_signer)
        
        # CloudFront expects the policy and signature to be base64 URL encoded
        policy_b64 = signer._url_b64encode(policy.encode()).decode()
        signature_b64 = signer._url_b64encode(self._rsa_signer(policy.encode())).decode()
        
        # Return the exact cookie names and values CloudFront expects
        return {
            'CloudFront-Policy': policy_b64,
            'CloudFront-Signature': signature_b64,
            'CloudFront-Key-Pair-Id': self.key_pair_id,
        }
```

---

## 4. The API Implementation

When a student wants to watch a video, they hit your Metadata API (`GET /api/videos/<id>/stream/`). 

Your Django view validates their session, generates the signed cookies, and attaches them to the HTTP response.

```python
# views.py
from rest_framework.views import APIView
from rest_framework.response import Response
from django.conf import settings
from .services.cloudfront import CloudFrontService

class VideoStreamAPI(APIView):
    # Enforce JWT authentication
    permission_classes = [IsAuthenticated]

    def get(self, request, video_id):
        # 1. Validate Session limits here (Redis check)
        # ...
        
        # 2. Get Video info
        video = get_object_or_404(Video, id=video_id)
        
        # 3. Generate Signed Cookies for the specific video directory
        # This allows access to the manifest AND all chunks inside that directory
        resource_path = f"https://{settings.CDN_DOMAIN}/videos/{video.id}/*"
        
        cf_service = CloudFrontService()
        cookies = cf_service.generate_signed_cookies(resource_path)
        
        # 4. Prepare metadata payload
        payload = {
            "title": video.title,
            "manifest_url": f"https://{settings.CDN_DOMAIN}/videos/{video.id}/master.m3u8",
            "watermark_text": request.user.email  # For client-side moving watermark
        }
        
        response = Response(payload)
        
        # 5. Attach the cookies securely to the response
        # Using secure flags ensures the browser only sends them over HTTPS 
        # and doesn't expose them to XSS attacks via javascript
        for cookie_name, cookie_value in cookies.items():
            response.set_cookie(
                key=cookie_name,
                value=cookie_value,
                secure=True,          # Only send over HTTPS
                httponly=True,        # JavaScript cannot access (mitigates XSS)
                samesite='None',      # Required if CDN domain differs from API domain
                max_age=240 * 60      # 4 hours
            )
            
        return response
```

### How the Browser Handles It
1. The frontend hits `GET /api/videos/42/stream/`.
2. Django responds with the JSON metadata AND the three `Set-Cookie: CloudFront-...` headers.
3. The frontend video player (e.g., hls.js) reads the JSON and requests the `manifest_url`.
4. Because the browser automatically attaches the `CloudFront-` cookies to requests matching the CDN domain, CloudFront validates the RSA signature at the edge.
5. CloudFront serves the `.m3u8` and `.ts` chunks securely without ever hitting Django again.

When you are ready to migrate to AWS, this exact logic will drop right into your Core APIs.
