import time


class RoundRobinBalancer:
    """
    Distributes requests across Render instances using Round-Robin
    and temporarily benches failing upstreams.
    """

    def __init__(self, upstreams: list[str], cooldown_seconds: float = 10.0):
        if not upstreams:
            raise ValueError("At least one upstream host is required")
        self.upstreams = upstreams
        self.cooldown_seconds = cooldown_seconds
        self.index = 0
        self.stats = {
            host: {"requests": 0, "active": 0, "failures": 0, "down_until": 0.0}
            for host in upstreams
        }

    def next_upstream(self) -> str:
        """Picks the next healthy upstream in rotation."""
        now = time.monotonic()
        total = len(self.upstreams)

        for _ in range(total):
            candidate = self.upstreams[self.index % total]
            self.index += 1
            if now >= self.stats[candidate]["down_until"]:
                self.stats[candidate]["requests"] += 1
                self.stats[candidate]["active"] += 1
                return candidate

        # Fallback if all upstreams are temporarily in cooldown
        fallback = self.upstreams[self.index % total]
        self.index += 1
        self.stats[fallback]["requests"] += 1
        self.stats[fallback]["active"] += 1
        return fallback

    def release(self, host: str):
        if host in self.stats and self.stats[host]["active"] > 0:
            self.stats[host]["active"] -= 1

    def mark_failed(self, host: str):
        if host in self.stats:
            self.stats[host]["failures"] += 1
            self.stats[host]["down_until"] = time.monotonic() + self.cooldown_seconds