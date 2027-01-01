"""Bounded, explicit Posts acquisition in the shared dedicated LinkedIn profile."""

from __future__ import annotations

import random
import re
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
from pydantic import ValidationError

from .config import Preferences
from .linkedin_browser import PROFILE_DIR, _route_linkedin_resource, profile_lock
from .linkedin_policy import STOP_REASONS, classify_linkedin_page
from .linkedin_rate_limit import record_linkedin_rate_limit, stop_if_linkedin_rate_limited_locally
from .linkedin_types import LinkedInFetchError, LinkedInStopRun
from .lp_dom import DOM, MENU
from .lp_store import Hit, Observation, load_store, permalink, post_key
from .utils import utc_now


def next_query(prefs: Preferences, index: int) -> str:
    ru = index % 10 == 9
    terms = [s for s in prefs.all_queries if bool(re.search("[а-яё]", s, re.I)) == ru]
    if not terms:
        terms = ["Бизнес-аналитик" if ru else "Business Analyst"]
    phrases = ["ищем", "вакансия", "требуется"] if ru else ["hiring", "looking for", "job opening"]
    n = index // 10 if ru else index - index // 10
    return f'"{terms[n % len(terms)]}" {phrases[(n // len(terms)) % len(phrases)]}'


def window_filter(days: int):
    return "past-24h" if days == 1 else "past-week" if days <= 7 else "past-month"


def search_url(query: str, days: int, page: int):
    return "https://www.linkedin.com/search/results/content/?" + urlencode(
        dict(keywords=query, datePosted='"' + window_filter(days) + '"', origin="FACETED_SEARCH", page=page)
    )


def check_page(url, code, dom):
    reason = classify_linkedin_page(url, dom.get("shell", ""))
    if code in (429, 999):
        raise LinkedInStopRun("rate_limited", signal="http_429" if code == 429 else "page_marker")
    if reason in STOP_REASONS:
        raise LinkedInStopRun(reason)
    if (
        code in (401, 403)
        or dom.get("login")
        or re.search(
            r"verify you are human|commercial use limit|проверка безопасности|"
            r"слишком много запросов|войдите в linkedin",
            dom.get("shell", ""),
            re.I,
        )
    ):
        raise LinkedInStopRun("login_required")
    if urlsplit(url).hostname not in ("linkedin.com", "www.linkedin.com", "m.linkedin.com"):
        raise LinkedInFetchError("unexpected LinkedIn redirect")


def identity(row):
    ids = list(dict.fromkeys(k for value in row["keys"] if (k := post_key(value))))
    # Attribute and timestamp may confirm two different representations, never two of one type.
    if len({x.split(":")[2] for x in ids}) != len(ids):
        return []
    return ids


def failure(hit, reason, *, removed=False):
    return Observation(
        **hit.model_dump(),
        observed_at=utc_now(),
        completeness="missing",
        availability="unavailable" if removed else "unknown",
        reason=reason,
    )


def extract(hit: Hit, url: str, code: int, dom: dict) -> Observation:
    check_page(url, code, dom)
    if post_key(url) != hit.post_key:
        return failure(hit, "redirect_or_mismatch")
    if code in (404, 410) or (code == 200 and dom.get("unavailable") and not dom["rows"]):
        return failure(hit, "unavailable", removed=True)
    if code != 200:
        return failure(hit, "http_error")
    matches = [(row, ids) for row in dom["rows"] if hit.post_key in (ids := identity(row))]
    if len(matches) != 1:
        return failure(hit, "unconfirmed_identity")
    row, ids = matches[0]
    text = row["text"].strip()
    if not text or len(text) > 32000 or not re.search(r"[^\W\d_]", re.sub(r"https?://\S+", "", text)):
        return failure(hit, "missing_body")
    now = utc_now()
    stamp = None
    basis = "unknown"
    dates = [("dom", row.get("time"))] + [
        ("structured", value) for link, value in dom.get("structured", []) if post_key(link) in ids
    ]
    for source, value in dates:
        if not value:
            continue
        try:
            if source == "dom" and re.fullmatch(r"[0-9]{10}(?:[0-9]{3})?", value):
                # Only an explicit timestamp on the post card. Never derive it from a URN.
                date = datetime.fromtimestamp(int(value) / (1000 if len(value) == 13 else 1), UTC)
            else:
                date = datetime.fromisoformat(value)
            if date.tzinfo and date <= now:
                stamp, basis = date, source
                break
        except (ValueError, OverflowError, OSError):
            pass
    truncated = row.get("collapsed") or re.search(
        r"(?:…|\.\.\.|see more|показать ещ[ёе]|\[truncated\])\s*$", text, re.I
    )
    original = post_key(row.get("original") or "")
    return Observation(
        **hit.model_dump(),
        text=text,
        original_key=original if original not in ids else None,
        aliases=[k for k in ids if k != hit.post_key],
        published_at=stamp,
        date_source=basis,
        observed_at=now,
        completeness="truncated" if truncated else "complete",
        availability="visible",
        reason="matched_permalink_and_card",
    )


SHORT = re.compile(r"https://lnkd\.in/((?:p/)?[A-Za-z0-9_-]{4,64})/?(?:[?#][^\s]*)?")


def redirect_target(location: str) -> str | None:
    """The feed query is identity evidence for a redirect header only, never a loaded post."""
    key = post_key(location)
    if key and location.startswith("https://"):
        return key
    try:
        url = urlsplit(location)
    except ValueError:
        return None
    if (
        url.scheme == "https"
        and url.netloc in {"www.linkedin.com", "linkedin.com", "m.linkedin.com"}
        and url.path.rstrip("/") == "/feed"
    ):
        urns = parse_qs(url.query).get("updateEntityUrn", [])
        if len(urns) == 1 and urns[0].startswith("urn:li:"):
            return post_key(urns[0])
    return None


def public_redirect(url: str) -> str:
    """Resolve only a short reference emitted by the post menu. No cookies, body or redirect following."""
    match = SHORT.fullmatch(url)
    if not match:
        raise LinkedInFetchError("unexpected post link")
    try:
        with httpx.Client(timeout=10, trust_env=False, follow_redirects=False) as client:
            with client.stream("GET", "https://lnkd.in/" + match[1]) as response:
                code = response.status_code
                if code in (429, 999, 401, 403):
                    check_page(url, code, {})
                if code in (301, 302, 303, 307, 308):
                    location = response.headers.get("location", "")
                    if key := redirect_target(location):
                        return key
                    if location.startswith("https://"):
                        check_page(location, 200, {})
    except httpx.HTTPError:
        raise LinkedInFetchError("post redirect failed") from None
    raise LinkedInFetchError("unconfirmed post redirect")


class Browser:
    def __init__(self, page):
        self.page = page
        self.requests = 0
        self.stop = None
        self.redirects = {}
        page.on("response", self.inspect_response)

    def inspect_response(self, response):
        host = urlsplit(response.url).hostname or ""
        if host == "linkedin.com" or host.endswith(".linkedin.com"):
            if response.status in (429, 999) or (
                response.status in (401, 403) and response.request.is_navigation_request()
            ):
                self.stop = response.status

    def visit(self, url):
        if self.requests and not self.stop:
            self.page.wait_for_timeout(random.randint(5000, 10000))
        if self.stop:
            check_page(url, self.stop, {})
        self.requests += 1
        try:
            response = self.page.goto(url, wait_until="domcontentloaded", timeout=45000)
            code = response.status if response else 0
            for _ in range(12):
                check_page(self.page.url, self.stop or code, {})
                dom = self.page.evaluate(DOM)
                check_page(self.page.url, self.stop or code, dom)
                if (
                    code != 200
                    or dom["empty"]
                    or dom["unavailable"]
                    or any(
                        (identity(r) or r.get("menu")) and ("search/results/" in url or r["text"]) for r in dom["rows"]
                    )
                ):
                    break
                self.page.wait_for_timeout(750)
            return self.page.url, code, dom
        except LinkedInFetchError:
            raise
        except Exception:
            check_page(self.page.url, self.stop or 0, {})
            raise LinkedInFetchError("LinkedIn Posts navigation failed") from None

    def menu_key(self, url, rank):
        if self.stop:
            check_page(url, self.stop, {})
        target = self.page.evaluate(MENU, rank)
        after = self.page.evaluate(DOM)
        check_page(self.page.url, self.stop or 200, after)
        if url != self.page.url or not target:
            raise LinkedInFetchError("post menu unavailable or ambiguous, check browser focus")
        if key := redirect_target(target):
            return key
        if not SHORT.fullmatch(target):
            raise LinkedInFetchError("unconfirmed post menu link")
        if target not in self.redirects:
            self.requests += 1
            self.redirects[target] = public_redirect(target)
        return self.redirects[target]

    def search(self, query, days, page, *, limit):
        url, code, dom = self.visit(search_url(query, days, page))
        if code != 200 or urlsplit(url).path.rstrip("/") != "/search/results/content":
            raise LinkedInFetchError("unconfirmed search page")
        hits = []
        for i, row in enumerate(dom["rows"], 1):
            ids = identity(row)
            if not ids and row.get("menu") and not any(post_key(value) for value in row["keys"]):
                ids = [self.menu_key(url, i)]
            if ids:
                hits.append(Hit(post_key=ids[0], rank=i, query=query, page=page))
            if len(hits) >= limit:
                break
        if not hits and not dom["empty"]:
            raise LinkedInFetchError("no verifiable post identities")
        return hits

    def read(self, hit):
        url, code, dom = self.visit(permalink(hit.post_key))
        rows = dom["rows"]
        if (
            code == 200
            and post_key(url) == hit.post_key
            and len(rows) == 1
            and rows[0].get("menu")
            and not any(post_key(v) for v in rows[0]["keys"])
        ):
            rows[0]["keys"] = [self.menu_key(url, 1)]
        item = extract(hit, url, code, dom)
        if item.availability == "visible" and item.completeness == "truncated":
            check_page(url, self.stop or code, dom)
            # Only the site's dedicated expand button, never anchors or arbitrary post elements.
            button = self.page.locator("main button.feed-shared-inline-show-more-text__see-more-less-toggle")
            if button.count() == 1 and button.is_visible():
                button.click(timeout=3000)
                self.page.wait_for_timeout(500)
                expanded = self.page.evaluate(DOM)
                check_page(self.page.url, self.stop or code, expanded)
                if len(expanded["rows"]) == len(rows) == 1 and not identity(expanded["rows"][0]):
                    if expanded["rows"][0].get("menu") and hit.post_key == post_key(self.page.url):
                        expanded["rows"][0]["keys"] = [self.menu_key(self.page.url, 1)]
                return extract(hit, self.page.url, self.stop or code, expanded)
        return item


@contextmanager
def browser():
    from playwright.sync_api import Error, sync_playwright

    try:
        with profile_lock(), sync_playwright() as pw:
            ctx = pw.chromium.launch_persistent_context(str(PROFILE_DIR), headless=False, accept_downloads=False)
            try:
                ctx.route("**/*", _route_linkedin_resource)
                yield Browser(ctx.pages[0] if ctx.pages else ctx.new_page())
            finally:
                ctx.close()
    except Error:
        raise LinkedInFetchError("LinkedIn Posts browser unavailable") from None


def fetch_posts(prefs: Preferences, since_days: int, *, session=browser):
    """Checkpoint search and reads independently. A failed or incomplete read never deletes a body."""
    stop_if_linkedin_rate_limited_locally(prefs)
    store = load_store(prefs)
    cfg = prefs.sources.linkedin_posts
    stats = dict(
        queries=0,
        opened=0,
        complete=0,
        unknown_date=0,
        within_window=0,
        unavailable=0,
        errors=0,
        requested_days=since_days,
        search_filter=window_filter(since_days),
        coverage="bounded",
    )
    cutoff = utc_now() - timedelta(days=since_days)
    seen = {h.post_key for h in store.pending}
    # Resume interrupted discovery before submitting further searches. A pending item that
    # already failed on its last visit gets one attempt on the next run, behind new hits.
    retry_keys = {last.post_key for _, _, last in store.current() if last.availability == "unknown"}
    retries = [h for h in store.pending if h.post_key in retry_keys]
    remaining = [h for h in store.pending if h.post_key not in retry_keys]
    try:
        with session() as client:
            # Keep all pending identities durable while reserving capacity for fresh ones.
            retry_budget = min(len(retries), max(1, cfg.max_posts // 2))
            for index in range(cfg.queries_per_run):
                slots = cfg.max_posts - len(remaining) - retry_budget
                if slots <= 0:
                    break
                quota = max(1, slots // (cfg.queries_per_run - index))
                query = next_query(prefs, store.cursor)
                # A submitted query consumes its language slot even when navigation fails.
                store.cursor += 1
                store.save(prefs)
                stats["queries"] += 1
                signatures = set()
                for page in range(1, cfg.pages_per_query + 1):
                    hits = client.search(query, since_days, page, limit=quota)
                    signature = tuple(h.post_key for h in hits)
                    if not signature or signature in signatures:
                        break
                    signatures.add(signature)
                    for hit in hits:
                        if hit.post_key not in seen:
                            store.pending.append(hit)
                            remaining.append(hit)
                            seen.add(hit.post_key)
                            quota -= 1
                            if not quota:
                                break
                    store.save(prefs)
                    if not quota:
                        break
            store.pending = [*remaining, *retries]
            # Use spare capacity to verify saved publications. Older checks come first.
            for _, obs, last in sorted(store.current(), key=lambda g: g[2].observed_at):
                if len(store.pending) >= cfg.max_posts:
                    break
                if (
                    last.availability != "unavailable"
                    and obs.published_at
                    and obs.published_at >= cutoff
                    and all(obs.post_key != h.post_key for h in store.pending)
                ):
                    store.pending.append(Hit(post_key=obs.post_key, rank=obs.rank, query=obs.query))
            store.save(prefs)
            for hit in list(store.pending[: cfg.max_posts]):
                try:
                    item = client.read(hit)
                except LinkedInStopRun:
                    raise
                except LinkedInFetchError:
                    item = failure(hit, "navigation_error")
                except ValidationError:
                    # Invalid external card data is distinct from an invalid authoritative store.
                    item = failure(hit, "invalid_card")
                stats["opened"] += 1
                if item.post_key != hit.post_key:
                    item = failure(hit, "mismatch")
                if item.availability == "unavailable":
                    stats["unavailable"] += 1
                elif item.completeness != "complete" or item.availability != "visible":
                    stats["errors"] += 1
                else:
                    stats["complete"] += 1
                    if not item.published_at:
                        stats["unknown_date"] += 1
                    elif item.published_at >= cutoff:
                        stats["within_window"] += 1
                store.observe(item)
                store.pending.remove(hit)
                if item.availability == "unknown":
                    # Revisit interrupted reads on a later run, never in a retry loop.
                    store.pending.append(hit)
                store.save(prefs)
            stats["requests"] = getattr(client, "requests", stats["queries"] + stats["opened"])
            stats["pending"] = len(store.pending)
            stats["redirects"] = len(getattr(client, "redirects", {}))
    except LinkedInStopRun as exc:
        if exc.reason == "rate_limited":
            record_linkedin_rate_limit(prefs, signal=exc.signal)
        raise
    return stats
