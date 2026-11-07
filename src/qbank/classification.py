from __future__ import annotations

import importlib
import logging
import os
import pkgutil
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import yaml

from .cleaning import quality_ok

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ProfileInfo:
    name: str
    label: str
    description: str
    topics: tuple[str, ...]
    include_unmatched: bool
    source: str


@dataclass(frozen=True, slots=True)
class TopicRule:
    name: str
    pattern: re.Pattern[str]
    exclude: re.Pattern[str] | None = None
    requires_digit: bool = False


class TopicProfile(Protocol):
    NAME: str
    LABEL: str
    DESCRIPTION: str
    TOPIC_ORDER: list[str]
    INCLUDE_UNMATCHED: bool
    FALLBACK_TOPIC: str
    QUESTION_START_PATTERN: str | None

    def topic_for(self, question: str) -> str | None: ...


class YamlProfile:
    """A subject profile defined entirely by configuration."""

    def __init__(self, data: dict[str, Any], source: str) -> None:
        self.SOURCE = source
        self.NAME = str(data.get("name") or Path(source).stem)
        self.LABEL = str(data.get("label") or self.NAME.replace("_", " ").title())
        self.DESCRIPTION = str(data.get("description") or "")
        self.INCLUDE_UNMATCHED = bool(data.get("include_unmatched", False))
        self.FALLBACK_TOPIC = str(data.get("fallback_topic") or "Unclassified")
        self.REQUIRES_DIGIT = bool(data.get("requires_digit", False))
        self.MIN_LENGTH = int(data.get("min_question_length", 12))
        self.MAX_LENGTH = int(data.get("max_question_length", 700))
        self.MAX_PIPES = int(data.get("max_pipes", 1))
        self.BLACKLIST = tuple(str(item) for item in data.get("blacklist", []))
        self.VERY_SPECIFIC = {str(item) for item in data.get("very_specific", [])}
        self.QUESTION_START_PATTERN = data.get("question_start_pattern")
        if self.QUESTION_START_PATTERN:
            re.compile(self.QUESTION_START_PATTERN)

        rules: list[TopicRule] = []
        for item in data.get("topics", []):
            if isinstance(item, str):
                rules.append(TopicRule(name=item, pattern=re.compile(re.escape(item), re.I)))
                continue
            if not isinstance(item, dict) or not item.get("name") or not item.get("pattern"):
                raise ValueError(f"Invalid topic rule in {source}: {item!r}")
            exclude = item.get("exclude")
            rules.append(
                TopicRule(
                    name=str(item["name"]),
                    pattern=re.compile(str(item["pattern"]), re.I),
                    exclude=re.compile(str(exclude), re.I) if exclude else None,
                    requires_digit=bool(item.get("requires_digit", False)),
                )
            )
        self.TOPICS = tuple(rules)
        self.TOPIC_ORDER = [rule.name for rule in rules]

    def _fallback(self) -> str | None:
        return self.FALLBACK_TOPIC if self.INCLUDE_UNMATCHED else None

    def topic_for(self, question: str) -> str | None:
        if not quality_ok(
            question,
            min_length=self.MIN_LENGTH,
            max_length=self.MAX_LENGTH,
            max_pipes=self.MAX_PIPES,
        ):
            return None
        if self.REQUIRES_DIGIT and not re.search(r"\d", question):
            return None

        lower = question.lower()
        for rule in self.TOPICS:
            if not rule.pattern.search(question):
                continue
            if rule.exclude and rule.exclude.search(question):
                continue
            if rule.requires_digit and not re.search(r"\d", question):
                continue
            if any(token.lower() in lower for token in self.BLACKLIST) and rule.name not in self.VERY_SPECIFIC:
                continue
            return rule.name
        return self._fallback()

    def to_info(self) -> ProfileInfo:
        topics = list(self.TOPIC_ORDER)
        if self.INCLUDE_UNMATCHED and self.FALLBACK_TOPIC not in topics:
            topics.append(self.FALLBACK_TOPIC)
        return ProfileInfo(
            name=self.NAME,
            label=self.LABEL,
            description=self.DESCRIPTION,
            topics=tuple(topics),
            include_unmatched=self.INCLUDE_UNMATCHED,
            source=self.SOURCE,
        )


def _package_profile_dir() -> Path:
    return Path(__file__).parent / "profiles" / "data"


def user_profile_dir() -> Path:
    if os.name == "nt":
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / "qbank" / "profiles"
    else:
        xdg_config = os.environ.get("XDG_CONFIG_HOME")
        if xdg_config:
            return Path(xdg_config) / "qbank" / "profiles"
    return Path.home() / ".config" / "qbank" / "profiles"


def _profile_dirs() -> list[Path]:
    dirs: list[Path] = []
    env_dirs = os.environ.get("QBANK_PROFILE_DIR", "")
    for item in env_dirs.split(os.pathsep):
        if item.strip():
            dirs.append(Path(item).expanduser())
    dirs.extend(
        [
            Path.cwd() / "configs" / "profiles",
            Path.cwd() / "profiles",
            user_profile_dir(),
        ]
    )
    return [directory for directory in dirs if directory.exists()]


def _find_yaml_profile(name: str) -> Path | None:
    for directory in _profile_dirs():
        for suffix in (".yaml", ".yml"):
            candidate = directory / f"{name}{suffix}"
            if candidate.exists():
                return candidate
    for suffix in (".yaml", ".yml"):
        candidate = _package_profile_dir() / f"{name}{suffix}"
        if candidate.exists():
            return candidate
    return None


def _load_yaml_file(path: Path) -> YamlProfile:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"Profile must be a YAML mapping: {path}")
    return YamlProfile(data, str(path))


def _module_info(module: Any) -> ProfileInfo:
    name = str(module.NAME)
    topics = [str(item) for item in getattr(module, "TOPIC_ORDER", [])]
    include_unmatched = bool(getattr(module, "INCLUDE_UNMATCHED", False))
    fallback_topic = str(getattr(module, "FALLBACK_TOPIC", "Unclassified"))
    if include_unmatched and fallback_topic not in topics:
        topics.append(fallback_topic)
    return ProfileInfo(
        name=name,
        label=str(getattr(module, "LABEL", name)),
        description=str(getattr(module, "DESCRIPTION", "")),
        topics=tuple(topics),
        include_unmatched=include_unmatched,
        source="built-in",
    )


def load_profile(name: str) -> TopicProfile:
    path = Path(name).expanduser()
    if path.exists():
        return _load_yaml_file(path)
    if path.suffix.lower() in {".yaml", ".yml"}:
        raise ValueError(f"Profile file not found: {path}")

    yaml_path = _find_yaml_profile(name)
    if yaml_path:
        return _load_yaml_file(yaml_path)

    try:
        module = importlib.import_module(f"qbank.profiles.{name}")
    except ModuleNotFoundError as exc:
        available = ", ".join(info.name for info in discover_profiles())
        raise ValueError(f"Unknown profile: {name}. Available: {available}") from exc
    if not hasattr(module, "topic_for"):
        raise ValueError(f"Profile module has no topic_for(): {name}")
    return module


def discover_profiles() -> list[ProfileInfo]:
    profiles: dict[str, ProfileInfo] = {}

    import qbank.profiles as profiles_package

    for module_info in pkgutil.iter_modules(profiles_package.__path__):
        if module_info.name.startswith("_") or module_info.name == "data":
            continue
        try:
            module = importlib.import_module(f"qbank.profiles.{module_info.name}")
        except Exception as exc:
            logger.warning("Could not load profile module %s: %s", module_info.name, exc)
            continue
        if hasattr(module, "NAME") and hasattr(module, "TOPIC_ORDER"):
            info = _module_info(module)
            profiles[info.name] = info

    package_dir = _package_profile_dir()
    if package_dir.exists():
        for path in sorted(list(package_dir.glob("*.yaml")) + list(package_dir.glob("*.yml"))):
            try:
                info = _load_yaml_file(path).to_info()
            except Exception as exc:
                logger.warning("Could not load profile %s: %s", path, exc)
                continue
            profiles[info.name] = info

    for directory in reversed(_profile_dirs()):
        for path in sorted(list(directory.glob("*.yaml")) + list(directory.glob("*.yml"))):
            try:
                info = _load_yaml_file(path).to_info()
            except Exception as exc:
                logger.warning("Could not load profile %s: %s", path, exc)
                continue
            profiles[info.name] = info

    return sorted(profiles.values(), key=lambda info: (info.name != "general", info.label.lower()))
