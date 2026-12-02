"""Kafka / Redpanda bus (confluent-kafka). Messages are JSON, keyed by aircraft ICAO address
so every position of one aircraft lands in the same partition, in order."""

from __future__ import annotations

import logging

import orjson

log = logging.getLogger(__name__)


def ensure_topics(bootstrap: str, topics: list[str], partitions: int = 3, replication: int = 1) -> None:
    from confluent_kafka.admin import AdminClient, NewTopic

    admin = AdminClient({"bootstrap.servers": bootstrap})
    existing = set(admin.list_topics(timeout=10).topics)
    new = [NewTopic(t, num_partitions=partitions, replication_factor=replication) for t in topics if t not in existing]
    if not new:
        return
    for topic, fut in admin.create_topics(new).items():
        try:
            fut.result()
            log.info("created topic %s", topic)
        except Exception as exc:  # noqa: BLE001 - already exists / race with another service
            log.info("topic %s: %s", topic, exc)


class KafkaBus:
    def __init__(self, bootstrap: str, group_id: str | None = None, topics: list[str] | None = None,
                 offset_reset: str = "latest"):
        from confluent_kafka import Consumer, Producer

        self._producer = Producer({
            "bootstrap.servers": bootstrap, "linger.ms": 50, "compression.type": "lz4",
            "client.id": "holdingpattern",
        })
        self._consumer = None
        if group_id and topics:
            self._consumer = Consumer({
                "bootstrap.servers": bootstrap, "group.id": group_id,
                "auto.offset.reset": offset_reset, "enable.auto.commit": True,
            })
            self._consumer.subscribe(topics)

    def publish(self, topic: str, key: str, value: dict) -> None:
        while True:
            try:
                self._producer.produce(topic, key=key.encode(), value=orjson.dumps(value))
                break
            except BufferError:
                self._producer.poll(0.5)  # local queue full: let it drain
        self._producer.poll(0)

    def poll_batch(self, topics: list[str] | None = None, max_messages: int = 1000, timeout: float = 1.0) -> list[dict]:
        if self._consumer is None:
            return []
        out = []
        for msg in self._consumer.consume(num_messages=max_messages, timeout=timeout):
            if msg.error():
                log.warning("kafka error: %s", msg.error())
                continue
            out.append(orjson.loads(msg.value()))
        return out

    def flush(self) -> None:
        self._producer.flush(10)

    def close(self) -> None:
        self.flush()
        if self._consumer is not None:
            self._consumer.close()
