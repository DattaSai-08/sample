# Production-Grade Video Streaming Platform — Technical Report (Part 3)

## Part 7: Security and Anti-Piracy

This is the most critical section for a platform that wants to protect premium content. Security in video streaming is a layered defense — no single technique is sufficient, and no combination is impervious. The goal is to make piracy **expensive, inconvenient, and traceable**, not impossible.

---

### 7.1 Threat Model

Before implementing protections, you must understand what you're protecting against:

```
┌─────────────────────────────────────────────────────────────────────────┐
│                        THREAT HIERARCHY                                  │
│                                                                          │
│  ┌──────────────────────────────────────────────────────────────────┐    │
│  │  TIER 1: CASUAL PIRACY (95% of threats)                        │    │
│  │  ────────────────────────────────────────                       │    │
│  │  • Right-click → Save As                                       │    │
│  │  • Copy video URL and share with friends                       │    │
│  │  • Use a download manager / browser extension                   │    │
│  │  • Copy URL from browser Network tab                           │    │
│  │                                                                 │    │
│  │  Prevention: Signed URLs, token auth, HLS segmentation          │    │
│  │  Difficulty to prevent: LOW                                     │    │
│  └──────────────────────────────────────────────────────────────────┘    │
│                                                                          │
│  ┌──────────────────────────────────────────────────────────────────┐    │
│  │  TIER 2: INTERMEDIATE PIRACY (4% of threats)                    │    │
│  │  ────────────────────────────────────────────                    │    │
│  │  • Use developer tools to find manifest URL                     │    │
│  │  • Use tools like youtube-dl/yt-dlp to download HLS streams     │    │
│  │  • Capture network traffic with proxy (Charles, Fiddler)        │    │
│  │  • Use browser extensions that intercept video streams          │    │
│  │  • Credential sharing / account sharing                         │    │
│  │                                                                 │    │
│  │  Prevention: DRM, encrypted segments, session binding           │    │
│  │  Difficulty to prevent: MEDIUM                                  │    │
│  └──────────────────────────────────────────────────────────────────┘    │
│                                                                          │
│  ┌──────────────────────────────────────────────────────────────────┐    │
│  │  TIER 3: ADVANCED PIRACY (1% of threats)                        │    │
│  │  ────────────────────────────────────────────                    │    │
│  │  • DRM bypass via compromised CDM (Content Decryption Module)   │    │
│  │  • Screen recording with OBS/Camtasia                           │    │
│  │  • HDCP stripping on HDMI output                                │    │
│  │  • Widevine L3 key extraction (known compromised)               │    │
│  │  • Camera recording of screen                                   │    │
│  │  • Reverse-engineering the player/app                           │    │
│  │                                                                 │    │
│  │  Prevention: Forensic watermarking, Widevine L1, monitoring     │    │
│  │  Difficulty to prevent: HIGH to IMPOSSIBLE                      │    │
│  └──────────────────────────────────────────────────────────────────┘    │
└─────────────────────────────────────────────────────────────────────────┘
```

---

### 7.2 Protection Techniques — Detailed Analysis

---

#### 7.2.1 Signed URLs

**How It Works:**

A signed URL is a URL that contains a cryptographic signature, allowing the server (CDN) to verify that the URL was issued by your application and hasn't been tampered with. It typically includes:
- The resource path
- An expiration timestamp
- A signature generated using a private key

```
Regular URL (insecure):
https://cdn.example.com/videos/123/720p/segment_001.m4s

Signed URL (secure):
https://cdn.example.com/videos/123/720p/segment_001.m4s
  ?Expires=1717200000
  &Signature=abc123def456...
  &Key-Pair-Id=APKAEXAMPLE
```

**CloudFront Signed URL Generation (Django):**

```python
import datetime
from botocore.signers import CloudFrontSigner
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.serialization import load_pem_private_key

def generate_signed_url(resource_url, expires_minutes=60):
    """Generate a CloudFront signed URL."""
    
    # Load your CloudFront private key
    with open('/path/to/cloudfront-private-key.pem', 'rb') as f:
        private_key = load_pem_private_key(f.read(), password=None)
    
    def rsa_signer(message):
        return private_key.sign(message, padding.PKCS1v15(), hashes.SHA1())
    
    key_pair_id = 'APKAEXAMPLEKEYID'
    signer = CloudFrontSigner(key_pair_id, rsa_signer)
    
    expire_date = datetime.datetime.utcnow() + datetime.timedelta(minutes=expires_minutes)
    
    signed_url = signer.generate_presigned_url(
        resource_url,
        date_less_than=expire_date,
    )
    
    return signed_url
```

**Signed Cookies (Better for HLS):**

For HLS playback, a single session fetches dozens of segments. Signing each URL individually is impractical. Signed cookies solve this — set a signed cookie that covers all resources under a path:

```python
def generate_signed_cookies(video_path, expires_minutes=120):
    """Generate CloudFront signed cookies for an entire video's resources."""
    
    policy = {
        "Statement": [{
            "Resource": f"https://cdn.example.com/output/{video_path}/*",
            "Condition": {
                "DateLessThan": {
                    "AWS:EpochTime": int((datetime.utcnow() + 
                                         timedelta(minutes=expires_minutes)).timestamp())
                },
                # Optional: restrict to specific IP
                # "IpAddress": {"AWS:SourceIp": "203.0.113.0/24"}
            }
        }]
    }
    
    # Generate signature
    policy_json = json.dumps(policy, separators=(',', ':'))
    signature = rsa_sign(policy_json.encode())
    
    return {
        'CloudFront-Policy': base64_url_encode(policy_json),
        'CloudFront-Signature': base64_url_encode(signature),
        'CloudFront-Key-Pair-Id': KEY_PAIR_ID,
    }
```

**What It Prevents:**
- Direct URL sharing (URL expires)
- Download managers that don't have the signature
- Hotlinking from other sites

**Limitations:**
- A determined user with developer tools can see the signed URL and use it before expiration
- Does not prevent screen recording
- The signed URL itself can be shared (within its validity window)

**Cost:** Free (built into CloudFront/CDN). **Complexity:** Low.

---

#### 7.2.2 JWT Authorization

**How It Works:**

Every stream request requires a valid JWT (JSON Web Token) that encodes the user's identity, permissions, and session information. Django verifies this token before issuing signed CDN URLs.

```python
import jwt
from datetime import datetime, timedelta

# Token structure
def create_stream_token(user, video):
    payload = {
        'sub': str(user.id),            # User ID
        'vid': str(video.id),           # Video ID
        'sid': str(uuid4()),            # Unique session ID
        'iss': 'videoplatform',          # Issuer
        'iat': datetime.utcnow(),        # Issued at
        'exp': datetime.utcnow() + timedelta(hours=4),  # Expires
        'ip': request.META['REMOTE_ADDR'],  # Bind to IP (optional)
        'ua': hashlib.sha256(             # Bind to user-agent
            request.META['HTTP_USER_AGENT'].encode()
        ).hexdigest()[:16],
    }
    
    return jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm='HS256')


def validate_stream_token(token, request, video_id):
    try:
        payload = jwt.decode(token, settings.JWT_SECRET_KEY, algorithms=['HS256'])
    except jwt.ExpiredSignatureError:
        raise TokenExpired()
    except jwt.InvalidTokenError:
        raise InvalidToken()
    
    # Verify video matches
    if payload['vid'] != str(video_id):
        raise InvalidToken()
    
    # Verify IP binding (optional — may break for mobile users switching networks)
    if settings.ENFORCE_IP_BINDING:
        if payload['ip'] != request.META['REMOTE_ADDR']:
            raise IPMismatch()
    
    # Verify user-agent
    current_ua = hashlib.sha256(
        request.META['HTTP_USER_AGENT'].encode()
    ).hexdigest()[:16]
    if payload['ua'] != current_ua:
        raise UserAgentMismatch()
    
    return payload
```

**What It Prevents:**
- Unauthorized access to streams
- Token reuse across different devices/browsers (with IP/UA binding)
- Access after subscription expires

**Limitations:**
- JWT can be extracted from browser and used in curl/yt-dlp within its validity window
- IP binding can break for mobile users on cellular (IP changes frequently)

**Cost:** Free. **Complexity:** Low.

---

#### 7.2.3 DRM (Digital Rights Management)

DRM is the strongest technical protection available for web video. It encrypts the video content and controls decryption using a hardware-backed or software-backed module in the browser.

**The DRM Ecosystem:**

```
┌──────────────────────────────────────────────────────────────────────────┐
│                           DRM ARCHITECTURE                                │
│                                                                           │
│  ┌──────────────┐     ┌─────────────────┐     ┌───────────────────────┐  │
│  │  Your Server  │     │  License Server  │     │  Browser / CDM       │  │
│  │  (Django)     │     │  (Widevine/     │     │  (Content Decryption │  │
│  │               │     │   FairPlay/     │     │   Module)            │  │
│  │  Packages     │     │   PlayReady)    │     │                      │  │
│  │  encrypted    │     │                 │     │  Decrypts video      │  │
│  │  video with   │     │  Issues license │     │  in a protected      │  │
│  │  encryption   │     │  (decryption    │     │  environment that    │  │
│  │  keys         │     │   keys) after   │     │  JavaScript cannot   │  │
│  │               │     │   validating    │     │  access              │  │
│  │               │     │   user auth     │     │                      │  │
│  └──────┬───────┘     └────────┬────────┘     └──────────┬───────────┘  │
│         │                      │                          │              │
│         │  1. Encrypt content  │                          │              │
│         │  with content key    │                          │              │
│         │                      │                          │              │
│         │                      │  3. License request      │              │
│         │                      │◀─────────────────────────│              │
│         │                      │                          │              │
│         │                      │  4. License response     │              │
│         │                      │  (encrypted content key) │              │
│         │                      │─────────────────────────▶│              │
│         │                      │                          │              │
│         │  2. Deliver encrypted segments via CDN          │              │
│         │────────────────────────────────────────────────▶│              │
│         │                      │                          │              │
│         │                      │                  5. CDM decrypts       │
│         │                      │                  video in hardware     │
│         │                      │                  protected path        │
│         │                      │                  → renders to screen   │
└──────────────────────────────────────────────────────────────────────────┘
```

#### Widevine (Google)

**Coverage:** Chrome, Firefox, Edge, Android, Chromecast, smart TVs
**Security Levels:**
- **L1 (Hardware)**: Decryption happens in a Trusted Execution Environment (TEE). Decoded frames never enter unprotected memory. Screen capture of L1 content shows a black frame. **This is the gold standard.**
- **L2**: Crypto operations in TEE, but media processing in software.
- **L3 (Software)**: Everything in software. **Known compromised** — L3 keys have been extracted. L3 provides minimal real security but satisfies content licensing requirements.

**Browser DRM Levels:**
| Browser | Widevine Level | Screen Capture Blocked? |
|---|---|---|
| Chrome (desktop) | L3 | ❌ No — screen recording works |
| Chrome (Android) | L1 (on supported devices) | ✅ Yes |
| Firefox | L3 | ❌ No |
| Edge | L3 (or PlayReady) | ❌ No (L3) / ✅ Partial (PlayReady) |

**Critical reality check**: On desktop browsers, Widevine operates at L3 (software-only). This means that desktop DRM primarily prevents casual copying but does **not** prevent screen recording or stream capture by determined users. Only on Android devices with L1 support does Widevine provide hardware-level protection.

**Implementation with Shaka Player:**

```javascript
// Client-side: Shaka Player with Widevine DRM
const player = new shaka.Player(videoElement);

player.configure({
  drm: {
    servers: {
      'com.widevine.alpha': 'https://your-license-proxy.example.com/widevine',
    },
  },
});

// Add license request filter (attach auth token)
player.getNetworkingEngine().registerRequestFilter((type, request) => {
  if (type === shaka.net.NetworkingEngine.RequestType.LICENSE) {
    request.headers['Authorization'] = `Bearer ${authToken}`;
  }
});

await player.load('https://cdn.example.com/video/manifest.mpd');
```

**Server-side license proxy (Django):**

```python
# You don't run the Widevine license server yourself.
# You proxy license requests through your server to add authentication,
# then forward to a Widevine license service provider.

class WidevineLicenseProxyView(APIView):
    permission_classes = [IsAuthenticated]
    
    def post(self, request, video_id):
        # 1. Validate user has access to this video
        video = get_object_or_404(Video, id=video_id)
        authorize_video_access(request.user, video)
        
        # 2. Check concurrent streams
        enforce_concurrent_stream_limit(request.user)
        
        # 3. Forward license request to Widevine license service
        # (e.g., PallyCon, BuyDRM, EZDRM, Axinom)
        license_response = requests.post(
            settings.WIDEVINE_LICENSE_SERVER_URL,
            data=request.body,
            headers={
                'Content-Type': 'application/octet-stream',
                'X-Api-Key': settings.WIDEVINE_API_KEY,
            },
        )
        
        # 4. Return license to client
        return HttpResponse(
            license_response.content,
            content_type='application/octet-stream',
        )
```

**Packaging encrypted content with Shaka Packager:**

```bash
# Encrypt video with CENC (Common Encryption) for Widevine
packager \
  in=input_720p.mp4,stream=video,output=video_720p_enc.mp4 \
  in=input_720p.mp4,stream=audio,output=audio_enc.mp4 \
  --enable_widevine_encryption \
  --key_server_url https://license.uat.widevine.com/cenc/getcontentkey/widevine_test \
  --content_id $(echo -n "video_123" | xxd -p) \
  --signer widevine_test \
  --aes_signing_key 1ae8ccd0e7985cc0b6203a55855a1034afc252980e970ca90e5202689f947ab9 \
  --aes_signing_iv d58ce954203b7c9a9a9d467f59839249 \
  --mpd_output manifest.mpd \
  --hls_master_playlist_output master.m3u8
```

#### FairPlay (Apple)

**Coverage:** Safari (macOS, iOS, iPadOS), Apple TV
**Security Level:** Hardware-backed on Apple devices — high security
**Implementation:** Requires Apple Developer Program membership and FairPlay Streaming (FPS) credential deployment

FairPlay is required if you want DRM on Safari/iOS. Without it, Safari users can only watch unencrypted HLS (or you fall back to no DRM for Safari users, which many platforms do for lower-value content).

**Cost:**
- Apple Developer Program: $99/year
- FairPlay license: Free with developer program
- But: You need a DRM service provider that supports FairPlay

#### PlayReady (Microsoft)

**Coverage:** Edge, Internet Explorer, Windows apps, Xbox, smart TVs
**Security Level:** Hardware on some Windows devices, software elsewhere
**Note:** Less common in web contexts. Primarily used for Windows/Xbox apps and some smart TVs.

#### DRM Cost Summary

| Component | Cost | Notes |
|---|---|---|
| Widevine CDM | Free (built into browsers) | |
| FairPlay CDM | Free (built into Safari) | Requires Apple Developer Program ($99/yr) |
| PlayReady CDM | Free (built into Edge/Windows) | |
| License Server Provider | $500–$5,000/month | PallyCon, BuyDRM, EZDRM, Axinom |
| Content Packaging | One-time per video | Shaka Packager (free, open-source) |
| Development/Integration | 2–4 weeks engineering | Complex, browser-specific edge cases |

**Total estimated cost:** $6,000–$60,000/year for a license server provider, plus engineering time.

**What DRM Prevents:**
- Browser-based downloading (yt-dlp cannot download L1 Widevine content)
- Simple URL copying and sharing
- Browser extension-based capture (for L1)
- Network sniffing of unencrypted content (segments are encrypted at rest and in transit)

**What DRM Does NOT Prevent:**
- Screen recording (on desktop browsers with L3)
- HDMI capture
- Camera recording
- L3 key extraction (Widevine L3 has been publicly cracked)
- A determined attacker with time and expertise

---

#### 7.2.4 Watermarking

**Visible Watermarking:**
- Overlay the user's email, account ID, or a semi-transparent logo on the video
- Deters sharing because the pirate's identity is visible
- Annoying for legitimate users — use sparingly

**Forensic (Invisible) Watermarking:**

Forensic watermarks are imperceptible modifications to the video that encode user-identifying information. If pirated content appears online, you can extract the watermark to identify which user leaked it.

```
How forensic watermarking works:

1. During playback (client-side) or during packaging (server-side):
   → Embed a unique, imperceptible signal in the video frames
   → This signal encodes: user_id, session_id, timestamp

2. The watermark survives:
   → Re-encoding / transcoding
   → Cropping
   → Resolution changes
   → Color adjustments
   → Moderate noise addition

3. If pirated content is found:
   → Run the detection algorithm on the pirated video
   → Extract the embedded user_id
   → Take action (terminate account, legal action)

Approaches:
A. Server-side: Generate a uniquely watermarked variant per user session.
   - Pro: Difficult to remove (baked into the stream)
   - Con: Cannot cache at CDN (each user gets unique content), extremely expensive
   - Used by: Netflix (A/B watermarking — see below)

B. Client-side: JavaScript modifies the video on the canvas during rendering.
   - Pro: Cacheable CDN content, lower cost
   - Con: Can be bypassed by disabling JavaScript or using native player
   - Used by: Some e-learning platforms

C. Netflix A/B Watermarking:
   → For each scene, Netflix creates two slightly different versions (A and B)
   → Each user gets a unique combination of A/B segments
   → The combination pattern encodes the user's identity
   → Cacheable because there are only 2 variants per segment
   → Very clever but requires double the encoding and storage
```

**Cost:**
- Client-side: Low (custom JavaScript development)
- Server-side forensic: $10,000–$100,000+/year (specialized vendors: Nagra, Irdeto, Pallycon)
- Netflix A/B approach: 2× encoding and storage costs

**Complexity:** High. Forensic watermarking is a specialized field.

---

#### 7.2.5 Session Binding and Concurrent Stream Limits

**How It Works:**

```python
# Redis-based concurrent stream tracking

class StreamSessionManager:
    def __init__(self):
        self.redis = redis.Redis()
    
    def start_stream(self, user_id, session_id, device_info):
        key = f"streams:{user_id}"
        
        # Check limit
        active_count = self.redis.scard(key)
        max_streams = self.get_user_stream_limit(user_id)  # e.g., 2-4
        
        if active_count >= max_streams:
            # Option A: Reject new stream
            raise ConcurrentStreamLimitExceeded(
                f"You are watching on {active_count} devices. "
                f"Maximum is {max_streams}."
            )
            # Option B: Kill oldest stream (Netflix approach)
            # oldest = self.redis.srandmember(key)
            # self.kill_stream(user_id, oldest)
        
        # Register this stream
        session_data = json.dumps({
            'session_id': session_id,
            'device': device_info,
            'started_at': datetime.utcnow().isoformat(),
        })
        self.redis.sadd(key, session_data)
        
        # Set TTL to auto-cleanup crashed sessions
        # Each session must send heartbeats to stay alive
        self.redis.expire(key, 300)  # 5 minutes
    
    def heartbeat(self, user_id, session_id):
        """Client calls this every 30-60 seconds."""
        key = f"streams:{user_id}"
        # Refresh TTL
        self.redis.expire(key, 300)
    
    def end_stream(self, user_id, session_id):
        key = f"streams:{user_id}"
        # Remove this session
        for member in self.redis.smembers(key):
            data = json.loads(member)
            if data['session_id'] == session_id:
                self.redis.srem(key, member)
                break
```

**What It Prevents:**
- Account sharing (one account cannot watch on unlimited devices simultaneously)
- Credential selling (limited value if only 2 concurrent streams)

**Limitations:**
- Does not prevent sequential sharing (different people watching at different times)
- Netflix cracked down on password sharing by adding household verification (IP-based)

**Cost:** Free (Redis). **Complexity:** Low.

---

#### 7.2.6 Device Binding

**How It Works:**

Restrict each account to a fixed number of registered devices. When a user plays a video, their device is fingerprinted and checked against their registered devices.

```python
class DeviceManager:
    MAX_DEVICES = 5  # Configurable per subscription tier
    
    def register_device(self, user, device_fingerprint, device_name):
        device_count = Device.objects.filter(user=user, active=True).count()
        
        if device_count >= self.MAX_DEVICES:
            raise DeviceLimitExceeded(
                f"You have {device_count} devices registered. "
                f"Remove a device before adding a new one."
            )
        
        Device.objects.get_or_create(
            user=user,
            fingerprint=device_fingerprint,
            defaults={
                'name': device_name,
                'last_used': timezone.now(),
            }
        )
    
    def validate_device(self, user, device_fingerprint):
        try:
            device = Device.objects.get(
                user=user, 
                fingerprint=device_fingerprint,
                active=True,
            )
            device.last_used = timezone.now()
            device.save()
            return True
        except Device.DoesNotExist:
            # New device — try to register
            self.register_device(user, device_fingerprint, "New Device")
            return True
```

**Device fingerprinting for web browsers** (using FingerprintJS or similar):
```javascript
// Combine multiple browser signals to create a fingerprint
const fingerprint = await generateFingerprint({
  canvas: true,           // Canvas rendering fingerprint
  webgl: true,            // WebGL renderer info
  audio: true,            // AudioContext fingerprint
  fonts: true,            // Installed fonts
  screen: true,           // Screen resolution, color depth
  timezone: true,         // Timezone
  plugins: true,          // Browser plugins
  // Note: fingerprinting accuracy ~90-95% for browsers
  // Not as reliable as mobile device IDs
});
```

**Cost:** Free (custom development) or $50–$500/month for FingerprintJS Pro. **Complexity:** Medium.

---

### 7.3 Realistic Piracy Prevention Assessment

| Technique | Prevents Tier 1 (Casual) | Prevents Tier 2 (Intermediate) | Prevents Tier 3 (Advanced) | Cost | Complexity |
|---|---|---|---|---|---|
| Signed URLs | ✅ Yes | ⚠️ Partially | ❌ No | Free | Low |
| JWT Auth | ✅ Yes | ⚠️ Partially | ❌ No | Free | Low |
| HLS Segmentation | ✅ Yes (no single file to download) | ⚠️ Partially (tools exist to reassemble) | ❌ No | Free | Low |
| AES-128 Encryption | ✅ Yes | ⚠️ Partially (key in manifest) | ❌ No | Free | Low |
| Widevine L3 DRM | ✅ Yes | ✅ Mostly | ❌ No (L3 cracked) | $500+/mo | High |
| Widevine L1 DRM | ✅ Yes | ✅ Yes | ⚠️ Partially | $500+/mo | High |
| FairPlay DRM | ✅ Yes | ✅ Yes (Apple devices) | ⚠️ Partially | $99/yr + service | High |
| Concurrent Limits | N/A | ✅ Limits sharing | ❌ No | Free | Low |
| Device Binding | N/A | ✅ Limits sharing | ❌ No | Low | Medium |
| Forensic Watermarking | ❌ No (doesn't prevent) | ❌ No (doesn't prevent) | ✅ Traces source | $$$$ | Very High |
| Visible Watermarking | ⚠️ Deters | ⚠️ Deters | ❌ Removable | Free | Low |

**Bottom line:**

> **What you CAN realistically prevent:** Casual URL sharing, browser-based downloading, simple extension-based capture, unlimited account sharing.
> 
> **What you CANNOT prevent:** Screen recording (on desktop), HDMI capture, camera recording, determined technical attackers with L3 Widevine key extraction.
> 
> **What you CAN trace (but not prevent):** The source of leaked content via forensic watermarking.

**Recommended layered approach for a startup:**

1. **Phase 1 (Day 1):** Signed URLs + JWT auth + HLS with fMP4 segments
   - Stops 95% of casual piracy
   - Cost: $0 additional
   - Complexity: Low

2. **Phase 2 (Month 3-6):** Add concurrent stream limits + device binding
   - Stops account sharing abuse
   - Cost: Minimal
   - Complexity: Low-Medium

3. **Phase 3 (Month 6-12):** Add Widevine DRM (via a service provider)
   - Stops intermediate piracy
   - Cost: $500-2,000/month for license server
   - Complexity: High

4. **Phase 4 (Year 2+):** Add forensic watermarking + FairPlay
   - Enables leak tracing
   - Cost: $10,000+/year
   - Complexity: Very High

---

---

## Part 8: What Big Companies Actually Do

---

### 8.1 Netflix

**Architecture:**
```
┌─────────────────────────────────────────────────────────┐
│                    NETFLIX ARCHITECTURE                   │
│                                                          │
│  INGEST:                                                 │
│  • Studios upload mezzanine files (ProRes, DNxHD)        │
│  • ~15,000 titles, each with 50-100 renditions           │
│  • Total library: ~10 petabytes+                        │
│                                                          │
│  ENCODING:                                               │
│  • Per-title encoding: Each title gets a custom          │
│    encoding ladder based on content complexity            │
│  • A slow, dialogue-heavy drama might get:               │
│    1080p at 3 Mbps (looks great)                         │
│  • A fast-action blockbuster might need:                 │
│    1080p at 8 Mbps (same visual quality)                 │
│  • Uses H.264, HEVC, VP9, and AV1                       │
│  • Shot-based encoding: Analyze each shot individually   │
│                                                          │
│  STREAMING:                                              │
│  • DASH with fMP4 (primary)                              │
│  • HLS for Apple devices                                 │
│  • Custom ABR: Buffer-based (BBA variant)                │
│  • 4-second segments                                     │
│                                                          │
│  CDN:                                                    │
│  • Open Connect: Netflix's own CDN                       │
│  • Physical appliances placed inside ISP data centers    │
│  • 1,000+ locations worldwide                            │
│  • Serves 95%+ of traffic from edge (within ISP)        │
│  • Result: Netflix traffic doesn't traverse the internet │
│                                                          │
│  SECURITY:                                               │
│  • Widevine L1 (Android), L3 (Chrome/Firefox)            │
│  • FairPlay (Safari/iOS)                                 │
│  • PlayReady (Edge/Xbox/Smart TVs)                       │
│  • A/B forensic watermarking                             │
│  • Concurrent stream limits (2-4 based on plan)          │
│  • Device limits                                         │
│  • Household verification (IP-based, 2023+)              │
│                                                          │
│  SCALE:                                                  │
│  • 200+ million subscribers                              │
│  • 15%+ of global internet downstream traffic            │
│  • Microservices architecture (hundreds of services)     │
│  • Everything runs on AWS + Open Connect                 │
└─────────────────────────────────────────────────────────┘
```

**Key innovations:**
- **Per-title encoding**: Instead of one encoding ladder for all content, Netflix analyzes each title's visual complexity and creates a custom ladder. This saves 20-50% bandwidth.
- **Shot-based encoding**: Breaking videos into individual shots and encoding each with optimal parameters.
- **Open Connect**: Building their own CDN saved Netflix $1B+ in CDN costs and gives them better quality control.
- **VMAF**: Netflix developed their own video quality metric (Video Multi-Method Assessment Fusion) to objectively measure perceived quality.

**What's practical for a startup:** Per-title encoding (using FFmpeg's CRF mode with bitrate caps), standard CDN (CloudFront/Cloudflare), HLS streaming. Open Connect is not feasible.

---

### 8.2 YouTube

**Architecture:**
```
┌─────────────────────────────────────────────────────────┐
│                    YOUTUBE ARCHITECTURE                   │
│                                                          │
│  INGEST:                                                 │
│  • 500+ hours of video uploaded per minute               │
│  • Accepts virtually any format                          │
│  • Automatic content moderation (ML-based)               │
│                                                          │
│  ENCODING:                                               │
│  • Multiple codecs: VP9 (primary), AV1 (growing), H.264 │
│  • Quality levels: 144p to 8K (4320p)                    │
│  • HDR support (VP9.2, AV1)                              │
│  • ~8-12 renditions per video                            │
│  • Enormous encoding cluster (Google's Borg)             │
│                                                          │
│  STREAMING:                                              │
│  • DASH with fMP4 (primary for web)                      │
│  • HLS for iOS                                           │
│  • Custom adaptive bitrate algorithm                     │
│  • Very short segments (~2 seconds)                      │
│  • Chunked transfer encoding for ultra-low latency       │
│                                                          │
│  CDN:                                                    │
│  • Google's global network                               │
│  • Edge nodes in 80+ countries                           │
│  • Video content cached at Google edge, not third-party  │
│                                                          │
│  SECURITY:                                               │
│  • Widevine (for YouTube Premium offline/background)     │
│  • Signed URLs with short TTL                            │
│  • Rate limiting                                         │
│  • Content ID (copyright detection, not anti-piracy)     │
│  • No DRM for standard YouTube (ad-supported model)      │
│                                                          │
│  SCALE:                                                  │
│  • 2+ billion monthly active users                       │
│  • ~700,000 hours of video watched per minute            │
│  • Exabytes of storage                                   │
│  • Custom infrastructure (Borg, Spanner, Bigtable)       │
└─────────────────────────────────────────────────────────┘
```

**Key innovations:**
- **VP9/AV1 push**: YouTube drove VP9 adoption and is the largest deployer of AV1. Royalty-free codecs save YouTube hundreds of millions in licensing.
- **Adaptive encoding**: Re-encode popular videos with better settings/newer codecs. Long-tail videos stay at basic encoding.
- **Two-pass encoding**: For popular content, YouTube does a more expensive encoding pass to save bandwidth long-term.

**What's practical for a startup:** Accept-anything upload pipeline with FFmpeg normalization. Standard CDN. HLS primary with DASH as secondary.

---

### 8.3 Udemy

**Architecture:**
```
┌─────────────────────────────────────────────────────────┐
│                    UDEMY ARCHITECTURE                     │
│                                                          │
│  CONTENT:                                                │
│  • User-generated educational content                    │
│  • 200,000+ courses, millions of videos                  │
│  • Lower production quality (webcam recordings)          │
│                                                          │
│  STREAMING:                                              │
│  • HLS with H.264                                        │
│  • 360p, 480p, 720p, 1080p                               │
│  • Adaptive bitrate streaming                            │
│                                                          │
│  SECURITY:                                               │
│  • Widevine DRM (L3 on desktop browsers)                 │
│  • Token-based authentication                            │
│  • Encrypted HLS segments                                │
│  • Concurrent stream limits                              │
│  • Visible watermarking (user email overlay)              │
│  • Anti-devtools detection (limited effectiveness)        │
│  • Disabled right-click on video                          │
│                                                          │
│  INFRASTRUCTURE:                                         │
│  • AWS-based                                              │
│  • CloudFront CDN                                        │
│  • AWS Elemental MediaConvert for transcoding            │
│                                                          │
│  PIRACY REALITY:                                         │
│  • Udemy courses are widely pirated despite DRM           │
│  • Screen recording is the primary leak vector            │
│  • Watermarking helps trace some leaks                    │
│  • DMCA takedowns are their primary anti-piracy tool     │
└─────────────────────────────────────────────────────────┘
```

**What's practical for a startup:** Udemy's stack is very achievable — HLS + CloudFront + DRM service provider. Their security approach is pragmatic: DRM + watermarking + DMCA takedowns. They accept that determined pirates will succeed and focus on making it inconvenient enough that most users pay.

---

### 8.4 Coursera

**Architecture:**
```
┌─────────────────────────────────────────────────────────┐
│                   COURSERA ARCHITECTURE                   │
│                                                          │
│  CONTENT:                                                │
│  • University-produced content (higher quality)          │
│  • Lectures, labs, quizzes integrated with video          │
│                                                          │
│  STREAMING:                                              │
│  • HLS with H.264                                        │
│  • Cloudflare CDN                                        │
│  • Video.js player with custom plugins                   │
│                                                          │
│  SECURITY:                                               │
│  • Token-based authentication                            │
│  • Signed URLs                                           │
│  • Limited DRM (some content uses Widevine)              │
│  • Progressive approach: Many free courses don't have DRM│
│  • Focus on value-add (certificates, grading) rather     │
│    than pure content protection                          │
│                                                          │
│  KEY INSIGHT:                                            │
│  Coursera's primary value is not the video content       │
│  itself (much of it is from public university lectures). │
│  The value is the platform: certificates, grading,       │
│  peer interaction, employer recognition. Content          │
│  protection is secondary.                                │
└─────────────────────────────────────────────────────────┘
```

---

### 8.5 Disney+

**Architecture:**
```
┌─────────────────────────────────────────────────────────┐
│                   DISNEY+ ARCHITECTURE                    │
│                                                          │
│  CONTENT:                                                │
│  • Premium studio content (highest quality)              │
│  • 4K HDR Dolby Vision + Dolby Atmos                     │
│  • Massive library (Disney, Marvel, Star Wars, Pixar)    │
│                                                          │
│  STREAMING:                                              │
│  • DASH (primary) + HLS (Apple devices)                  │
│  • HEVC (4K), H.264 (fallback)                           │
│  • CMAF (Common Media Application Format) segments       │
│                                                          │
│  SECURITY:                                               │
│  • Full multi-DRM: Widevine + FairPlay + PlayReady       │
│  • Widevine L1 required for HD/4K on Android             │
│  • HDCP 2.2 required for 4K output                       │
│  • Forensic watermarking (Nagra)                          │
│  • Concurrent stream limits (4 streams)                   │
│  • Device limits (10 registered devices)                  │
│  • Geographic restrictions (licensing)                    │
│                                                          │
│  INFRASTRUCTURE:                                         │
│  • Built on BAMTech (now Disney Streaming Services)       │
│  • AWS-based infrastructure                               │
│  • Multi-CDN (Akamai + CloudFront + Lumen)               │
│  • Launched to 10 million subscribers in 24 hours         │
│  • Required massive CDN capacity planning                 │
└─────────────────────────────────────────────────────────┘
```

---

### 8.6 Prime Video

**Architecture:**
```
┌─────────────────────────────────────────────────────────┐
│                  PRIME VIDEO ARCHITECTURE                 │
│                                                          │
│  NOTABLE ARCHITECTURE EVOLUTION:                         │
│  • Originally built as distributed microservices          │
│  • In 2023, publicly documented moving key components    │
│    to a monolithic architecture for cost reduction        │
│  • 90% cost reduction for their monitoring service       │
│  • Key lesson: Microservices aren't always the answer    │
│                                                          │
│  STREAMING:                                              │
│  • DASH + HLS (dual manifest)                            │
│  • HEVC, H.264, AV1 (select titles)                      │
│  • AWS Elemental for encoding                            │
│                                                          │
│  SECURITY:                                               │
│  • Multi-DRM (Widevine, FairPlay, PlayReady)             │
│  • Forensic watermarking                                 │
│  • Concurrent limits (3 streams)                          │
│  • Geographic restrictions                                │
│                                                          │
│  CDN:                                                    │
│  • CloudFront (AWS's own CDN, obviously)                 │
│  • S3 for origin storage                                 │
│                                                          │
│  KEY INSIGHT:                                            │
│  Amazon owns the cloud infrastructure (AWS). This gives  │
│  them unique cost advantages and deep integration. Their │
│  encoding pipeline uses AWS Elemental services that are  │
│  available to any AWS customer.                          │
└─────────────────────────────────────────────────────────┘
```

---

### 8.7 What's Practical for a Startup?

```
┌─────────────────────────────────────────────────────────────────┐
│              STARTUP vs. BIG COMPANY COMPARISON                  │
│                                                                  │
│  ┌─────────────────────┬──────────────┬───────────────────────┐  │
│  │ Component           │ Big Company  │ Startup Alternative   │  │
│  ├─────────────────────┼──────────────┼───────────────────────┤  │
│  │ Encoding            │ Custom       │ FFmpeg on Celery      │  │
│  │                     │ hardware     │ workers (or AWS       │  │
│  │                     │              │ Elemental for managed)│  │
│  │                     │              │                       │  │
│  │ CDN                 │ Custom CDN   │ CloudFront or         │  │
│  │                     │ (Netflix OC) │ Cloudflare R2+CDN     │  │
│  │                     │              │                       │  │
│  │ Codec               │ AV1+HEVC+   │ H.264 only            │  │
│  │                     │ H.264+VP9   │ (add AV1 later)       │  │
│  │                     │              │                       │  │
│  │ Storage             │ Petabytes    │ S3 or R2 with         │  │
│  │                     │ (custom)     │ lifecycle policies    │  │
│  │                     │              │                       │  │
│  │ Streaming Protocol  │ DASH + HLS   │ HLS only (fMP4)      │  │
│  │                     │              │                       │  │
│  │ Player              │ Custom       │ HLS.js or Shaka       │  │
│  │                     │ (Netflix)    │ Player + custom UI    │  │
│  │                     │              │                       │  │
│  │ DRM                 │ Multi-DRM    │ Widevine L3 via       │  │
│  │                     │ (L1 + FP +   │ service provider      │  │
│  │                     │  PR)         │ (add FairPlay later)  │  │
│  │                     │              │                       │  │
│  │ Watermarking        │ Forensic +   │ Visible watermark     │  │
│  │                     │ A/B          │ (client-side)         │  │
│  │                     │              │                       │  │
│  │ ABR                 │ Custom       │ HLS.js default ABR    │  │
│  │                     │ algorithm    │ (bandwidth-based)     │  │
│  │                     │              │                       │  │
│  │ Analytics           │ Custom       │ Client-side events    │  │
│  │                     │ pipeline     │ → Django API →        │  │
│  │                     │ (Kafka+Spark)│ PostgreSQL            │  │
│  │                     │              │                       │  │
│  │ Encoding Ladder     │ Per-title    │ Fixed ladder          │  │
│  │                     │ optimization │ (360/480/720/1080)    │  │
│  │                     │              │                       │  │
│  │ Monthly Infra Cost  │ $M+          │ $200-2000             │  │
│  │ (at startup scale)  │              │                       │  │
│  └─────────────────────┴──────────────┴───────────────────────┘  │
└─────────────────────────────────────────────────────────────────┘
```
