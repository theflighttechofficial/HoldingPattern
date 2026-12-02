"""In-process bus with the same publish/poll interface as the Kafka bus."""

from __future__ import annotations

from collections import defaultdict, deque


class MemoryBus:
    def __init__(self, maxlen: int = 1_000_000):
        self._topics: dict[str, deque] = defaultdict(lambda: deque(maxlen=maxlen))

    def publish(self, topic: str, key: str, value: dict) -> None:
        self._topics[topic].append(value)

    def poll_batch(self, topics: list[str] | None = None, max_messages: int = 1000, timeout: float = 0.0) -> list[dict]:
        out: list[dict] = []
        for topic in topics or list(self._topics):
            q = self._topics[topic]
            while q and len(out) < max_messages:
                out.append(q.popleft())
        return out

    def flush(self) -> None:  # interface parity
        pass

    def close(self) -> None:
        pass
