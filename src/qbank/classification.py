from __future__ import annotations

import importlib
from typing import Protocol


class TopicProfile(Protocol):
    NAME: str
    TOPIC_ORDER: list[str]

    def topic_for(self, question: str) -> str | None: ...


def load_profile(name: str) -> TopicProfile:
    try:
        module = importlib.import_module(f"qbank.profiles.{name}")
    except ModuleNotFoundError as exc:
        raise ValueError(f"Unknown profile: {name}") from exc
    return module
