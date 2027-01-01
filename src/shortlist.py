"""Eligibility, source attribution and ranking for shortlist candidates."""

from __future__ import annotations

from datetime import datetime
from urllib.parse import urlsplit

from .filters import manual_location_blocks_shortlist
from .models import NormalizedVacancy
from .utils import as_utc


def is_shortlist_eligible(vacancy: NormalizedVacancy, *, include_seen: bool = False) -> bool:
    return (
        not vacancy.blocker
        and (include_seen or not vacancy.previously_exported)
        and not manual_location_blocks_shortlist(vacancy)
        and not vacancy.geography_conflict_versions
        and not vacancy.requires_manual_role_review
    )


def sorted_shortlist(
    vacancies: list[NormalizedVacancy], size: int, *, include_seen: bool = False
) -> list[NormalizedVacancy]:
    eligible = [vacancy for vacancy in vacancies if is_shortlist_eligible(vacancy, include_seen=include_seen)]
    return sorted(
        eligible,
        key=lambda item: (item.score, as_utc(item.publication_date).timestamp() if item.publication_date else 0.0),
        reverse=True,
    )[:size]


def source_shortlist_candidates(
    vacancies: list[NormalizedVacancy],
    source: str,
    *,
    published_since: datetime | None = None,
    linkedin_email_since: datetime | None = None,
) -> list[NormalizedVacancy]:
    attributed = [vacancy for vacancy in vacancies if source == vacancy.source or source in vacancy.sources]
    if source == "linkedin_posts":
        return [view for v in attributed if (view := post_view(v, published_since))]
    if source == "linkedin":
        projected = []
        for vacancy in attributed:
            urls = [vacancy.source_url, *vacancy.source_urls, vacancy.apply_url, vacancy.application_url]
            linkedin_url = next(
                (
                    url
                    for url in urls
                    if url
                    and (urlsplit(url).hostname or "").lower() in {"linkedin.com", "www.linkedin.com"}
                    and "/jobs/view/" in urlsplit(url).path
                ),
                None,
            )
            projected.append(
                vacancy.model_copy(
                    update={
                        "apply_url": linkedin_url,
                        "source_url": linkedin_url,
                        "application_url": linkedin_url,
                        "source_urls": list(dict.fromkeys(url for url in urls if url)),
                    }
                )
                if linkedin_url
                else vacancy
            )
        attributed = projected
    if published_since is not None:
        attributed = [
            vacancy for vacancy in attributed if _published_on_or_after(vacancy.publication_date, published_since)
        ]
    if source == "linkedin" and linkedin_email_since is not None:
        attributed = [vacancy for vacancy in attributed if _linkedin_email_on_or_after(vacancy, linkedin_email_since)]
    return attributed


def _linkedin_email_on_or_after(vacancy: NormalizedVacancy, cutoff: datetime) -> bool:
    metadata = vacancy.source_metadata if isinstance(vacancy.source_metadata, dict) else {}
    dates = metadata.get("email_received_at")
    if not isinstance(dates, list):
        dates = [metadata.get("received_at")]
    for value in dates:
        if not isinstance(value, str) or not value.strip():
            continue
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except (TypeError, ValueError, OverflowError):
            continue
        if as_utc(parsed) >= as_utc(cutoff):
            return True
    return False


def _published_on_or_after(publication_date: datetime | None, cutoff: datetime) -> bool:
    if publication_date is None:
        return True
    return as_utc(publication_date) >= as_utc(cutoff)


def post_view(v: NormalizedVacancy, since: datetime | None) -> NormalizedVacancy | None:
    channels = [
        c
        for c in v.source_metadata.get("lp_channels", [])
        if since is None or as_utc(datetime.fromisoformat(c["date"])) >= as_utc(since)
    ]
    if not channels:
        return None
    c = max(channels, key=lambda x: datetime.fromisoformat(x["date"]))
    return v.model_copy(
        update=dict(
            source="linkedin_posts",
            source_id=v.source_ids["linkedin_posts"][0],
            source_url=c["url"],
            apply_url=c["url"],
            application_url=c["url"],
            title=c["title"],
            company=c["company"] or v.company,
            work_mode=c["mode"],
            location_restrictions=c["locations"],
            detected_language=c["language"],
            publication_date=datetime.fromisoformat(c["date"]),
            source_metadata={**v.source_metadata, "lp_channels": channels},
        )
    )


def combined_candidates(vacancies, published_since, linkedin_email_since):
    for v in vacancies:
        if not v.source_metadata.get("lp_channels"):
            if (
                linkedin_email_since is None
                or v.source != "linkedin"
                or _linkedin_email_on_or_after(v, linkedin_email_since)
            ):
                yield v
            continue
        post = post_view(v, published_since)
        if v.source == "linkedin_posts" or (
            v.source == "linkedin" and linkedin_email_since and not _linkedin_email_on_or_after(v, linkedin_email_since)
        ):
            if post:
                yield post
        else:
            # Preserve the other sources' rules even if their LP copy is out of window.
            channels = post.source_metadata["lp_channels"] if post else []
            yield v.model_copy(update={"source_metadata": {**v.source_metadata, "lp_channels": channels}})
