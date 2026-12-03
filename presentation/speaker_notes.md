
## Slide 1: Title (0:00 – 0:20)
- Introduce the project: a stateful Layer 4 and Layer 7 reverse proxy built from scratch in Python using raw `asyncio` and `ssl` sockets—zero Nginx, Apache, or web frameworks—to protect `api.autonlabs.co`.

## Slide 2: Introduction & Threat Model (0:20 – 1:45)
- **Hook:** When deploying fast on cloud PaaS platforms like Render, exposing origin backend routes directly to the internet leaves services vulnerable to DDoS, Slowloris socket exhaustion, and stack fingerprinting.
- For my production app `flow.autonlabs.co`, which runs across 3 Render backend instances, `AutonLabs-Shield` sits at the edge, terminates incoming HTTP/1.1 connections, enforces stateful L4/L7 security checks, and proxies clean requests over TLSv1.3 to the origin pool.

## Slide 3: System Architecture (1:45 – 3:15)
- Walk left-to-right across the 5 pipeline stages (`proxy.py` -> L4 `ConnectionTracker` -> L7 `TokenBucketLimiter` & Slowloris watchdog -> `http_parser.py` -> `balancer.py`).
- Key architectural win: security gates run **before** opening any upstream TLS connection, so blocked attacks cost zero Render compute or TLS handshake latency.

## Slide 4: Dual-Socket State Machine (3:15 – 5:15)
- Explain the 5 states (`TCP_ACCEPTED` -> `ADMISSION_CHECK` -> `READING_HEADERS` -> `DUAL_SOCKET_RELAY` -> `FIN_TEARDOWN`).
- Highlight how each request coordinates two independent stream pairs (`client_reader/writer` and SSL-wrapped `upstream_reader/writer`) and uses `try...finally` teardown so half-open sockets never leak file descriptors.

## Slide 5: HTTP/1.1 Framing & Origin Shielding (5:15 – 6:45)
- Explain buffering raw bytes up to `\r\n\r\n` with a 16 KB cap.
- Inbound: rewrites `Host` for Render virtual-host/SNI routing and injects `X-Forwarded-For` / `X-Real-IP`.
- Outbound: strips `Server`, `cf-ray`, `x-render-routing`, and `rndr-id`, injecting `X-Protected-By: AutonLabs-Shield`.

## Slide 6: Load Balancer & Failover (6:45 – 8:00)
- Explain Round-Robin rotation across the 3 Render instances and per-node telemetry (`requests`, `active`, `failures`, `down_until`).
- Because request bodies are buffered, if an instance fails or times out, it enters a 10-second cooldown and the proxy transparently replays the request onto the next healthy instance.

## Slide 7: Stateful Security Algorithms (8:00 – 10:00)
- **Slowloris:** Two-tier defense—L4 caps active sockets at 10 per IP (`429`), while L7 enforces a 5.0-second deadline to finish sending `\r\n\r\n` (`408 Request Timeout`).
- **Token Bucket:** Allows bursts up to 10 requests, refilling at 2.0 tokens/sec in $O(1)$ time, shedding excess flood traffic with `429` + `Retry-After`.

## Slide 8: Live Demo (10:00 – 11:30)
- Run `curl -i http://127.0.0.1:8080/`, `python3 attacks/slowloris.py`, and `python3 attacks/http_flood.py` side-by-side with `proxy.py` logs.

## Slide 9: Wireshark Evidence & Benchmarks (11:30 – 12:45)
- Summarize what the three `lo0` `.pcapng` traces verify: clean header sanitization, exact 5.0s `408` + `FIN` termination under Slowloris, and `< 1 ms` edge `429` shedding under HTTP flood.

## Slide 10: Conclusion & Future Work (12:45 – 13:45)
- Recap key results and outline the 1-month roadmap: client-side TLS termination on `:443`, `Transfer-Encoding: chunked` request streaming, and Redis-backed distributed rate-limit state.