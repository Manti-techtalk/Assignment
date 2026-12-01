# proxy.py
import asyncio
import ssl
from http_parser import (
    parse_http_message,
    build_upstream_request,
    sanitize_response_headers,
)

LISTEN_HOST = "127.0.0.1"
LISTEN_PORT = 8080

UPSTREAM_HOST = "api.autonlabs.co"
UPSTREAM_PORT = 443
USE_TLS = True

HEADER_DELIMITER = b"\r\n\r\n"
MAX_HEADER_BYTES = 16 * 1024  # 16 KB cap


async def read_until_headers_end(reader: asyncio.StreamReader) -> tuple[bytes, bytes]:
    """
    Reads from stream until \\r\\n\\r\\n is reached.
    Returns (raw_header_bytes, leftover_body_bytes).
    """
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


async def pipe_stream(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, initial_data: bytes = b""
):
    """Forwards leftover bytes and streams the rest of the body until EOF."""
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


async def handle_client(
    client_reader: asyncio.StreamReader, client_writer: asyncio.StreamWriter
):
    peer = client_writer.get_extra_info("peername")
    client_ip = peer[0] if peer else "unknown"
    upstream_writer = None

    try:
        # 1. Read and parse incoming HTTP request headers
        raw_head, leftover_body = await read_until_headers_end(client_reader)
        start_line, req_headers = parse_http_message(raw_head)
        print(f"[{client_ip}] {start_line}")

        # 2. Rewrite headers for Render upstream
        forward_head = build_upstream_request(
            start_line, req_headers, UPSTREAM_HOST, client_ip
        )

        # 3. Open dual-socket connection to upstream backend
        ssl_ctx = ssl.create_default_context() if USE_TLS else None
        upstream_reader, upstream_writer = await asyncio.open_connection(
            UPSTREAM_HOST,
            UPSTREAM_PORT,
            ssl=ssl_ctx,
            server_hostname=UPSTREAM_HOST if USE_TLS else None,
        )

        # 4. Send rewritten headers + any initial body bytes to upstream
        upstream_writer.write(forward_head)
        if leftover_body:
            upstream_writer.write(leftover_body)
        await upstream_writer.drain()

        # Check if request has a body (Content-Length) and forward it
        content_length = 0
        for k, v in req_headers:
            if k.lower() == "content-length":
                content_length = int(v)
                break

        remaining_req_bytes = max(0, content_length - len(leftover_body))
        while remaining_req_bytes > 0:
            chunk = await client_reader.read(min(8192, remaining_req_bytes))
            if not chunk:
                break
            upstream_writer.write(chunk)
            await upstream_writer.drain()
            remaining_req_bytes -= len(chunk)

        # 5. Read upstream response headers, sanitize them, and stream response back
        resp_head, resp_body_start = await read_until_headers_end(upstream_reader)
        status_line, resp_headers = parse_http_message(resp_head)
        clean_resp_head = sanitize_response_headers(status_line, resp_headers)

        client_writer.write(clean_resp_head)
        await pipe_stream(upstream_reader, client_writer, resp_body_start)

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
        if upstream_writer:
            upstream_writer.close()
            try:
                await upstream_writer.wait_closed()
            except Exception:
                pass
        client_writer.close()
        try:
            await client_writer.wait_closed()
        except Exception:
            pass


async def main():
    server = await asyncio.start_server(handle_client, LISTEN_HOST, LISTEN_PORT)
    addrs = ", ".join(str(sock.getsockname()) for sock in server.sockets)
    print(f"Reverse proxy listening on {addrs} -> {UPSTREAM_HOST}:{UPSTREAM_PORT}")

    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\nProxy shut down.")