# proxy.py
import asyncio
import ssl
from http_parser import (
    parse_http_message,
    build_upstream_request,
    sanitize_response_headers,
)
from balancer import RoundRobinBalancer

LISTEN_HOST = "127.0.0.1"
LISTEN_PORT = 8080

UPSTREAM_HOSTS = [
    "api.autonlabs.co",
]
UPSTREAM_PORT = 443
USE_TLS = True

HEADER_DELIMITER = b"\r\n\r\n"
MAX_HEADER_BYTES = 16 * 1024  # 16 KB cap

balancer = RoundRobinBalancer(UPSTREAM_HOSTS)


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
    """Buffers the request body so retries can cleanly replay it on failover."""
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

    try:
        raw_head, leftover_body = await read_until_headers_end(client_reader)
        start_line, req_headers = parse_http_message(raw_head)
        req_body = await read_full_request_body(client_reader, req_headers, leftover_body)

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
            error_resp = (
                b"HTTP/1.1 502 Bad Gateway\r\n"
                b"Content-Type: text/plain\r\n"
                b"Content-Length: 15\r\n"
                b"Connection: close\r\n\r\n"
                b"502 Bad Gateway"
            )
            client_writer.write(error_resp)
            await client_writer.drain()
        except Exception:
            pass
    finally:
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

    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nProxy shut down.")