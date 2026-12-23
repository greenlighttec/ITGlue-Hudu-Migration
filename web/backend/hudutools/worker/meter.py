"""Per-thread accounting. Every pool thread owns one Meter; the HTTP clients charge the meter of the thread they run on."""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field


@dataclass
class Meter:
    name: str
    busy_seconds: float = 0.0      # working or waiting for a reply; pauses for rate limits are not counted
    cpu_seconds: float = 0.0
    itglue_calls: int = 0
    hudu_calls: int = 0
    bytes_in: int = 0
    bytes_out: int = 0
    items: int = 0
    current_task: str | None = None
    paused: float = field(default=0.0, repr=False)

    def snapshot(self) -> dict[str, object]:
        return {k: round(v, 3) if isinstance(v, float) else v for k, v in self.__dict__.items() if k != "paused"}


_local = threading.local()


def current() -> Meter:
    if not hasattr(_local, "meter"):
        _local.meter = Meter(threading.current_thread().name)
    return _local.meter


def bind(meter: Meter) -> None:
    _local.meter = meter


def pause(seconds: float) -> None:
    """Sleep that is not charged as busy time."""
    time.sleep(seconds)
    current().paused += seconds
