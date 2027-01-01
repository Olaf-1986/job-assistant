"""Versioned observations, typed identities and checkpoints. No derived vacancies here."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Annotated, Literal
from urllib.parse import unquote, urlsplit

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    ValidationError,
    ValidationInfo,
    model_validator,
)

from .config import Preferences
from .paths import output_paths
from .publication import json_bytes, publish_files, recover_publication
from .raw_store import StoreError

LP = "linkedin_posts"
URN = r"^urn:li:(?:(?:activity|share|ugcPost):[0-9]{1,22}|groupPost:[0-9]+-[0-9]{1,22})$"
PostKey = Annotated[str, Field(pattern=URN)]
Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


def fingerprint(*values) -> str:
    return hashlib.sha256(json.dumps(values, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def permalink(key: str) -> str:
    if not re.fullmatch(URN, key):
        raise ValueError("Missing typed post identity")
    return "https://www.linkedin.com/feed/update/" + key + "/"


def post_key(value: str) -> str | None:
    if re.fullmatch(URN, value):
        return value
    try:
        url = urlsplit(value)
        if url.scheme != "https" or url.netloc.lower() not in ("www.linkedin.com", "linkedin.com", "m.linkedin.com"):
            return None
    except ValueError:
        return None
    path = unquote(url.path).rstrip("/")
    if path.startswith(("/feed/update/", "/posts/")):
        key = path.split("/")[-1]
        if re.fullmatch(URN, key):
            return key
        if path.startswith("/posts/") and (
            m := re.search(r"(?:^|[_-])(activity|share|ugcPost|groupPost)-(\d+(?:-\d+)?)(?:-[\w-]+)?$", key)
        ):
            value = f"urn:li:{m[1]}:{m[2]}"
            if re.fullmatch(URN, value):
                return value
    return None


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Hit(Strict):
    post_key: PostKey
    rank: int = Field(ge=1)
    query: str = ""
    page: int = Field(default=1, ge=1)


class Observation(Hit):
    source: Literal["linkedin_posts"] = LP
    canonical_url: str = ""
    aliases: list[PostKey] = Field(default_factory=list)
    original_key: PostKey | None = None
    text: str = Field(default="", max_length=32000)
    text_version: str = ""
    observed_at: AwareDatetime
    published_at: AwareDatetime | None = None
    date_source: Literal["dom", "structured", "manual", "unknown"] = "unknown"
    completeness: Literal["complete", "truncated", "missing"]
    availability: Literal["visible", "unavailable", "unknown"] = "unknown"
    reason: str = Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9 _-]+$")

    @model_validator(mode="after")
    def validate_observation(self, info: ValidationInfo):
        if info.context == "persisted" and (
            not self.text_version or not self.canonical_url or "source" not in self.model_fields_set
        ):
            raise ValueError("Incomplete stored post identity")
        if re.fullmatch(r"(?:urn:li:)?(?:activity|groupPost|ugcPost|share):[0-9-]+", self.text.strip()):
            raise ValueError("A typed identifier is not a publication")
        if (self.published_at is None) != (self.date_source == "unknown") or (
            self.published_at and self.published_at > self.observed_at
        ):
            raise ValueError("Invalid publication date evidence")
        if (not self.text.strip()) != (self.completeness == "missing"):
            raise ValueError("Completeness and text disagree")
        if self.completeness == "complete" and (
            not re.search(r"[^\W\d_]", re.sub(r"https?://\S+", "", self.text))
            or re.search(r"(?:…|\.\.\.|see more|показать ещ[ёе]|\[truncated\])\s*$", self.text, re.I)
        ):
            raise ValueError("Missing or incomplete post body")
        if self.availability == "visible" and self.completeness == "missing":
            raise ValueError("Cannot confirm an empty post")
        version = hashlib.sha256(self.text.encode()).hexdigest()
        if self.text_version and self.text_version != version:
            raise ValueError("Text version mismatch")
        self.text_version = version
        expected = permalink(self.post_key)
        if self.canonical_url and self.canonical_url != expected:
            raise ValueError("Wrong link")
        self.canonical_url = expected
        variants = [self.post_key, *self.aliases]
        if len({k.split(":")[2] for k in variants}) != len(variants):
            raise ValueError("Conflicting post identities")
        if self.original_key and self.original_key in variants:
            raise ValueError("Repost cannot alias its original")
        return self


class Answer(Strict):
    id: Digest
    version: Digest
    decision: Literal["eligible", "rejected", "expired", "requires_review"]
    reason: Literal["confirmed", "not_hiring", "not_target", "incompatible", "closed", "unclear"]
    geo: Literal["worldwide", "georgia", "tbilisi", "unknown"] = "unknown"
    evidence: list[int] = Field(min_length=1, max_length=16)

    @model_validator(mode="after")
    def compatible(self):
        expected = {"confirmed": "eligible", "closed": "expired", "unclear": "requires_review"}
        if self.decision != expected.get(self.reason, "rejected"):
            raise ValueError("Incompatible assessment")
        return self


class Assessment(Strict):
    answer: Answer
    origin: Literal["manual", "codex"]
    checked_at: AwareDatetime


class Store(Strict):
    schema_version: Literal[1]
    cursor: int = Field(ge=0)
    pending: list[Hit]
    observations: list[Observation]
    assessments: list[Assessment]
    _digest: str | None = PrivateAttr(default=None)

    def observe(self, item: Observation):
        if item not in self.observations:
            self.observations.append(item)

    def current(self):
        # Only explicit alias evidence unifies types. Reposts stay separate publications.
        parent = {}

        def root(k):
            while k in parent:
                k = parent[k]
            return k

        for item in self.observations:
            for other in item.aliases:
                a, b = root(item.post_key), root(other)
                if a != b:
                    parent[b] = a
        groups = {}
        for item in self.observations:
            groups.setdefault(root(item.post_key), []).append(item)
        for group in groups.values():
            ordered = sorted(group, key=lambda o: o.observed_at)
            latest = ordered[-1]
            keys = list(dict.fromkeys(k for row in ordered for k in [row.post_key, *row.aliases]))
            # A failed visit cannot replace a text, prove removal, or revive a removed channel.
            body = next((o for o in reversed(ordered) if o.text), latest)
            known = next((o for o in reversed(ordered) if o.availability != "unknown"), latest)
            if known.availability == "unavailable":
                latest = known
            yield keys, body, latest

    def save(self, prefs: Preferences):
        paths = output_paths(prefs)
        path = paths["lp_store"]
        data = json_bytes(self.model_dump(mode="json"))
        digest = hashlib.sha256(data).hexdigest()
        if self._digest != digest:
            publish_files(paths["dir"], {path: data}, expected_digests={path: self._digest})
            self._digest = digest


def load_store(prefs: Preferences) -> Store:
    paths = output_paths(prefs)
    recover_publication(paths["dir"], preserve_delivery=paths["shortlist_history"])
    path = paths["lp_store"]
    if path.is_symlink():
        raise StoreError("LinkedIn Posts store cannot be a symlink.")
    try:
        raw = path.read_bytes()
        store = Store.model_validate_json(raw, context="persisted")
        store._digest = hashlib.sha256(raw).hexdigest()
        return store
    except FileNotFoundError:
        return Store(schema_version=1, cursor=0, pending=[], observations=[], assessments=[])
    except (OSError, ValidationError):
        raise StoreError("Invalid LinkedIn Posts store. Restore it before continuing.") from None
