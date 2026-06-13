# Production-Grade Video Streaming Platform — Technical Report (Part 2)

## Part 4: Video Player Internals

A modern video player is not simply a `<video>` element with a `src` attribute. It is a complex state machine composed of multiple interacting subsystems. This section provides a component-by-component breakdown.

---

### 4.1 Player Architecture Overview

```
┌─────────────────────────────────────────────────────────────────────────┐
│                        VIDEO PLAYER ARCHITECTURE                        │
│                                                                         │
│  ┌───────────────────────────────────────────────────────────────────┐  │
│  │                        UI LAYER (Controls)                        │  │
│  │                                                                   │  │
│  │  ┌──────┐ ┌────────┐ ┌─────────┐ ┌────────┐ ┌──────┐ ┌───────┐  │  │
│  │  │Play/ │ │Seek    │ │Quality  │ │Volume  │ │Full  │ │Caption│  │  │
│  │  │Pause │ │Bar     │ │Selector │ │Control │ │Screen│ │Toggle │  │  │
│  │  └──┬───┘ └───┬────┘ └────┬────┘ └───┬────┘ └──┬───┘ └───┬───┘  │  │
│  │     │         │           │           │         │         │       │  │
│  └─────┼─────────┼───────────┼───────────┼─────────┼─────────┼──────┘  │
│        │         │           │           │         │         │          │
│  ┌─────┴─────────┴───────────┴───────────┴─────────┴─────────┴──────┐  │
│  │                     STATE MANAGER                                 │  │
│  │                                                                   │  │
│  │  State: { playing, currentTime, duration, buffered, volume,       │  │
│  │           muted, quality, playbackRate, fullscreen, loading,      │  │
│  │           error, captions, audioTrack, pip }                      │  │
│  └──────────────────────────┬────────────────────────────────────────┘  │
│                             │                                           │
│  ┌──────────────────────────┴────────────────────────────────────────┐  │
│  │                    PLAYBACK ENGINE                                 │  │
│  │                                                                   │  │
│  │  ┌──────────────┐  ┌──────────────┐  ┌────────────────────────┐  │  │
│  │  │ Streaming    │  │ Buffer       │  │ ABR Controller         │  │  │
│  │  │ Client       │  │ Manager      │  │ (quality switching)    │  │  │
│  │  │ (HLS.js)     │  │              │  │                        │  │  │
│  │  └──────┬───────┘  └──────┬───────┘  └────────────┬───────────┘  │  │
│  │         │                 │                        │              │  │
│  │  ┌──────┴─────────────────┴────────────────────────┴───────────┐  │  │
│  │  │              Media Source Extensions (MSE) API              │  │  │
│  │  │  - SourceBuffer (video)                                    │  │  │
│  │  │  - SourceBuffer (audio)                                    │  │  │
│  │  └────────────────────────┬───────────────────────────────────┘  │  │
│  │                           │                                      │  │
│  │  ┌────────────────────────┴───────────────────────────────────┐  │  │
│  │  │              Browser Decoder (hardware-accelerated)        │  │  │
│  │  │  - H.264 / VP9 / AV1 decode                               │  │  │
│  │  │  - AAC / Opus decode                                       │  │  │
│  │  └────────────────────────┬───────────────────────────────────┘  │  │
│  │                           │                                      │  │
│  │  ┌────────────────────────┴───────────────────────────────────┐  │  │
│  │  │              <video> Element (Renderer)                    │  │  │
│  │  │  - Composites decoded frames to screen                     │  │  │
│  │  │  - Outputs decoded audio to speakers                       │  │  │
│  │  └───────────────────────────────────────────────────────────┘  │  │
│  └───────────────────────────────────────────────────────────────────┘  │
│                                                                         │
│  ┌───────────────────────────────────────────────────────────────────┐  │
│  │                   TELEMETRY / ANALYTICS                           │  │
│  │                                                                   │  │
│  │  Collects: TTFF, rebuffer events, quality changes, errors,       │  │
│  │  bandwidth estimates, buffer health, seek events, watch time      │  │
│  └───────────────────────────────────────────────────────────────────┘  │
└─────────────────────────────────────────────────────────────────────────┘
```

---

### 4.2 Playback Engine

#### How Playback Starts

When the user triggers playback, the following sequence occurs inside the player:

```
1. Create MediaSource object
   └── const mediaSource = new MediaSource();
   
2. Create object URL from MediaSource
   └── videoElement.src = URL.createObjectURL(mediaSource);
   
3. Wait for 'sourceopen' event on MediaSource
   └── mediaSource.addEventListener('sourceopen', () => { ... });
   
4. Create SourceBuffers for video and audio
   └── const videoBuffer = mediaSource.addSourceBuffer('video/mp4; codecs="avc1.640028"');
   └── const audioBuffer = mediaSource.addSourceBuffer('audio/mp4; codecs="mp4a.40.2"');
   
5. Fetch master manifest (master.m3u8)
   └── Parse available quality levels
   
6. Select initial quality (conservative — typically lowest or medium)
   
7. Fetch media playlist for selected quality
   └── Parse segment list
   
8. Fetch initialization segment (init.mp4)
   └── Contains codec configuration (moov atom with SPS/PPS for H.264)
   └── Append to SourceBuffer: videoBuffer.appendBuffer(initSegmentData);
   
9. Fetch first media segment(s)
   └── Download segment_000.m4s
   └── Append to SourceBuffer: videoBuffer.appendBuffer(segmentData);
   
10. Browser decodes frames from SourceBuffer
    └── Hardware-accelerated H.264/VP9/AV1 decode
    
11. First frame rendered → TTFF achieved
    └── videoElement.play() resolves
    
12. Continue fetching segments to fill buffer
    └── Maintain 15-30 seconds of buffered data ahead
```

#### Decoding Process

The browser's media decoder operates in a pipeline:

```
SourceBuffer Data                    Decoded Frames
(compressed bytes)                   (raw pixels + PCM audio)

┌──────────────┐    ┌──────────────┐    ┌──────────────┐    ┌──────────┐
│ Demuxer      │───▶│ Video Decoder│───▶│ Color Space  │───▶│ Compositor│
│              │    │ (H.264 HW    │    │ Conversion   │    │ (render   │
│ Separates    │    │  accelerated)│    │ (YUV → RGB)  │    │  to       │
│ video/audio  │    │              │    │              │    │  canvas)  │
│ from fMP4    │    │              │    │              │    │           │
└──────────────┘    └──────────────┘    └──────────────┘    └──────────┘
                    
                    ┌──────────────┐    ┌──────────────┐
                    │ Audio Decoder│───▶│ Audio Output  │
                    │ (AAC/Opus)   │    │ (Web Audio   │
                    │              │    │  Context or   │
                    │              │    │  default)     │
                    └──────────────┘    └──────────────┘
```

**Hardware acceleration**: Modern browsers use the GPU's fixed-function video decode hardware. On a modern laptop, decoding 4K H.264 uses <5% CPU thanks to Intel Quick Sync, AMD VCN, or NVIDIA NVDEC. Without hardware acceleration, 4K decode would saturate the CPU.

#### Audio/Video Synchronization

The browser maintains synchronization using **presentation timestamps (PTS)** embedded in each frame:

1. Each video frame has a PTS (e.g., `frame PTS = 3.042s`)
2. Each audio sample has a PTS (e.g., `audio PTS = 3.040s`)
3. The browser's media pipeline aligns them using the `<video>` element's timeline
4. If drift exceeds ~40ms, the browser either drops/duplicates video frames or resamples audio

**Common sync issues and solutions:**

| Issue | Cause | Solution |
|---|---|---|
| Audio ahead of video | Slow video decode | Player drops B-frames to catch up, or the browser skips rendering some frames |
| Video ahead of audio | Audio buffer underrun | Player pauses momentarily until audio catches up |
| Permanent drift | Incorrect PTS in source, or encoder bug | Re-transcode with fixed timestamps. During playback, detect drift and resync by adjusting `currentTime` |
| Drift after seek | Seek lands between keyframes | Decode from nearest keyframe but suppress rendering until target PTS is reached |

#### Seeking Behavior

Seeking is one of the most complex operations in a video player:

```
User drags seek bar to 45:30
          │
          ▼
┌──────────────────┐
│ 1. Pause current │
│    downloads     │
│    (abort fetch) │
└────────┬─────────┘
         │
         ▼
┌──────────────────┐
│ 2. Calculate     │
│    target segment│
│    number from   │
│    seek time     │
│                  │
│    time = 45:30  │
│    seg_duration  │
│    = 6s          │
│    target_seg =  │
│    45*60+30 / 6  │
│    = 455         │
└────────┬─────────┘
         │
         ▼
┌──────────────────┐
│ 3. Check if      │
│    target is in  │
│    buffer        │
│    (buffered     │
│     ranges API)  │
│                  │
│  If YES → just   │
│  set currentTime │
│  (instant seek)  │
│                  │
│  If NO → flush   │
│  buffer & fetch  │
│  new segments    │
└────────┬─────────┘
         │ (cache miss)
         ▼
┌──────────────────┐
│ 4. Flush source  │
│    buffers       │
│    (remove old   │
│     data)        │
│                  │
│  videoBuffer     │
│  .remove(0, end) │
└────────┬─────────┘
         │
         ▼
┌──────────────────┐
│ 5. Fetch segment │
│    #455 from CDN │
│    (+next 1-2    │
│    segments)     │
└────────┬─────────┘
         │
         ▼
┌──────────────────┐
│ 6. Append to     │
│    SourceBuffer  │
│    Decode from   │
│    keyframe      │
│    (segment      │
│     start)       │
│                  │
│  If seek target  │
│  is mid-segment: │
│  decode from     │
│  segment start   │
│  but display     │
│  from target PTS │
└────────┬─────────┘
         │
         ▼
┌──────────────────┐
│ 7. Resume        │
│    playback at   │
│    new position  │
│                  │
│  Show first      │
│  frame at seek   │
│  target          │
│  Hide spinner    │
└──────────────────┘
```

**Seek edge cases:**

| Edge Case | Handling |
|---|---|
| User scrubs rapidly (dragging seek bar back and forth) | Debounce seek operations. Only execute the final seek position after the user releases the scrub handle. Cancel in-flight segment fetches for intermediate positions. |
| Seek to very end of video | Load the last segment. When it finishes playing, fire the `ended` event. |
| Seek to before the start | Clamp to 0. |
| Seek during initial buffering | Queue the seek operation. Execute after the player is ready. |
| Seek to a position in a different quality level | If the user changed quality and then seeks, ensure the new segment is fetched at the correct quality level. |
| Network failure during seek | Show loading spinner. Retry the segment fetch. If persistent, show error with retry button. |

---

### 4.3 Player Controls — Detailed Breakdown

#### Play/Pause

**Internal Logic:**
```javascript
// Simplified play/pause state machine
class PlayPauseController {
  states = {
    IDLE: 'idle',           // Initial state, nothing loaded
    LOADING: 'loading',     // Fetching manifest/first segments
    PLAYING: 'playing',     // Active playback
    PAUSED: 'paused',       // User paused
    BUFFERING: 'buffering', // Playing but buffer empty
    ENDED: 'ended',         // Video reached the end
    ERROR: 'error',         // Unrecoverable error
  };

  async play() {
    if (this.state === 'idle') {
      this.state = 'loading';
      await this.loadManifest();
      await this.fetchInitialSegments();
    }
    
    try {
      // videoElement.play() returns a Promise
      // It can reject if:
      // - Browser requires user gesture (autoplay policy)
      // - Media source is not ready
      // - Decode error
      await this.videoElement.play();
      this.state = 'playing';
    } catch (error) {
      if (error.name === 'NotAllowedError') {
        // Autoplay blocked by browser policy
        // Retry with muted audio (muted autoplay is always allowed)
        this.videoElement.muted = true;
        await this.videoElement.play();
        this.showUnmutePrompt();
      } else if (error.name === 'AbortError') {
        // play() was interrupted by pause() — ignore
      } else {
        this.state = 'error';
        this.showError(error);
      }
    }
  }

  pause() {
    this.videoElement.pause();
    this.state = 'paused';
    // Continue buffering ahead even when paused
    // (up to a lower limit, e.g., 30s instead of 60s)
  }
}
```

**Edge Cases:**
- **Autoplay policy**: Modern browsers block autoplay with audio. The player must handle `NotAllowedError` by either muting or waiting for user gesture. Chrome, Firefox, Safari all have different policies.
- **Play/pause race condition**: If the user clicks play and immediately clicks pause (before the play Promise resolves), `play()` returns an `AbortError`. This must be caught and ignored.
- **Background tab**: Some browsers throttle or suspend video playback in background tabs. The player should detect `visibilitychange` events and handle accordingly.

#### Seek Bar

**Internal Logic:**

The seek bar is a composite UI component:

```
┌─────────────────────────────────────────────────────────┐
│ Seek Bar                                                 │
│                                                          │
│  ┌────────────────────────────────────────────────────┐  │
│  │░░░░░░░░░░░████████████████████▓▓▓▓▓▓▓▓▓│          │  │
│  └────────────────────────────────────────────────────┘  │
│   ░ = Played    █ = Buffered    ▓ = Unbuffered  │ = Handle│
│                                                          │
│  Hover → Show thumbnail preview at that timestamp        │
│  Click → Seek to clicked position                        │
│  Drag  → Scrub (debounced seek)                         │
│                                                          │
│  Chapters: |───Ch1───|───Ch2───|─────Ch3─────|──Ch4──|   │
└─────────────────────────────────────────────────────────┘
```

**State management:**
```javascript
class SeekBarController {
  update() {
    const progress = this.video.currentTime / this.video.duration;
    this.playedBar.style.width = `${progress * 100}%`;
    
    // Buffered ranges (can be non-contiguous!)
    // The video.buffered property returns a TimeRanges object
    // with potentially multiple ranges after seeking
    const buffered = this.video.buffered;
    this.renderBufferedRanges(buffered);
  }
  
  onSeek(clickPosition) {
    const seekTime = (clickPosition / this.barWidth) * this.video.duration;
    
    // Clamp to valid range
    const clampedTime = Math.max(0, Math.min(seekTime, this.video.duration - 0.1));
    
    this.video.currentTime = clampedTime;
  }
  
  onHover(hoverPosition) {
    const hoverTime = (hoverPosition / this.barWidth) * this.video.duration;
    
    // Show thumbnail preview
    // Thumbnails are from a pre-generated sprite sheet
    const thumbIndex = Math.floor(hoverTime / this.thumbnailInterval);
    const spriteX = (thumbIndex % this.spriteCols) * this.thumbWidth;
    const spriteY = Math.floor(thumbIndex / this.spriteCols) * this.thumbHeight;
    
    this.thumbnailPreview.style.backgroundPosition = 
      `-${spriteX}px -${spriteY}px`;
    this.thumbnailPreview.style.left = `${hoverPosition}px`;
  }
}
```

**Thumbnail preview implementation:**
During transcoding, generate a VTT file that maps time ranges to sprite sheet coordinates:

```vtt
WEBVTT

00:00:00.000 --> 00:00:10.000
sprite.jpg#xywh=0,0,160,90

00:00:10.000 --> 00:00:20.000
sprite.jpg#xywh=160,0,160,90

00:00:20.000 --> 00:00:30.000
sprite.jpg#xywh=320,0,160,90
```

#### Quality Selector

**Internal Logic:**

```javascript
class QualitySelector {
  constructor(hls) {
    // HLS.js exposes available quality levels
    this.levels = hls.levels; // Array of quality level objects
    this.currentLevel = hls.currentLevel;
    this.autoMode = true; // ABR auto-switching enabled
  }
  
  setQuality(levelIndex) {
    if (levelIndex === -1) {
      // Auto mode: let ABR algorithm decide
      this.hls.currentLevel = -1; // -1 = auto in HLS.js
      this.autoMode = true;
    } else {
      // Manual mode: force specific quality
      this.hls.currentLevel = levelIndex;
      this.autoMode = false;
    }
    
    // Quality switch takes effect at the next segment boundary
    // Current segment continues playing at old quality
    // The switch is not instantaneous — it happens when the
    // next segment is fetched
  }
  
  // Display options
  getOptions() {
    return [
      { label: 'Auto', value: -1, 
        description: `Auto (${this.getCurrentLabel()})` },
      ...this.levels.map((level, i) => ({
        label: `${level.height}p`,
        value: i,
        bitrate: level.bitrate,
        // Show bandwidth requirement
        description: `${level.height}p (${(level.bitrate/1000000).toFixed(1)} Mbps)`
      }))
    ];
  }
}
```

**Edge Cases:**
- **Quality level not available**: If the source video is 720p max, don't show 1080p option.
- **Quality switch during seek**: If the user seeks while switching quality, prioritize the seek and apply quality change to the newly fetched segments.
- **DRM license change**: Some DRM setups require a new license when switching between quality levels (different encryption keys). Handle license re-acquisition transparently.

#### Volume Control

**Internal Logic:**
```javascript
class VolumeController {
  constructor(videoElement) {
    this.video = videoElement;
    this.previousVolume = 1.0; // For unmute restoration
    
    // Volume is stored in localStorage for persistence across sessions
    const saved = localStorage.getItem('player_volume');
    if (saved !== null) {
      this.video.volume = parseFloat(saved);
    }
  }
  
  setVolume(value) {
    // Clamp to [0, 1]
    const clamped = Math.max(0, Math.min(1, value));
    this.video.volume = clamped;
    
    if (clamped > 0 && this.video.muted) {
      this.video.muted = false;
    }
    if (clamped === 0) {
      this.video.muted = true;
    }
    
    localStorage.setItem('player_volume', clamped);
  }
  
  toggleMute() {
    if (this.video.muted) {
      this.video.muted = false;
      this.video.volume = this.previousVolume || 0.5;
    } else {
      this.previousVolume = this.video.volume;
      this.video.muted = true;
    }
  }
}
```

**Edge Cases:**
- **Volume vs. Mute**: These are independent states. `volume = 0.5` with `muted = true` means sound is off but the volume slider shows 50%. When unmuting, restore to 50%.
- **System volume**: The player has no control over the system volume. The player volume is a multiplier on the system volume.
- **Autoplay unmute**: After autoplay with muted audio, show a prominent "Click to unmute" overlay.

#### Playback Speed Controls

**Internal Logic:**
```javascript
class PlaybackSpeedController {
  speeds = [0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 1.75, 2.0];
  
  setSpeed(rate) {
    this.video.playbackRate = rate;
    // The browser handles:
    // - Time-stretching audio (pitch correction at most speeds)
    // - Adjusting frame display timing
    // - Buffer consumption rate changes
    
    // Important: Changing playback rate affects buffer consumption!
    // At 2x speed, buffer is consumed twice as fast.
    // The buffer manager must account for this:
    this.bufferManager.adjustTargetBuffer(rate);
  }
}
```

**Edge Cases:**
- **Audio at extreme speeds**: Below 0.5× or above 2×, some browsers disable audio or produce artifacts. YouTube limits to 0.25×–2×.
- **Buffer consumption**: At 2× speed, 30 seconds of buffered video lasts only 15 seconds of wall-clock time. The buffer manager must increase the target buffer level proportionally.
- **Subtitle timing**: Subtitles must also display at the adjusted speed. This is handled natively by the `<track>` element.
- **Live streams**: Playback speed changes are typically disabled for live content (you can't play faster than real-time).

#### Fullscreen

**Internal Logic:**
```javascript
class FullscreenController {
  async enterFullscreen() {
    try {
      // Fullscreen API — request fullscreen on the player container,
      // not the <video> element. This way, custom controls overlay
      // the video in fullscreen mode.
      if (this.playerContainer.requestFullscreen) {
        await this.playerContainer.requestFullscreen();
      } else if (this.playerContainer.webkitRequestFullscreen) {
        await this.playerContainer.webkitRequestFullscreen(); // Safari
      }
      
      // Lock screen orientation on mobile (if applicable)
      if (screen.orientation && screen.orientation.lock) {
        try {
          await screen.orientation.lock('landscape');
        } catch (e) {
          // Orientation lock not supported or not allowed
        }
      }
    } catch (error) {
      // Fullscreen request failed
      // Common reasons:
      // - Not triggered by user gesture
      // - Browser doesn't support fullscreen
      // - Page is in an iframe without allowfullscreen
      console.warn('Fullscreen request failed:', error);
    }
  }
  
  exitFullscreen() {
    if (document.exitFullscreen) {
      document.exitFullscreen();
    } else if (document.webkitExitFullscreen) {
      document.webkitExitFullscreen();
    }
  }
  
  // Listen for fullscreen changes (user may press Escape)
  onFullscreenChange() {
    const isFullscreen = !!document.fullscreenElement;
    this.updateUI(isFullscreen);
  }
}
```

**Edge Cases:**
- **iOS Safari**: Does not support the Fullscreen API on iPhones. The `<video>` element enters native fullscreen mode, which hides custom controls. Use `webkitEnterFullscreen()` on the `<video>` element directly, but note you lose custom UI.
- **Iframe embedding**: The iframe must have the `allowfullscreen` attribute, or the Fullscreen API will throw.
- **Keyboard shortcuts**: Respond to `F` key for fullscreen toggle, `Escape` for exit. Browser may handle `Escape` natively.
- **Multi-monitor**: The fullscreen video appears on the monitor where the browser window is. Moving the browser window while fullscreen may cause issues on some systems.

#### Picture-in-Picture (PiP)

**Internal Logic:**
```javascript
class PiPController {
  async enterPiP() {
    try {
      if (document.pictureInPictureEnabled) {
        await this.videoElement.requestPictureInPicture();
      }
    } catch (error) {
      // PiP not supported, or video has disablePictureInPicture attribute,
      // or no user gesture
    }
  }
  
  exitPiP() {
    if (document.pictureInPictureElement) {
      document.exitPictureInPicture();
    }
  }
  
  // PiP window supports limited media session controls
  setupMediaSession() {
    if ('mediaSession' in navigator) {
      navigator.mediaSession.setActionHandler('play', () => this.play());
      navigator.mediaSession.setActionHandler('pause', () => this.pause());
      navigator.mediaSession.setActionHandler('seekbackward', (details) => {
        this.video.currentTime -= (details.seekOffset || 10);
      });
      navigator.mediaSession.setActionHandler('seekforward', (details) => {
        this.video.currentTime += (details.seekOffset || 10);
      });
    }
  }
}
```

**Notes:**
- PiP creates a floating video window that stays on top of other windows.
- The PiP window has minimal controls (play/pause, close). Custom controls are not available.
- Safari and Chrome have good support. Firefox support is more limited.
- **Security consideration**: DRM-protected content (Widevine L1) typically cannot enter PiP mode because the decoded frames are in a protected path.

#### Captions / Subtitles

**Internal Logic:**
```javascript
class CaptionsController {
  constructor(videoElement, hlsInstance) {
    this.video = videoElement;
    this.hls = hlsInstance;
    
    // HLS.js provides subtitle tracks from the manifest
    this.tracks = this.hls.subtitleTracks;
  }
  
  enableTrack(trackIndex) {
    // HLS.js handles fetching the WebVTT file and
    // creating a TextTrack on the <video> element
    this.hls.subtitleTrack = trackIndex;
    
    // Make the track visible
    const track = this.video.textTracks[trackIndex];
    track.mode = 'showing'; // 'showing' | 'hidden' | 'disabled'
  }
  
  disableAll() {
    for (const track of this.video.textTracks) {
      track.mode = 'disabled';
    }
    this.hls.subtitleTrack = -1;
  }
  
  // Caption styling (user preferences)
  setStyle(options) {
    // Use ::cue CSS pseudo-element for WebVTT styling
    const style = document.createElement('style');
    style.textContent = `
      video::cue {
        font-size: ${options.fontSize || '100%'};
        color: ${options.color || 'white'};
        background-color: ${options.bgColor || 'rgba(0,0,0,0.8)'};
        font-family: ${options.fontFamily || 'sans-serif'};
      }
    `;
    document.head.appendChild(style);
  }
}
```

**Edge Cases:**
- **Caption timing drift**: If the source video was re-timed during transcoding (frame rate conversion), subtitles may drift. Always validate subtitle sync during processing.
- **Overlapping cues**: Multiple subtitles shown simultaneously (e.g., two speakers). The browser's cue renderer handles stacking.
- **Right-to-left languages**: WebVTT supports `direction` and `writing-mode` for Arabic, Hebrew, etc.
- **Styling limitations**: `::cue` CSS support varies by browser. Some styling options (text-shadow, outline) are not universally supported.

#### Audio Track Selector

**Internal Logic:**
```javascript
class AudioTrackSelector {
  constructor(hlsInstance) {
    this.hls = hlsInstance;
    // Audio tracks from HLS manifest
    // e.g., [{ name: "English", lang: "en" }, { name: "Spanish", lang: "es" }]
    this.tracks = this.hls.audioTracks;
  }
  
  switchTrack(trackIndex) {
    this.hls.audioTrack = trackIndex;
    // HLS.js will:
    // 1. Start fetching audio segments from the new track's playlist
    // 2. Cross-fade or hard-switch at the next segment boundary
    // 3. Maintain A/V sync automatically
  }
}
```

---

---

## Part 5: Playback Lifecycle — Detailed Event Handling

This section describes exactly what happens internally for each user action and system event.

---

### 5.1 User Clicks Play

```
Timeline:
──────────────────────────────────────────────────────────────────
 0ms        50ms       200ms      500ms      1000ms     2000ms
  │          │          │          │           │          │
  ▼          ▼          ▼          ▼           ▼          ▼
 Click    State →     Manifest   Quality     First      Play
 event    LOADING     fetched    selected    segment    starts
          Show        Parse      Estimate    decoded
          spinner     variants   bandwidth
──────────────────────────────────────────────────────────────────

Internal sequence:

1. EVENT: click on play button
   → player.state = LOADING
   → UI: show loading spinner, hide play button

2. API CALL: GET /api/v1/videos/{id}/stream/
   → Django validates JWT
   → Django checks user permissions
   → Django generates signed CDN URL
   → Returns: { manifest_url, token, expires_at }

3. HLS.js: loadSource(manifest_url)
   → Fetch master.m3u8 from CDN
   → Parse available levels:
     [{height:360, bitrate:800000}, {height:720, bitrate:2800000}, ...]
   → EVENT: Hls.Events.MANIFEST_PARSED

4. ABR: Select initial quality
   → Check saved bandwidth estimate from previous session (localStorage)
   → If no saved estimate: start conservative (480p or lowest)
   → If saved estimate exists: use it with 0.7 safety margin

5. HLS.js: Fetch media playlist (e.g., 720p/playlist.m3u8)
   → Parse segment list:
     [seg_000.m4s (6.0s), seg_001.m4s (6.0s), ...]

6. HLS.js: Fetch init.mp4 (initialization segment)
   → Append to SourceBuffer
   → MediaSource now knows the codec configuration

7. HLS.js: Fetch seg_000.m4s, seg_001.m4s
   → Append to SourceBuffer
   → Browser begins decoding

8. EVENT: video.canplay
   → Enough data decoded to start playback

9. videoElement.play()
   → If autoplay blocked: catch NotAllowedError, mute and retry
   → If successful: player.state = PLAYING
   → UI: hide spinner, show pause button

10. EVENT: video.playing
    → Start telemetry: record TTFF (Time to First Frame)
    → Begin continuous buffer management

11. ONGOING: Buffer maintenance loop
    → While playing, continuously fetch upcoming segments
    → Target: 30 seconds buffer ahead of currentTime
    → Monitor bandwidth and adjust quality (ABR)
```

---

### 5.2 User Seeks to Another Timestamp

```
1. EVENT: seekbar click/drag at 45:30
   → player.seeking = true
   → UI: show loading spinner

2. CALCULATE target segment:
   → targetTime = 45 * 60 + 30 = 2730 seconds
   → segmentDuration = 6 seconds
   → targetSegment = floor(2730 / 6) = 455
   → offsetInSegment = 2730 % 6 = 0 seconds

3. CHECK buffer:
   → video.buffered contains TimeRanges
   → Check if 2730s falls within any buffered range
   → If buffered: instant seek (no network request needed)
   → If not buffered: continue to step 4

4. ABORT in-flight requests:
   → Cancel any ongoing segment fetches
   → This is critical to avoid wasting bandwidth

5. FLUSH buffers:
   → sourceBuffer.remove(0, sourceBuffer.buffered.end(0))
   → Wait for 'updateend' event

6. FETCH segments at new position:
   → Download segments 455, 456, 457
   → Append to SourceBuffer

7. SET video.currentTime = 2730:
   → Browser decodes from segment 455's keyframe
   → If targetTime is mid-segment, frames before target are
     decoded but not rendered (fast-forward through them)

8. EVENT: video.seeked
   → player.seeking = false
   → UI: hide spinner
   → Resume normal buffer management from new position
```

---

### 5.3 User Changes Playback Speed

```
1. EVENT: speed selector changes to 2.0x
   → video.playbackRate = 2.0

2. IMMEDIATE EFFECTS:
   → Video frame rate doubles visually
   → Audio is time-stretched (pitch-corrected at moderate speeds)
   → Buffer consumption rate doubles

3. BUFFER ADJUSTMENT:
   → Previous target buffer: 30 seconds (at 1x = 30s wall-clock)
   → At 2x, 30 seconds of video = 15 seconds wall-clock
   → Buffer manager increases fetch-ahead to compensate
   → New target: 60 seconds of video data (= 30s wall-clock)

4. BANDWIDTH IMPACT:
   → At 2x speed, segments are consumed twice as fast
   → Effective bandwidth requirement doubles
   → ABR may need to downgrade quality if bandwidth is insufficient

5. SUBTITLE TIMING:
   → Captions advance at 2x speed automatically
   → The browser's TextTrack API handles this natively
```

---

### 5.4 User Changes Quality

```
1. EVENT: Quality selector changes from Auto to 1080p
   → hls.currentLevel = 3 (index of 1080p level)
   → ABR auto-mode disabled

2. IMMEDIATE EFFECT:
   → Current segment continues playing at old quality (720p)
   → No visual change yet

3. NEXT SEGMENT FETCH:
   → When the player needs the next segment, it fetches from
     the 1080p playlist instead of 720p
   → E.g., currently playing seg_100 (720p), next fetch is
     seg_101 (1080p)

4. QUALITY TRANSITION:
   → At the segment boundary (every 6 seconds), quality jumps
   → The viewer sees a brief quality change at the cut point
   → This is normal and expected for segment-based streaming

5. BANDWIDTH CHECK:
   → If user's bandwidth cannot sustain 1080p, segments will
     download slowly and the buffer will drain
   → If buffer drops below critical level, player may override
     the manual selection (or show a warning)

6. DRM CONSIDERATION:
   → If using different encryption keys per quality level,
     a new license request may be needed
   → This adds latency to the quality switch
```

---

### 5.5 User Enters/Exits Fullscreen

```
ENTER FULLSCREEN:
1. EVENT: fullscreen button click
   → playerContainer.requestFullscreen()
   → Browser transitions to fullscreen mode

2. UI ADJUSTMENTS:
   → Controls resize to fullscreen dimensions
   → Video element scales to fill screen (CSS: object-fit: contain)
   → Control bar font sizes increase for visibility
   → Seek bar becomes wider (more precise seeking)

3. ORIENTATION (mobile):
   → If device supports orientation lock: lock to landscape
   → screen.orientation.lock('landscape')

4. HIDE CONTROLS TIMER:
   → Start 3-second idle timer
   → If no mouse/touch activity → fade out controls
   → On mouse move → show controls, reset timer

EXIT FULLSCREEN:
1. EVENT: Escape key or fullscreen button
   → document.exitFullscreen()

2. UI ADJUSTMENTS:
   → Restore original player dimensions
   → Unlock orientation
   → Show controls briefly then resume idle-hide behavior
```

---

### 5.6 User Switches Browser Tabs / Browser Goes to Background

```
1. EVENT: document.visibilitychange
   → document.hidden === true

2. BROWSER BEHAVIOR:
   → Chrome: May throttle timers to 1/second
   → Firefox: Similar throttling
   → Safari: May suspend the page entirely after 5 minutes

3. PLAYER RESPONSE:
   → Continue buffering (if network allows)
   → Reduce buffer target (no need to buffer 60s if user isn't watching)
   → Pause telemetry events (no point tracking engagement)
   → If audio is playing: continue playback (podcast/music mode)
   → If video only: some players pause automatically

4. ON TAB RETURN (document.hidden === false):
   → Check buffer health
   → If buffer has drained: trigger rebuffer, show spinner
   → If buffer is healthy: resume seamlessly
   → Resume telemetry
   → Re-sync with server time (for live streams)
```

---

### 5.7 Network Becomes Slow

```
1. DETECTION:
   → ABR algorithm monitors segment download speed
   → Current bandwidth estimate: 5 Mbps
   → Segment download takes 3x expected time
   → Updated bandwidth estimate: 1.5 Mbps

2. ABR RESPONSE:
   → Current quality: 1080p (requires 5 Mbps)
   → Available bandwidth: 1.5 Mbps
   → Decision: downgrade to 480p (requires 1.4 Mbps)
   
3. TRANSITION:
   → Next segment fetched at 480p
   → Buffer level may drop during the transition
   → If buffer drops below 5 seconds: show brief "quality adjusting" indicator

4. HYSTERESIS:
   → Don't immediately upgrade when bandwidth improves
   → Wait for sustained improvement (3+ segments at higher speed)
   → This prevents rapid quality oscillation ("ping-pong effect")
```

---

### 5.8 Network Disconnects

```
1. DETECTION:
   → Segment fetch fails (fetch API throws TypeError or AbortError)
   → navigator.onLine === false (unreliable but useful hint)
   → Timeout on segment request (10-15 second timeout)

2. IMMEDIATE RESPONSE:
   → Continue playing from buffer (if buffer has data)
   → Do NOT immediately show error — the user may not notice
     if there's 30 seconds of buffer remaining

3. RETRY STRATEGY:
   → Attempt 1: Retry immediately
   → Attempt 2: Wait 1 second, retry
   → Attempt 3: Wait 2 seconds, retry
   → Attempt 4: Wait 4 seconds, retry
   → Attempt 5: Wait 8 seconds, retry
   → Max retries: 5-6 attempts (exponential backoff)

4. BUFFER EXHAUSTION:
   → If all retries fail and buffer runs out:
   → player.state = BUFFERING
   → Show loading spinner
   → Display message: "Check your internet connection"
   → Continue retry attempts in background

5. RECONNECTION:
   → When network returns (navigator.onLine event or successful fetch):
   → Resume fetching from where we left off
   → Gradually refill buffer
   → If the gap in buffer is small (<2 segments): seamless resume
   → If gap is large: may need to re-seek to current position

6. MANIFEST REFRESH (for live streams):
   → If manifest refresh fails, the player loses track of new segments
   → Retry manifest fetch with backoff
   → If successful: resume from the latest segment
   → If unsuccessful after 30 seconds: switch to "reconnecting" state
```

---

### 5.9 Video Stalls / Buffer Becomes Empty

```
1. DETECTION:
   → video.waiting event fires (browser has no data to decode)
   → OR: video.currentTime hasn't advanced for >250ms while state is PLAYING
   → player.state = BUFFERING

2. UI:
   → Show loading spinner overlay
   → Keep controls visible
   → Display buffer health indicator (optional)

3. RECOVERY:
   → ABR immediately downgrades quality for next segment
   → Prioritize fetching the segment immediately after currentTime
   → Once enough data is buffered (2-3 seconds), resume playback

4. STALL DETECTION HEURISTIC:
   → Track: lastKnownTime, lastCheckTime
   → Every 250ms: if video.currentTime === lastKnownTime
     AND video.paused === false AND video.seeking === false
     → Stall detected!
   → This catches edge cases where the browser doesn't fire 'waiting'

5. INFINITE LOADING PREVENTION:
   → If stalled for > 30 seconds:
     → Try reloading the current segment from a different CDN endpoint
     → Try lower quality level
     → If still stalled after 60 seconds:
       → Show "Unable to play. Check connection and try again."
       → Provide manual "Retry" button
   → Netflix/YouTube: After 45-60 seconds of stall, show error screen
```

---

### 5.10 Manifest Refresh Fails / Segment Download Fails

```
MANIFEST REFRESH FAILURE (primarily affects live, but also VOD DRM):

1. DETECT: Fetch of .m3u8 returns 403 (expired token) or network error

2. TOKEN REFRESH:
   → Call Django API to get new signed URL
   → If user session expired: redirect to login
   → If token refresh succeeds: retry manifest fetch

3. SEGMENT DOWNLOAD FAILURE:

   Possible causes and handling:
   
   ┌───────────┬──────────────────────────────────────────────┐
   │ HTTP 403  │ Signed URL expired.                          │
   │           │ → Request new signed URL from Django API     │
   │           │ → Retry with new URL                         │
   ├───────────┼──────────────────────────────────────────────┤
   │ HTTP 404  │ Segment doesn't exist (transcoding error,    │
   │           │ or CDN purge).                                │
   │           │ → Skip this segment                          │
   │           │ → Fetch next segment                         │
   │           │ → If multiple 404s: video is broken          │
   ├───────────┼──────────────────────────────────────────────┤
   │ HTTP 500  │ Server error.                                │
   │           │ → Retry with exponential backoff             │
   │           │ → Switch to backup CDN if available          │
   ├───────────┼──────────────────────────────────────────────┤
   │ Timeout   │ Network too slow or server unresponsive.     │
   │           │ → Retry with backoff                         │
   │           │ → Downgrade quality                          │
   ├───────────┼──────────────────────────────────────────────┤
   │ Network   │ No connectivity.                             │
   │ Error     │ → Play from buffer                           │
   │           │ → Retry when connection returns              │
   └───────────┴──────────────────────────────────────────────┘
```

---

---

## Part 6: Buffering and Error Handling

---

### 6.1 Buffer Management Algorithms

The buffer manager is the heartbeat of the playback engine. It decides when to fetch segments, how many to fetch, and when to evict old data.

```
Buffer Model:

         ◀──── evicted ────▶◀── played ──▶◀───── buffered ────▶◀── not loaded ──▶
         ─────────────────────────────────────────────────────────────────────────
Segments: [  1  ][  2  ][  3  ][  4  ][  5  ][  6  ][  7  ][  8  ][  9  ][ 10 ]
                                  ▲              ▲              ▲
                            currentTime    buffer end    fetch target
                            
Key parameters:
  - Target buffer:     30 seconds ahead of currentTime (adjustable)
  - Max buffer:        60 seconds (prevent excessive memory usage)
  - Min playback:      2 seconds minimum before playback starts
  - Eviction:          Remove data >30 seconds behind currentTime
  - Panic threshold:   <5 seconds of buffer → downgrade quality immediately
```

#### Buffer State Machine

```
                    ┌─────────────┐
                    │   STARTUP   │
                    │             │
                    │ Target: 2-3s│
                    │ of buffer   │
                    │ before play │
                    └──────┬──────┘
                           │ canplay
                           ▼
                    ┌─────────────┐
          ┌────────│   HEALTHY   │◀──────────┐
          │        │             │            │
          │        │ Buffer > 10s│            │
          │        │ Fetch at    │            │
          │        │ current     │            │
          │        │ quality     │            │ Buffer recovers
          │        └──────┬──────┘            │
          │               │                  │
          │    Buffer < 5s│                  │
          │               ▼                  │
          │        ┌─────────────┐            │
          │        │   WARNING   │────────────┘
          │        │             │
          │        │ Buffer < 5s │
          │        │ Downgrade   │
          │        │ quality     │
          │        └──────┬──────┘
          │               │
          │    Buffer = 0 │
          │               ▼
          │        ┌─────────────┐
          │        │   CRITICAL  │
          │        │             │
          │        │ Playback    │
          │        │ stalls.     │
          │        │ Show spinner│
          │        │ Fetch lowest│
          │        │ quality     │
          │        └──────┬──────┘
          │               │
          │    All retries │
          │    exhausted   │
          │               ▼
          │        ┌─────────────┐
          └───────▶│   ERROR     │
                   │             │
                   │ Show error  │
                   │ message     │
                   │ Retry button│
                   └─────────────┘
```

#### Startup Buffering

**Goal**: Minimize Time to First Frame (TTFF) while avoiding an immediate rebuffer.

```
Startup strategy:

1. Start at conservative quality (480p or based on saved bandwidth estimate)
2. Fetch 2-3 segments (12-18 seconds at 6s segments)
3. Begin playback as soon as 1 segment is decoded (~6 seconds of data)
4. Continue buffering while playing
5. After 3-4 segments, ABR algorithm has enough bandwidth data
   to make informed quality decisions
6. Gradually upgrade quality if bandwidth allows

Netflix approach:
- Start at lowest quality for instant playback (TTFF < 1.5s)
- Upgrade quality aggressively within the first 10-15 seconds
- User sees quality improve as they watch (acceptable tradeoff)

YouTube approach:
- Uses saved bandwidth estimate from previous sessions
- Starts at the quality level the user's connection can likely sustain
- Less visual quality change during startup
```

#### Rebuffering

Rebuffering occurs when the buffer empties during playback — the dreaded spinner.

```
Rebuffer handling:

1. DETECT: video.waiting event OR currentTime frozen for >250ms

2. RECORD: 
   → rebufferStartTime = Date.now()
   → Log event to analytics: { time, bufferLevel, quality, bandwidth }

3. RECOVER:
   → Immediately switch to lowest quality for next segment
   → Fetch 2 segments at low quality (fast download)
   → When buffer reaches 3 seconds: resume playback
   → Gradually upgrade quality over next 4-5 segments

4. RECORD END:
   → rebufferDuration = Date.now() - rebufferStartTime
   → Log to analytics
   → Key metric: rebufferRatio = totalRebufferTime / totalPlayTime
   → Target: < 0.5%
```

---

### 6.2 Error Handling and Recovery

#### Retry Strategy

```javascript
class RetryManager {
  constructor() {
    this.maxRetries = 5;
    this.baseDelay = 1000; // 1 second
    this.maxDelay = 30000; // 30 seconds
  }
  
  async fetchWithRetry(url, options = {}) {
    let lastError;
    
    for (let attempt = 0; attempt <= this.maxRetries; attempt++) {
      try {
        const controller = new AbortController();
        const timeout = setTimeout(() => controller.abort(), 15000); // 15s timeout
        
        const response = await fetch(url, {
          ...options,
          signal: controller.signal,
        });
        
        clearTimeout(timeout);
        
        if (response.ok) {
          return response;
        }
        
        // Non-retryable errors
        if (response.status === 403) {
          // Token expired — need new signed URL
          throw new TokenExpiredError();
        }
        if (response.status === 404) {
          // Segment doesn't exist — skip it
          throw new SegmentNotFoundError();
        }
        
        // Retryable errors (500, 502, 503, 429)
        lastError = new HttpError(response.status);
        
      } catch (error) {
        if (error.name === 'AbortError') {
          lastError = new TimeoutError();
        } else if (error instanceof TokenExpiredError || 
                   error instanceof SegmentNotFoundError) {
          throw error; // Don't retry these
        } else {
          lastError = error;
        }
      }
      
      if (attempt < this.maxRetries) {
        // Exponential backoff with jitter
        const delay = Math.min(
          this.baseDelay * Math.pow(2, attempt) + Math.random() * 1000,
          this.maxDelay
        );
        await new Promise(resolve => setTimeout(resolve, delay));
      }
    }
    
    throw lastError;
  }
}
```

#### Quality Downgrade Logic

```
When to downgrade quality:

1. BANDWIDTH TRIGGER:
   → Measured bandwidth < current quality bitrate × 1.2
   → Downgrade to next level that fits within measured bandwidth × 0.7

2. BUFFER TRIGGER:
   → Buffer level < 5 seconds
   → Downgrade by one level immediately
   → If buffer < 2 seconds: jump to lowest quality

3. ERROR TRIGGER:
   → Segment download failed (timeout or HTTP error)
   → After retry: downgrade by one level
   → Assumption: lower quality = smaller segments = more likely to succeed

4. UPGRADE LOGIC:
   → Buffer level > 15 seconds for 3+ consecutive segments
   → AND measured bandwidth > next quality level bitrate × 1.5
   → Upgrade by one level
   → Conservative: require sustained improvement to prevent oscillation
```

#### How Netflix/YouTube Avoid Getting Stuck Forever

```
Anti-stuck mechanisms:

1. WATCHDOG TIMER:
   → If no progress (no new frames rendered) for 45 seconds:
   → Kill current playback instance
   → Restart from current position with fresh state
   → This handles obscure browser bugs, decoder hangs, etc.

2. LEVEL CYCLING:
   → If current quality fails repeatedly:
   → Try next lower quality
   → If all qualities fail: try reloading the manifest
   → If manifest reload fails: show error screen

3. CDN FALLBACK:
   → If primary CDN is unreachable:
   → Switch to backup CDN (different domain/provider)
   → Netflix operates their own CDN (Open Connect) with
     multiple fallback tiers

4. CODEC FALLBACK:
   → If browser can't decode primary codec (e.g., AV1 on older hardware):
   → Fall back to H.264 (universally supported)
   → This is why having H.264 as a baseline is essential

5. PLAYER RELOAD:
   → Last resort: destroy the player instance entirely and recreate it
   → Loses current buffer but resolves most state corruption issues
   → Netflix does this automatically after prolonged failures

6. SESSION TIMEOUT:
   → After X minutes of continuous failure (configurable, e.g., 5 min):
   → Show "Something went wrong" screen
   → Provide "Reload" button
   → Log detailed error report to analytics for engineering investigation
```

#### Browser-Specific Error Handling

```
┌──────────────┬──────────────────────────────────────────────────────┐
│ Browser      │ Known Issues & Handling                              │
├──────────────┼──────────────────────────────────────────────────────┤
│ Chrome       │ - MSE buffer quota: ~150MB per SourceBuffer          │
│              │   → Evict old segments proactively                   │
│              │ - WebCodecs may interfere with MSE                   │
│              │ - GPU process crashes → MediaError with code 3       │
│              │   → Retry playback after 1 second                    │
│              │                                                      │
│ Firefox      │ - Stricter autoplay policies (requires interaction)  │
│              │ - SourceBuffer.remove() is slow for large ranges     │
│              │   → Remove in smaller chunks                         │
│              │                                                      │
│ Safari       │ - Native HLS takes priority over MSE                 │
│              │ - Can use <video src="x.m3u8"> directly              │
│              │ - MSE has quirks with SourceBuffer state              │
│              │ - FairPlay DRM required (not Widevine)               │
│              │ - iOS: No MSE in WKWebView (native HLS only)        │
│              │                                                      │
│ Edge         │ - Chromium-based, mostly same as Chrome               │
│              │ - PlayReady DRM available (Windows)                  │
│              │ - Some legacy Edge (EdgeHTML) issues if still around │
└──────────────┴──────────────────────────────────────────────────────┘
```
