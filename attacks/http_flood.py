import socket

TARGET_HOST = "127.0.0.1"
TARGET_PORT = 8080
TOTAL_REQUESTS = 25


def run_http_flood():
    print(f"Launching HTTP flood ({TOTAL_REQUESTS} rapid requests)...")
    results = {}

    for i in range(1, TOTAL_REQUESTS + 1):
        try:
            with socket.create_connection((TARGET_HOST, TARGET_PORT), timeout=5) as s:
                req = (
                    b"GET / HTTP/1.1\r\n"
                    b"Host: api.autonlabs.co\r\n"
                    b"User-Agent: FloodBot/1.0\r\n"
                    b"Connection: close\r\n\r\n"
                )
                s.sendall(req)
                resp = s.recv(1024)
                status_line = resp.split(b"\r\n", 1)[0].decode("latin-1", errors="ignore")
                results[status_line] = results.get(status_line, 0) + 1
                print(f"Req #{i:02d}: {status_line}")
        except Exception as e:
            print(f"Req #{i:02d}: Connection error ({e})")

    print("\n--- Flood Summary ---")
    for status, count in results.items():
        print(f"  {status}: {count} responses")


if __name__ == "__main__":
    run_http_flood()