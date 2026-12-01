# Stateful Layer 4 & Layer 7 Reverse Proxy (`AutonLabs-Shield`)

A raw-socket, asynchronous Layer 4/7 reverse proxy built in Python (`asyncio`, `ssl`, `socket`) with zero third-party web server frameworks (no Nginx, Apache, or aiohttp). Designed to protect `api.autonlabs.co` by shielding origin Render instances behind a stateful security and load-balancing edge.

---

## Architecture Overview

```text
Client (HTTP/1.1)
       │
       ▼  [TCP :8080]
┌──────────────────────────────────────────────────────────┐
│                  AutonLabs-Shield Proxy                  │
│                                                          │
│  1. L4 Guard (security.py)   ─► Max concurrent sockets/IP│
│  2. L7 Guard (security.py)   ─► Token Bucket rate limiter│
│  3. Slowloris Watchdog       ─► 5.0s header deadline     │
│  4. HTTP Parser              ─► Rewrites Host, injects   │
│     (http_parser.py)            X-Forwarded-For/Real-IP, │
│                                 strips server headers    │
│  5. Load Balancer            ─► Round-Robin + health     │
│     (balancer.py)               cooldown across upstreams│
└──────────────────────────────────────────────────────────┘
       │
       ▼  [TLSv1.3 :443]
Render Backend Pool (api.autonlabs.co instances)