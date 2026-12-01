
SENSITIVE_RESPONSE_HEADERS = {
    "server",
    "x-powered-by",
    "via",
    "x-render-origin-server",
    "x-render-routing",
    "cf-ray",
    "cf-cache-status",
}

def parse_http_message(raw_head: bytes):
    """
    Splits raw header bytes (before \\r\\n\\r\\n) into:
      - start_line: str (e.g., 'GET /api/v1/status HTTP/1.1')
      - headers: list of (key, value) tuples preserving original casing
    """
    text = raw_head.decode("latin-1")
    lines = text.split("\r\n")
    start_line = lines[0]
    headers = []

    for line in lines[1:]:
        if not line:
            continue
        if ":" in line:
            key, val = line.split(":", 1)
            headers.append((key.strip(), val.strip()))

    return start_line, headers


def build_upstream_request(
    start_line: str,
    headers: list[tuple[str, str]],
    upstream_host: str,
    client_ip: str,
) -> bytes:
    """
    Rewrites request headers for the Render backend:
      - Replaces Host with upstream_host (critical for SNI/virtual-host routing)
      - Appends client_ip to X-Forwarded-For and sets X-Real-IP
      - Forces Connection: close for clean Phase 1 socket lifecycle
    """
    cleaned_headers = []
    existing_xff = None

    for key, val in headers:
        lower = key.lower()
        if lower in ("host", "connection", "x-real-ip"):
            continue
        if lower == "x-forwarded-for":
            existing_xff = val
            continue
        cleaned_headers.append((key, val))

    xff_value = f"{existing_xff}, {client_ip}" if existing_xff else client_ip

    cleaned_headers.insert(0, ("Host", upstream_host))
    cleaned_headers.append(("X-Forwarded-For", xff_value))
    cleaned_headers.append(("X-Real-IP", client_ip))
    cleaned_headers.append(("Connection", "close"))

    header_lines = [start_line] + [f"{k}: {v}" for k, v in cleaned_headers]
    return ("\r\n".join(header_lines) + "\r\n\r\n").encode("latin-1")


def sanitize_response_headers(
    status_line: str, headers: list[tuple[str, str]]
) -> bytes:
    """
    Strips backend fingerprinting headers and adds our proxy signature.
    """
    safe_headers = []
    for key, val in headers:
        if key.lower() in SENSITIVE_RESPONSE_HEADERS:
            continue
        if key.lower() == "connection":
            continue
        safe_headers.append((key, val))

    safe_headers.append(("X-Protected-By", "AutonLabs-Shield"))
    safe_headers.append(("Connection", "close"))

    header_lines = [status_line] + [f"{k}: {v}" for k, v in safe_headers]
    return ("\r\n".join(header_lines) + "\r\n\r\n").encode("latin-1")