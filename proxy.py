# proxy.py
import asyncio
import ssl
from http_parser import (
    parse_http_message,
    build_upstream_request,
    sanitize_response_headers,
)
from balancer import RoundRobinBalancer
from security import TokenBucketLimiter, ConnectionTracker

LISTEN_HOST = "127.0.0.1"
LISTEN_PORT = 8080

UPSTREAM_HOSTS = [
    "api.autonlabs.co",
]
UPSTREAM_PORT = 443
USE_TLS = True

HEADER_DELIMITER = b"\r\n\r\n"
MAX_HEADER_BYTES = 16 * 1024  # 16 KB cap

# Security thresholds
HEADER_TIMEOUT = 5.0       # Slowloris watchdog: max seconds to finish sending headers
MAX_CONNS_PER_IP = 10      # Max simultaneous TCP sockets from one IP
RATE_LIMIT_CAPACITY = 10   # Burst size per IP
RATE_LIMIT_REFILL = 2.0    # Sustained requests/sec per IP

balancer = RoundRobinBalancer(UPSTREAM_HOSTS)
rate_limiter = TokenBucketLimiter(capacity=RATE_LIMIT_CAPACITY, refill_rate=RATE_LIMIT_REFILL)
conn_tracker = ConnectionTracker(max_per_ip=MAX_CONNS_PER_IP)


async def send_error(
    writer: asyncio.StreamWriter, status_line: str, body: str, extra_headers: list[str] = None
):
    payload = body.encode("latin-1")
    headers = [
        status_line,
        "Content-Type: text/plain",
        f"Content-Length: {len(payload)}",
        "X-Protected-By: AutonLabs-Shield",
        "Connection: close",
    ]
    if extra_headers:
        headers.extend(extra_headers)
    raw = ("\r\n".join(headers) + "\r\n\r\n").encode("latin-1") + payload
    writer.write(raw)
    await writer.drain()


async def read_until_headers_end(reader: asyncio.StreamReader) -> tuple[bytes, bytes]:
    buffer = bytearray()
    while HEADER_DELIMITER not in buffer:
        chunk = await reader.read(4096)
        if not chunk:
            break
        buffer.extend(chunk)
        if len(buffer) > MAX_HEADER_BYTES:
            raise ValueError("Headers exceeded maximum allowed size")

    if HEADER_DELIMITER not in buffer:
        raise ValueError("Incomplete HTTP headers received")

    head, body_start = buffer.split(HEADER_DELIMITER, 1)
    return bytes(head), bytes(body_start)


async def read_full_request_body(
    reader: asyncio.StreamReader, req_headers: list[tuple[str, str]], initial_body: bytes
) -> bytes:
    content_length = 0
    for k, v in req_headers:
        if k.lower() == "content-length":
            content_length = int(v)
            break

    body = bytearray(initial_body)
    remaining = max(0, content_length - len(body))
    while remaining > 0:
        chunk = await reader.read(min(8192, remaining))
        if not chunk:
            break
        body.extend(chunk)
        remaining -= len(chunk)
    return bytes(body)


async def pipe_stream(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, initial_data: bytes = b""
):
    try:
        if initial_data:
            writer.write(initial_data)
            await writer.drain()

        while True:
            chunk = await reader.read(8192)
            if not chunk:
                break
            writer.write(chunk)
            await writer.drain()
    except (ConnectionResetError, BrokenPipeError):
        pass


async def forward_to_upstream(
    upstream_host: str,
    start_line: str,
    req_headers: list[tuple[str, str]],
    req_body: bytes,
    client_ip: str,
    client_writer: asyncio.StreamWriter,
):
    upstream_writer = None
    try:
        forward_head = build_upstream_request(
            start_line, req_headers, upstream_host, client_ip
        )
        ssl_ctx = ssl.create_default_context() if USE_TLS else None
        upstream_reader, upstream_writer = await asyncio.wait_for(
            asyncio.open_connection(
                upstream_host,
                UPSTREAM_PORT,
                ssl=ssl_ctx,
                server_hostname=upstream_host if USE_TLS else None,
            ),
            timeout=10.0,
        )

        upstream_writer.write(forward_head)
        if req_body:
            upstream_writer.write(req_body)
        await upstream_writer.drain()

        resp_head, resp_body_start = await read_until_headers_end(upstream_reader)
        status_line, resp_headers = parse_http_message(resp_head)
        clean_resp_head = sanitize_response_headers(status_line, resp_headers)

        client_writer.write(clean_resp_head)
        await pipe_stream(upstream_reader, client_writer, resp_body_start)
    finally:
        if upstream_writer:
            upstream_writer.close()
            try:
                await upstream_writer.wait_closed()
            except Exception:
                pass


async def handle_client(
    client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter
):
    peer = client_writer.get_extra_info("peername")
    client_ip = peer[0] if peer else "unknown"

    # 1. Layer 4 Guard: Concurrent socket cap per IP
    if not conn_tracker.try_acquire(client_ip):
        print(f"[BLOCKED - CONN CAP] {client_ip} exceeded {MAX_CONNS_PER_IP} active sockets")
        try:
            await send_error(
                client_writer,
                "HTTP/1.1 429 Too Many Requests",
                "Too many concurrent connections",
            )
        except Exception:
            pass
        client_writer.close()
        return

    try:
        # 2. Layer 7 Guard: Token Bucket Rate Limiter
        allowed, retry_after = rate_limiter.allow_request(client_ip)
        if not allowed:
            print(f"[BLOCKED - RATE LIMIT] {client_ip} (retry in {retry_after}s)")
            await send_error(
                client_writer,
                "HTTP/1.1 429 Too Many Requests",
                "Rate limit exceeded",
                extra_headers=[f"Retry-After: {retry_after}"],
            )
            return

        # 3. Slowloris Watchdog: Enforce strict deadline for full HTTP headers
        try:
            raw_head, leftover_body = await asyncio.wait_for(
                read_until_headers_end(client_reader),
                timeout=HEADER_TIMEOUT,
            )
        except asyncio.TimeoutError:
            print(f"[BLOCKED - SLOWLORIS] {client_ip} timed out after {HEADER_TIMEOUT}s")
            await send_error(
                client_writer,
                "HTTP/1.1 408 Request Timeout",
                "Request header timeout",
            )
            return

        start_line, req_headers = parse_http_message(raw_head)
        req_body = await read_full_request_body(client_reader, req_headers, leftover_body)

        # 4. Load-balanced upstream forwarding with failover
        last_error = None
        for attempt in range(len(UPSTREAM_HOSTS)):
            target_host = balancer.next_upstream()
            print(f"[{client_ip}] {start_line} -> {target_host} (attempt {attempt + 1})")
            try:
                await forward_to_upstream(
                    target_host, start_line, req_headers, req_body, client_ip, client_writer
                )
                balancer.release(target_host)
                return
            except Exception as exc:
                last_error = exc
                balancer.release(target_host)
                balancer.mark_failed(target_host)
                print(f"[WARN] Upstream {target_host} failed ({exc}), failing over...")

        raise RuntimeError(f"All upstreams failed. Last error: {last_error}")

    except Exception as exc:
        print(f"[{client_ip}] Error: {exc}")
        try:
            await send_error(client_writer, "HTTP/1.1 502 Bad Gateway", "502 Bad Gateway")
        except Exception:
            pass
    finally:
        conn_tracker.release(client_ip)
        client_writer.close()
        try:
            await client_writer.wait_closed()
        except Exception:
            pass


async def main():
    server = await asyncio.start_server(handle_client, LISTEN_HOST, LISTEN_PORT)
    addrs = ", ".join(str(sock.getsockname()) for sock in server.sockets)
    print(f"Reverse proxy listening on {addrs}")
    print(f"Load balancing across: {', '.join(UPSTREAM_HOSTS)}")
    print(
        f"Security active: RateLimit={RATE_LIMIT_CAPACITY} burst / {RATE_LIMIT_REFILL} rps | "
        f"SlowlorisTimeout={HEADER_TIMEOUT}s | MaxConns/IP={MAX_CONNS_PER_IP}"
    )

    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nProxy shut down.")