import time


class TokenBucketLimiter:
    """
    Stateful per-IP Token Bucket rate limiter.
    Allows short bursts up to `capacity`, then enforces `refill_rate` req/sec.
    """

    def __init__(self, capacity: int = 10, refill_rate: float = 2.0):
        self.capacity = float(capacity)
        self.refill_rate = refill_rate
        # client_ip -> [tokens, last_updated_monotonic]
        self.buckets: dict[str, list[float]] = {}

    def allow_request(self, client_ip: str) -> tuple[bool, float]:
        """
        Returns (allowed, retry_after_seconds).
        """
        now = time.monotonic()
        if client_ip not in self.buckets:
            self.buckets[client_ip] = [self.capacity - 1.0, now]
            return True, 0.0

        tokens, last_time = self.buckets[client_ip]
        elapsed = now - last_time
        tokens = min(self.capacity, tokens + elapsed * self.refill_rate)

        if tokens >= 1.0:
            self.buckets[client_ip] = [tokens - 1.0, now]
            return True, 0.0

        self.buckets[client_ip] = [tokens, now]
        retry_after = (1.0 - tokens) / self.refill_rate
        return False, round(retry_after, 2)


class ConnectionTracker:
    """
    Tracks active open TCP sockets per client IP to block Slowloris
    connection-pool exhaustion at Layer 4.
    """

    def __init__(self, max_per_ip: int = 10):
        self.max_per_ip = max_per_ip
        self.active_conns: dict[str, int] = {}

    def try_acquire(self, client_ip: str) -> bool:
        current = self.active_conns.get(client_ip, 0)
        if current >= self.max_per_ip:
            return False
        self.active_conns[client_ip] = current + 1
        return True

    def release(self, client_ip: str):
        current = self.active_conns.get(client_ip, 0)
        if current <= 1:
            self.active_conns.pop(client_ip, None)
        else:
            self.active_conns[client_ip] = current - 1