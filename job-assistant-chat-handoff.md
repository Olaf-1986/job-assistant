# Job Assistant: Current Technical State

This is the single current technical-state handoff. See [README.md](README.md) for installation and commands and
[AGENTS.md](AGENTS.md) for repository rules, invariants, and required verification. Historical specifications are not
current scope.

## Pipeline Topology

`fetch-all` has one automatic vacancy-source producer: HeadHunter through the official vacancies API. Its sequence is:

1. run the HeadHunter source;
2. run enabled email ingestion as a separate, isolated stage;
3. rebuild combined outputs through the shared pipeline.

Email errors are sanitized and isolated so successful source data can continue through rebuild and export. Email is an
ingestion stage, not another automatic vacancy-source fetch.

Every active raw vacancy passed to normalization has an explicit `__source` of `headhunter`, `linkedin`, `linkedin_posts` or `telegram`. The shared pipeline
then normalizes, deduplicates, filters, scores, and persists/exports records. Missing, unknown, or conflicting raw source
markers are errors; legacy persisted records receive their source only at their known persistence boundary.
Outside Posts, description-language eligibility uses the shared `languages.accepted` allowlist (`en`, `ru`, `es`), validated to reject
other configured codes. The local deterministic detector does not default unknown text to English or all Cyrillic to
Russian. English headings, requirements excerpts, and manual language metadata cannot override the description.
For those sources unsupported or unidentified descriptions are hard-blocked. Shared filtering rechecks merged descriptions
after deduplication. LinkedIn Jobs’ early language gate uses the same configured allowlist, including Spanish.
For full-page captures, language detection isolates the job-description section and excludes promotional UI/footer
text; header-only captures cannot qualify as English when the description is missing.
This conservative rule-based detection may reject ambiguous supported-language descriptions; no AI/ML or live service
is used for detection.
Explicit language requirements are an independent blocker: English descriptions requiring German fluency, for
example, remain excluded. Fluency/proficiency/native-language prefixes accept ordinary spaces, tabs, and line breaks;
both full descriptions and requirements sections are checked.
Different-URL reposts are deduplicated only when normalized company and title are exact and substantive description
word multisets overlap by at least 98%, in addition to the existing exact identity keys.
The two net monthly checks are independent: block a known maximum strictly below `200,000 RUB` or a known minimum strictly below `150,000 RUB`. Equality alone passes. See [README quality rules](README.md#quality-rules) for units and examples.
These are net thresholds; an unspecified basis is assumed net. Structured gross markers are preserved. The user's
screening assumption uses gross / (1 + 13/87), equivalently gross × 87/100 for Russia; other markets ignore the
stated Georgia 1%. Explicit `hiring_country`
(or an explicit supported hiring-country statement in the description) takes precedence; otherwise RUB/RUR/₽ implies Russia.
Filtering and Markdown share the estimate; stored amounts stay gross. This is a user assumption, not a tax model.
For duplicates sharing ID/URL, unequal timezone-aware posting datetimes select the newer complete conditions;
email receipt/capture/fetch timestamps do not. Equal/missing dates and partial or unresolved versions retain evidence
with a warning. Closure/application blockers persist. Raw-store availability checks retain their separate semantics.
Conflicting salary offers are preserved with provenance in JSON, CSV `salary_variants`, and Markdown; the salary filter blocks only when all offers are evaluable
and below threshold. Mixed or unknown offers remain available for review with a warning.
Remote technology/client references and negated remote options do not establish remote work; hours are unrestricted.
Mandatory Spanish C1/C2/fluent/native requirements are blocked independently of the ru/en/es description allowlist.
Remote geography uncertainty is warning-only for normal shortlist eligibility, including ambiguous Europe/EMEA
labels; explicit restrictions and unknown work modes needing review stay blocking.
Shortlist cards omit role-relevance/employment rows, combine match evidence, and omit identical warning sets
across multiple displayed cards; warnings remain in structured exports. Detailed fields remain in JSON/CSV. No percentage-match threshold is enabled.
For the current employer list and inclusive expiry dates see `blockers` in [config/preferences.yaml](config/preferences.yaml).

## Ingestion Boundaries

Application exclusions ([specification](specs/application-history.md)) come from persistent `application_history.json`: restricted Gmail subject searches use
`CHARSET UTF-8` and a literal, while `application-record URL [URL ...]` records explicit user confirmations offline.
Shared rebuilds reapply both kinds after deduplication. Unmatched email evidence does not block by title alone;
shortlists and summaries disclose missing history or unresolved evidence. Existing bound identities are not reassigned.
HH archive flags, confirmed unavailable audit flags and passed deadlines block saved records. LinkedIn duplicate
captures retain new closure observations, and closures found before a protective stop still trigger a local rebuild.
Saved raw descriptions remain available. Publication age alone is not treated as closure evidence.

### HeadHunter

- Searches use the official API, including configured search text, area, schedule, and work format.
- Detail-response skills, professional roles, specializations, and available tag fields are retained as analysis tags
  for role filtering and scoring without modifying the vacancy description.
- Remote searches have no timezone restriction; onsite/hybrid searches are limited to Tbilisi.
- Explicit Russia-only work-location restrictions are blocked; Russian citizenship alone is not.
- HeadHunter email candidates are retrieved by vacancy ID through the official API.

### Email

- The alerts reader uses the configured mailbox; the distinct restricted applications reader searches Gmail All Mail by subject. Both are read-only.
- Messages are never deleted, moved, modified, or marked as read; credentials and full bodies are never logged.
- Only trusted LinkedIn `/jobs/view/<id>` and HeadHunter `/vacancy/<id>` URLs are accepted. Arbitrary links are not
  followed.
- LinkedIn URLs are queued without fetching LinkedIn. Normal reruns are idempotent by IMAP UID and Message-ID.
- The candidate ledger, derived Markdown queue, scoped UID/Message-ID checkpoint and any changed HH raw share a recoverable publication. See [Persistence](README.md#persistence) for retries and legacy state.

### LinkedIn Jobs

- Queue items are processed only by user-triggered current-page capture through the Chromium extension or explicitly
  invoked Playwright through `linkedin-fetch`.
- `fetch --source linkedin` only reports instructions. It starts neither workflow and makes no LinkedIn request.
- Neither `fetch` nor `fetch-all` starts Playwright or opens a browser.
- Playwright uses only its dedicated local persistent profile and manual login. Login, CAPTCHA, authwall, or account
  restriction pages stop processing and are never bypassed.
- Normal Playwright processing blocks image, media, and font resources and selects a non-repeating consecutive delay
  in the 5–20 second range after each opened vacancy.
- An explicit LinkedIn rate-limit signal stops immediately without retry, stores sanitized local timing state, and
  prevents another invocation from starting for two minutes. There is no automatic resume; processing continues only
  through a later, separate command.
- Vacancies explicitly marked as no longer accepting applications are persisted as expired, retain a blocker reason,
  and are excluded from rebuilt shortlists. `linkedin-fetch --recheck-shortlist` rereads already saved eligible
  candidates; `qf` processes every pending queue item in its requested freshness window without an additional item
  cap, then rechecks enough saved candidates for the requested LinkedIn shortlist size.
- Extension and Playwright captures use explicit vacancy title/company data and enter the shared pipeline.

### LinkedIn Posts · 1E

**Offline implementation complete. Live acceptance pending.** The [operator guide](docs/linkedin-posts.md)
covers settings, local import and opt-in review. `lj` keeps the Jobs key `linkedin` and historical view filename.
`li` warns once. `lp` has its own source, store, stage metrics and delivery view. Only `lp-fetch` or
`qf ... lp|all ...` can initiate Posts collection. Jobs and Posts use the same locked profile and rate-limit
guard. A protective Jobs stop skips Posts. No scheduler, paid API or model call is involved.

**1D evidence.** Under the local `.cache/ja7-pilot/01D/` archive, `semantic/results/manifest.json`
pins the Python run `runs/8fe123c47e30ce75/`. Use that run for stage one and `semantic/results/` for
the final report, decisions, eligible, review, incomplete and unavailable lists. The latter manifest
also pins `semantic/labels.psv` and `semantic/live.jsonl`. The 38 synthetic checks reported in 1D
are separate from the real labels and the current product tests. File digests and 300
ordered key/version pairs match. All 300 archived records have unverified completeness.
Python had 244 rejected and 56 for review (78 roles), zero eligible.
The later interactive Codex pass used 14 batches, 66 validated replies including ten negative controls,
and the separate link file had 55 visible and one unavailable among the 56. The link log has no text
version. Its pinned checksum and exact rank/key matches support availability only for those observations. The unavailable post was
already excluded by the semantic pass. The final result had 278 rejected, 22 for review (40 roles), zero
eligible and zero expired. Four priority posts covered five roles. Eighteen posts had incomplete evidence.
The 34 changes included foreign offices, residency limits, language, training and unrelated finance or
pricing work. These labels came from the interactive session and its local corrections. They provide no
independent accuracy estimate. Synthetic tests are separate. The earlier search ID and excerpt checks
alone could not supply complete new texts with publication dates.

**Implementation.** `lp_fetch.Browser` isolates navigation and response signals. `lp_dom` owns the
card and menu adapters. The list seen in the pilot sometimes exposed identity only through the post menu.
The redirect reader accepts only that control’s short references and reads Location without following it.
See [menu, redirect and protective-stop tests](tests/test_linkedin_posts.py).
`fetch_posts` owns budgets, query rotation and resumption. `lp_store.Store.current` groups only confirmed
aliases and keeps reposts separate. `lp_text`, `lp_roles` and `lp_conditions` evaluate scoped statements.
`lp_pipeline.prepare_posts` produces decisions and candidate records from saved observations on each
authoritative rebuild. The same entry point supports offline review export. Only eligible candidates
reach normalization. Shared hard filters, scoring, source projections, seen history and publication still
apply. Deleting a post removes that channel independently of Jobs. No pilot files are runtime inputs.

**Remaining risk.** Search markup, authentication, expansion and timestamp availability require a separate
authorized live check. Relative dates, incomplete bodies and unverified identities cannot establish a dated
eligible role. Ambiguous abbreviations, client locations, boilerplate and implicit shared conditions can still
fool deterministic rules. Review unknowns against the original. Keep HTTP diagnostics, preview, deeper
prefiltering, TTL and shared LinkedIn budgeting for later stages. The [offline regression tests](tests/test_linkedin_posts.py)
cover role separation, scoped attribution, replay, protection, partial publication and delivery history.
[Recovery tests](tests/test_storage_safety.py) exercise every destination including the three new views.

### Telegram

- Telegram runs only through explicit `telegram-login`, `telegram-fetch`, and `telegram-audit` commands; it is never
  started by `fetch` or `fetch-all`.
- Telethon uses the user's own API credentials and a separate local session. Verification-code and optional 2FA input
  are hidden, and session/authentication artifacts are ignored by Git. Before the code prompt, login prints only the
  API-provided delivery type, next delivery type, and retry timeout; transport failures are classified separately
  from authorization and code errors. `telegram-login --qr` uses Telethon QR login and renders only a local terminal
  matrix with explicit black/white cells; the QR URL/token is never printed, saved, or sent to an external service.
  Its update waiter is active before the matrix is displayed. Each server-expiring token may be refreshed locally,
  for a total 60-second login window. Expiration and post-scan 2FA are handled without exposing secrets. POSIX session
  directories/files are restricted to `0700`/`0600`, including paths already ending in `.session`; insecure arbitrary
  existing parent directories are rejected rather than chmod'd.
- The adapter enumerates existing dialogs and reads only configured allowlisted channel/group usernames that the
  account has already joined. It never sends, edits, deletes, forwards, joins, or globally searches.
- Sources are processed sequentially with a configurable pause. Normal FloodWait values are honored and long waits
  stop safely without bypass behavior.
- Initial runs read three days. Later runs use per-source checkpoints plus a configurable recent-edit lookback.
- `--limit` is dry-run-only so a partial newest-first read cannot advance a checkpoint past unread history.
- `--all-history` with a dry-run limit globally selects the newest messages without a day cutoff, and
  `--show-targets` prints the eligible shared-pipeline preview in canonical score/date order without persistence.
- The opt-in `--export-shortlist` dry-run flag writes only that preview to `output/shortlist_tg.md`; it does not import,
  checkpoint, update source status, or rebuild combined outputs.
- The opt-in `--export-channel-check` dry-run flag reads the complete requested day window despite checkpoints and
  writes a timestamped, count-ranked per-channel report set plus `index.md`; shortlist entries expose the original
  Telegram channel and post URL.
- Telegram messages are parsed and scored deterministically and are never sent to an LLM, embedding service, or other
  AI/ML system. External application URLs are preserved but never crawled.
- Stable source identity is `channel_id:message_id:vacancy_index`; edits preserve the API's original publication date.
- `telegram-audit` reports current-window yield and pairwise containment, consulting the preceding equal window only
  for conservative removal-review evidence. Removal review is emitted only for consecutive three-day windows. It never
  modifies configured source lists.

## Authoritative Data and Rebuilds

Combined output is derived only from the latest successful HeadHunter raw store, persisted LinkedIn extension,
Playwright or manual Jobs captures, versioned Posts observations and assessments, and Telegram raw records.
An old `combined_jobs.json` is never an
authoritative input.

`combined_shortlist.md` is the canonical Markdown shortlist of the latest completed publication. `qf all` and
unscoped `shortlist` include all available saved sources; `qf WINDOW hh|lj|lp|tg SIZE` and `shortlist --source` restrict it to the
selected source. Every shared export refreshes the source-attributed views
`shortlist_hh.md`, `shortlist_li.md`, `shortlist_lp.md` and `shortlist_tg.md`; the legacy generic `shortlist.md` is not written.
Available means valid authoritative stored data passing the shared pipeline, including earlier successful imports
when this run's source refresh failed, was disabled or was skipped. Missing stores are empty; damaged stores stop
rebuilding. Saved fallback records may be stale.
The `qf` window limits collection and rechecking. Posts require an in-window publication date even in all mode.
Jobs uses email receipt dates in qf. Other sources keep their previous all-source fallback behavior.

`qf all` records separate HH, email, Jobs, Posts and Telegram stage results. A source error or LinkedIn protective
stop ends that stage without bypass/retry and allows other sources and final rebuilding from valid stores.
Console output and the final `run_summary.json` contain `success`/`skipped`/`error` stages and an overall `success` or
`partial` status. Any error yields exit 1 after publication; intentional skips alone yield 0. Source-specific `qf`
also publishes the selected saved fallback and exits 1 on a source failure. Ctrl+C/abort stops the whole command.
Authoritative-store damage and publication failures are fatal; they never become an apparently successful fallback
rebuild. Earlier source writes/publications can already have completed before a later stage aborts.
Canonical deliveries and explicit `shortlist-deduplicated` reports share `shortlist_history.json`. Selection
excludes all previously delivered identities before applying the size limit. `--include-seen` admits them for the
current run and still records new identities. Source views, Telegram previews and intermediate qf/LinkedIn
batch rebuilds do not advance history. The first final export incorporates verifiable historical shortlist links
and recovered identities. The previous baseline can corroborate a card. Historical gaps remain unknown.
History uses shared canonical URLs, source-qualified IDs, company/title/location and description/repost matching.
Normalized records and raw stores retain seen vacancies. Each final report and its new cumulative history are
journaled together. A malformed history stops publication. A competing update requires retry.

An unresolved Georgia-allowed versus Georgia-restricted conflict between saved copies is excluded from every
shortlist without adding a delivery or a history alias. `geography_review.md` retains both copies' location evidence;
see [Conflicting geography across copies](README.md#conflicting-geography-across-copies) for the recency rule and
output fields. This does not change the treatment of ordinary unknown location or same-copy country alternatives.

HeadHunter refreshes preserve LinkedIn and Telegram records. Failed or skipped HeadHunter/email work does not erase
successful stored data. Repeated email ingestion, LinkedIn processing, Telegram message identities, vacancy IDs, and
URLs remain idempotent.

HeadHunter completion is explicit and independent of result length. Both fetch commands replace the snapshot on a
complete success, including `[]`, and retain the old snapshot on errors, incomplete pagination/details, configured
page-cap truncation or skips. Pagination stops at its validated last page. HH success status follows publication.
Same-ID merges use `__hh_response` metadata stamped only on validated successful full API details (search/detail/email
origin and UTC receipt time). Newer proven responses replace older ones, independent of list order; failed/incomplete
responses do not replace successful records. Legacy records without metadata remain supported and yield to proven
full responses; unproven/tied freshness retains the existing record. Reimport remains idempotent by HH ID.
This uses the local clock, not HH publication dates, and leaves cross-source deduplication unchanged.

HH/manual/Posts/Telegram raw reads now validate JSON structure, source identity and core fields without moving or repairing
invalid files. Missing stores are valid first-run state. Legacy wrappers
and LinkedIn markers remain compatible. Even a new HH replacement does not bypass validation of the old store.
Derived-state `read_json` recovery policies remain separate.

The complete export bundle (including authoritative HH, JSON, CSV, all shortlist views, review/blocked Markdown and
summary) uses staged bytes, checksums and `.publication.json`. Recovery rolls the saved bundle forward before
authoritative reads, or through local `recover-output`; a damaged journal/staging set blocks recovery. Summary is
last. Deduplicated report/history, Telegram raw/checkpoints/failures and channel-check report sets use the same
mechanism. Sequential replacements are not an atomic set: readers can see intermediate files, the whole ingestion
workflow requires a single writer, source-first ingestion can precede report export, and power-loss durability is
filesystem-dependent. See README Persistence for recovery instructions and exact limits.

## Scope Boundaries

Habr, Wellfound, Himalayas, Working Nomads, Built In, Dynamite Jobs, and Glassdoor are not active sources.
