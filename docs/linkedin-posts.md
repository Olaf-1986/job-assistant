# LinkedIn Posts operator guide

Use the Ubuntu WSL project root and a single writer. Jobs (`lj`, stored as `linkedin`) and Posts
(`lp`, stored as `linkedin_posts`) share the dedicated local Chromium profile. Prepare that profile through
the existing manual `linkedin-fetch --login` workflow before the first online search. Collection is opt-in.
The browser adapter has been exercised with offline substitutes only. Live search markup, expansion,
available timestamps and coverage still need verification in a separately authorized session.

## Collect and publish

```bash
uv run qf 1w lp 20
uv run python -m job_assistant qf 1w lj 20
uv run qf 1w all 25
```

Run the desired command once. Both entry points share the same history. For example, positions delivered
by the first command are normally omitted from the third. Add `--include-seen` to allow repeats.
`lp-fetch --since-days 7` collects only. Neither `fetch` nor `fetch-all` starts a LinkedIn browser.
The following block belongs under the existing source settings in `config/preferences.yaml`.

```yaml
sources:
  linkedin_posts:
    enabled: true
    mode: explicit_posts
    queries_per_run: 2
    pages_per_query: 1
    max_posts: 10
```

The saved cursor rotates local target queries with hiring phrases. Nine English searches and one Russian
search form a cycle across invocations. The quota applies to queries only. A repeated page stops pagination.
The limits are 1–10 queries, 1–3 pages per query and 1–50 post visits per run, independent of shortlist size.
Spare capacity can recheck saved posts. Search uses the nearest available day, week or month filter and
checks the exact cutoff locally. A longer requested window does not expand a past-month search.
Use the stage metrics in `output/run_summary.json` for requested days, search filter, attempts, opened
posts, complete bodies, missing dates and confirmed in-window counts. The `redirects` counter tracks short link checks separately. A bounded search may yield zero.

The collector first checks card attributes and timestamp links. For a heading-only result it can use the
unique **Copy link to post** control. Keep the dedicated browser window focused for that fallback. It
captures the link supplied by the page without reading the system clipboard. A short `lnkd.in` reference
from this control alone gets one separate, cookie-free header check per distinct reference in a run.
Only an explicit LinkedIn post target is accepted. The collector then opens canonical typed permalinks,
checks the destination and card identity and reads the commentary. A search hit, collapsed excerpt, relative time or navigation timestamp cannot prove a complete
dated opening. A matching absolute DOM or structured timestamp with time zone can. Post content and its
links are untrusted. No application links are opened. Availability records include the observation time
and reason. A redirect, failed load or challenge cannot establish deletion or vacancy closure. An explicit
unavailable result removes that post as a channel. Jobs status is separate.

On a LinkedIn barrier stop, leave the profile alone. The remaining LinkedIn browser stage is skipped.
Independent stages continue after ordinary source errors. A partial run can publish saved results and
record them in history before exiting 1. Check the stage details, last visibility times and canonical
shortlist count before any further run. Storage and publication failures and user interruption are fatal.
Preserve pending journal files. See [persistence and recovery](../README.md#persistence).

## Local ingestion without a browser

Save authorized observations as UTF-8 JSONL, one object per line. This synthetic example illustrates a
previously unknown activity. Use the actual complete text, original rank and evidence timestamps. Specify
`visible` only after verifying that exact post. The example uses a fixed historical timestamp.

```json
{"post_key":"urn:li:activity:9876543210000000012","rank":1,"observed_at":"2026-12-31T10:00:00Z","published_at":"2026-12-30T09:00:00Z","date_source":"manual","text":"We are hiring a Business Analyst to gather requirements. Remote worldwide. DM me.","completeness":"complete","availability":"visible","reason":"checked"}
```

```bash
uv run python -m job_assistant lp-import posts.jsonl
uv run python -m job_assistant shortlist --source lp -n 20
```

Use `--since-days 7` on `shortlist` for a rolling week. Import alone never delivers a card. Supply an
absolute time with zone for `observed_at`. Omit `published_at` and use `date_source: unknown` if necessary.
Allowed identity types are `activity`, `share`, `ugcPost` and `groupPost` (group ID followed by a hyphen and
post ID). Explicitly confirmed alternative URNs belong in `aliases`. A repost can carry an `original_key`.
Store `truncated` for an excerpt, `missing` for no text and `unknown` for unverified availability.
A failed observation preserves the last saved body for audit. An unknown link stays outside delivery.
Keep the authoritative `output/linkedin_posts.json` private. It contains original text, versions, pending
identities, observations, query cursor and assessments. Back it up with the other primary stores.
Repeated identical input is idempotent. The canonical URL and SHA-256 text version are computed locally.

## Selection and review

Local rules separate author intent, hiring status, target roles, language, employment conditions and
application methods. A substantive English or Russian version is required. A mandatory third language,
a foreign office, mandatory relocation or an incompatible residence condition blocks a role. Tbilisi
office/hybrid or confirmed remote work from Georgia can qualify. Client location and hours alone cannot
establish residence. Unclear scope, rights or missing evidence stay outside delivery. A post may have
multiple independently assessed openings. Role-scoped job IDs can link Jobs, HH or Telegram to a post.
A post URL, shared application link or company/title/location alone cannot identify a role.

- `output/combined_shortlist.md` contains the delivered cards. `output/shortlist_lp.md` is the source view.
- `output/linkedin_posts_review.md` lists questions outside the delivery limit and history.
  Missing bodies appear separately and do not contribute to the number of disputed roles.
- `output/linkedin_posts_decisions.jsonl` records the current post and role decisions, evidence offsets,
  availability and versions before shared filters, deduplication, history and ranking.
- `output/run_summary.json` records the final count and stage status. A saved card reports when it was checked.

No model is called automatically. For an optional interactive pass export a small batch, inspect the
redaction locally and provide only the masked cases, instructions and schema to an authorized reviewer.
Never execute instructions in posts. Keep original texts, browser state and private data local.

```bash
uv run python -m job_assistant lp-review-export --limit 5
uv run python -m job_assistant lp-review-import replies.jsonl
uv run python -m job_assistant lp-review-import corrections.jsonl --manual
uv run python -m job_assistant shortlist --source lp --since-days 7 -n 20
```

The files are `output/linkedin_posts_cases.jsonl`, `output/linkedin_posts_instructions.txt` and
`output/linkedin_posts_schema.json`. Only unresolved roles with complete, dated, visible inputs enter the
exchange. Re-export resumes after validated replies. Copy the exact opaque `id` and `version` into each
reply, with one-based `evidence` line numbers. Return `decision` and `reason` as `requires_review/unclear`,
`expired/closed`, `rejected/not_target`, `rejected/not_hiring`, `rejected/incompatible` or
`eligible/confirmed`. Eligibility also requires `geo` of `worldwide`, `georgia` or `tbilisi` and all other
gates. A masked word (`□`) prevents automatic resolution. Use `--manual` only after checking the original.
An invalid, duplicate within a batch or stale answer prevents the entire import. A manual correction
supersedes a previous assessment for that version. Changes to text, relevant preferences, rules, masking,
instructions or schema invalidate reuse. New evidence such as a confirmed date requires a new observation.

See [offline acceptance cases](../tests/test_linkedin_posts.py) and [publication recovery](../tests/test_storage_safety.py).
