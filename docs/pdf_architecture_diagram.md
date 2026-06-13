# Comprehensive Video Infrastructure Architecture
*Based strictly on the provided PDF: "Building a Production-Grade Video Streaming Platform"*

The diagram below maps out the complete end-to-end architecture described in the PDF, capturing the critical micro-systems that were missing from the high-level summary diagram. 

Key additions based on the PDF include:
- **Client Tier**: MSE-in-Worker (for background tab throttling), Multi-CDN fallback logic, Global State (for SPA mini-player persistence), and the Telemetry Agent.
- **Analytics Pipeline**: The `navigator.sendBeacon` flow to an in-memory queue (Redis/Kafka) and a Time-Series DB (ClickHouse).
- **Security & Delivery**: NTP Synchronization for clock drift, Edge Compute for A/B Forensic Watermarking, and CMAF Storage at the origin.

```mermaid
graph TD
    %% Styling
    classDef client fill:#eef2ff,stroke:#6366f1,stroke-width:2px,color:#000
    classDef delivery fill:#f0fdf4,stroke:#22c55e,stroke-width:2px,color:#000
    classDef backend fill:#fdf4ff,stroke:#c026d3,stroke-width:2px,color:#000
    classDef security fill:#fff7ed,stroke:#f97316,stroke-width:2px,color:#000
    classDef telemetry fill:#f8fafc,stroke:#64748b,stroke-width:2px,color:#000

    %% Client Tier
    subgraph Client [Client Tier Browser]
        UI[Web UI React/Vanilla JS]
        State[Global State Manager Redux - SPA Persistence]
        
        subgraph Player [Video Player Engine]
            Logic[Shaka/Video.js]
            MultiCDNLogic[Multi-CDN Fallback Logic]
            Worker[MSE-in-Worker Background Throttling Immunity]
            SourceBuffer[SourceBuffer hardware decode]
            CDM[Browser CDM Widevine/FairPlay/PlayReady]
            TelemetryAgent[Telemetry Agent QoE metrics]
        end
        
        UI <--> State
        State <--> Logic
        Logic --- MultiCDNLogic
        Logic --- Worker
        Worker --> SourceBuffer
        Logic --- TelemetryAgent
        SourceBuffer -.-> CDM
    end

    %% Upload Flow
    subgraph Upload [Ingestion & Processing Pipeline]
        S3Upload[S3 Ingest Storage Direct PUT via Pre-signed URL]
        Webhook[Upload Webhook]
        CeleryRedis[Message Broker Celery/Redis w/ Dead-Letter Queue]
        Transcode[FFmpeg Transcode Workers Bitrate Ladder & Keyframes]
    end

    %% Storage & Delivery
    subgraph Storage [Storage & Delivery Tier]
        Origin[Origin Storage CMAF / HLS / DASH Chunks]
        PrimaryCDN[Primary CDN CloudFront]
        SecondaryCDN[Secondary Backup CDN]
        EdgeCompute[Edge Compute A/B Forensic Watermarking Routing]
    end

    %% Backend & Security
    subgraph Backend [Backend & Security Tier]
        Django[Django Web Server Auth, API, Orchestration]
        Postgres[PostgreSQL / Redis State, Metadata, Session Binding]
        NTP[NTP Synchronization Clock Drift Prevention]
        DRMProvider[3rd Party Multi-DRM License Server]
    end

    %% Telemetry & Analytics
    subgraph Analytics [Monitoring & Analytics Architecture]
        IngestQueue[In-Memory Queue Redis/Kafka]
        TimeSeriesDB[Time-Series DB ClickHouse]
    end

    %% Connections
    UI -- "1. Request Upload URL" --> Django
    Django -- "2. Return Pre-signed URL" --> UI
    UI -- "3. Multipart Upload" --> S3Upload
    
    S3Upload -- "4. Success Webhook" --> Webhook
    Webhook --> Django
    Django --> CeleryRedis
    CeleryRedis --> Transcode
    Transcode -- "5. Store CMAF Chunks & Manifests" --> Origin

    Logic -- "6. Request Manifest/Segments via Signed Cookie" --> PrimaryCDN
    MultiCDNLogic -- "Failover on 504" --> SecondaryCDN
    PrimaryCDN <--> EdgeCompute
    SecondaryCDN <--> EdgeCompute
    EdgeCompute -- "Pull Cache Miss" --> Origin

    Logic -- "7. Fetch DRM License + JWT" --> Django
    Django -- "Validate Entitlement" --> Postgres
    Django -- "Broker Request" --> DRMProvider
    DRMProvider -- "Issue Keys" --> CDM
    Django --- NTP

    TelemetryAgent -- "8. navigator.sendBeacon JSON Payload" --> IngestQueue
    IngestQueue -- "Background Aggregation" --> TimeSeriesDB

    %% Apply Classes
    class Client,UI,State,Player,Logic,MultiCDNLogic,Worker,SourceBuffer,CDM,TelemetryAgent client
    class Storage,Origin,PrimaryCDN,SecondaryCDN,EdgeCompute delivery
    class Upload,S3Upload,Webhook,CeleryRedis,Transcode backend
    class Backend,Django,Postgres,NTP,DRMProvider security
    class Analytics,IngestQueue,TimeSeriesDB telemetry
```
