# Job Assistant

Local, single-user vacancy pipeline for BA/SA, systems analyst, integration analyst, and Atlassian administration roles.

## Installation

The project requires Python 3.12 or newer and uses [uv](https://docs.astral.sh/uv/) for its environment:

```bash
uv sync
uv run job-assistant --help
```

Both supported CLI entry points invoke the same application and can be used interchangeably:

```bash
uv run job-assistant --help
uv run python -m job_assistant --help
```

Create a local `.env` from `.env.example` only when enabling a workflow that needs credentials. Telegram uses
Telethon `>=1.44.0,<2`; LinkedIn Playwright processing additionally requires a local Chromium installation. Both
remain explicitly invoked workflows.

## Documentation

- This README is the user guide for setup, commands, and implemented behavior.
- [AGENTS.md](AGENTS.md) defines repository rules, invariants, and required checks for coding agents.
- [job-assistant-chat-handoff.md](job-assistant-chat-handoff.md) is the single current technical-state handoff.

Historical specifications under `specs/archive/` are non-authoritative and intentionally excluded from active
navigation.

## Source Strategy

- `headhunter`: the only vacancy source executed by `fetch-all`, using the official HeadHunter vacancies API.
- `email`: read-only Gmail job-alert ingestion through IMAPS for trusted HeadHunter and LinkedIn vacancy links; it runs from `fetch-all` but is not a vacancy-source fetch.
- `linkedin`: queued links can be processed either by manual current-page capture through the Chromium extension or by the explicit `linkedin-fetch` Playwright command.
- `linkedin_posts`: explicit [LinkedIn Posts search, local import and review](docs/linkedin-posts.md).
- `telegram`: explicit, read-only Telethon ingestion from configured channels/groups already joined by the account; it never runs from `fetch-all`.

No Habr, Wellfound, or RSS workflow is part of the active project. LinkedIn Jobs and Posts share one dedicated, locked local browser profile. Only explicit LinkedIn workflows start Playwright.

## Commands

```bash
uv run python -m job_assistant validate-config
uv run python -m job_assistant sources
uv run python -m job_assistant fetch --source headhunter
uv run python -m job_assistant fetch --source linkedin
uv run python -m job_assistant email-sync --since-days 30
uv run python -m job_assistant fetch-all
uv run python -m job_assistant fetch-all --last day
uv run python -m job_assistant fetch-all --last 3-days
uv run python -m job_assistant fetch-all --last week
uv run python -m job_assistant fetch-all --last 2-weeks
uv run python -m job_assistant capture-server
uv run python -m job_assistant linkedin-queue --status
uv run python -m job_assistant linkedin-fetch --limit 5 --dry-run
uv run python -m job_assistant telegram-login
uv run python -m job_assistant telegram-login --qr
uv run python -m job_assistant telegram-fetch --since-days 3 --dry-run
uv run python -m job_assistant telegram-fetch --since-days 3
uv run python -m job_assistant telegram-fetch --limit 5 --dry-run
uv run python -m job_assistant telegram-fetch --limit 1000 --all-history --show-targets --export-shortlist --dry-run
uv run python -m job_assistant telegram-fetch --since-days 30 --export-shortlist --export-channel-check --dry-run
uv run python -m job_assistant telegram-audit --since-days 3
uv run python -m job_assistant shortlist
uv run python -m job_assistant shortlist --source headhunter
uv run python -m job_assistant shortlist --source linkedin
uv run python -m job_assistant shortlist --source telegram
uv run python -m job_assistant shortlist-deduplicated
uv run pytest
```

### Quick fetch aliases

Use the installed `qf WINDOW SOURCE SIZE` executable for a compact, composable fetch command. It is available directly
as `qf` while the project environment is active, or through `uv run qf` without activation:

```bash
qf 1d all 25
qf 2d hh 50
qf 1w lj 20
qf 1w lp 20
qf 1w all 25
qf 1w tg 30
qf 10d tg 5
qf 10d lj 5
qf 2w all 50
qf 3w hh 100
qf 1m all 50
```

The same arguments work with `uv run python -m job_assistant qf 1w lp 20`. Accepted windows are
`1d`, `2d`, `3d`, `1w`, `10d`, `2w`, `3w` and `1m`. `SIZE` caps final ranked unique vacancies after history
exclusion. It does not set the number of posts to read. Use `--force` only to allow another successful HH fetch.

| Source | Collection |
| --- | --- |
| `hh` | HeadHunter only |
| `lj` | LinkedIn Jobs queue and shortlist recheck. Deprecated `li` warns on stderr and runs this same stage once. |
| `lp` | Bounded LinkedIn Posts search and verification using the dedicated browser profile |
| `tg` | Read-only Telegram. Saved checkpoints take precedence over the initial window. |
| `all` | HH/email, Jobs, Posts and Telegram in order. RVC stays excluded. |

Jobs keeps the internal key `linkedin`, the existing queue, captures and `linkedin-*` commands. Quick fetch
processes pending items within the window without a separate count limit, rechecks candidates with
`--since-days` and uses email receipt dates for Jobs selection. Standalone `linkedin-fetch --recheck-shortlist`
also accepts `--recheck-all-saved`. The Posts window always requires a confirmed publication date. Search
coverage is bounded and the browser adapter has only been tested offline. See [Posts](docs/linkedin-posts.md)
for local input, date evidence, failure handling and manual review.

`output/combined_shortlist.md` is the canonical delivery. A single-source invocation limits it to that source,
including matching merged vacancies. Use `shortlist --source hh|lj|lp|tg` to publish from saved data and
`--since-days DAYS` for a dated view. Unscoped `shortlist` uses all saved sources. Shared exports also refresh
`output/shortlist_hh.md`, `output/shortlist_li.md` (Jobs, historical filename), `output/shortlist_lp.md`
and `output/shortlist_tg.md`. Posts needing clarification go to `output/linkedin_posts_review.md` outside
the size limit and delivery history. The old `output/shortlist.md` is unused.

Shortlist cards combine score, work format, language, salary and publication date on one line, and scoring reasons
and matched signals on another. Role relevance and employment type remain in the structured exports but are omitted
from shortlist cards. Location restrictions and Telegram references appear when present. Identical warning sets
across multiple displayed cards are omitted from Markdown; different warnings stay on their cards. All warnings
remain in structured exports.
For rendered Markdown in VS Code, open a shortlist and press `Ctrl+Shift+V`, or `Ctrl+K` then `V` for a side preview
([VS Code Markdown documentation](https://code.visualstudio.com/docs/languages/markdown)). Plain-text reading in
Notepad++ also works; vacancy URLs remain visible.

An available source has a valid authoritative store with eligible records, whether saved by this run or an earlier
one. A failed, disabled or skipped refresh does not exclude its saved records from `all`. Missing stores contribute
no records; damaged stores stop rebuilding. Fallback records have not necessarily been rechecked for freshness or continued availability.

`qf all` reports HH, email, LinkedIn Jobs, LinkedIn Posts and Telegram separately. A LinkedIn protective
stop also skips any remaining browser stage for that profile. Other
independent stages continue, then the final shortlist is built from valid saved stores. The console and final
`run_summary.json` record each stage as `success`, `skipped` or `error`, with overall `status: partial` and exit code 1
if any stage failed. With no errors the exit code is 0, including intentional skips. Source-specific `qf` uses the
same rule and can publish its saved fallback while returning 1. Ctrl+C or an explicit abort stops the whole command;
storage/publication failures also stop it before any unsafe final rebuild. Earlier completed source writes remain
saved. A final publication failure retains the publication journal described below and never reports partial success.

The same temporary shortlist override is also available as `fetch -n SIZE`, `fetch-all -n SIZE`,
`linkedin-fetch -n SIZE`, `telegram-fetch -n SIZE`, and `shortlist -n SIZE`.

### Previously published vacancies

A final delivery consists of the ranked cards in `output/combined_shortlist.md` after a standalone shared export
(including a fetch or import that rebuilds it), or in `output/deduplicated_shortlist.md` after an explicit
`shortlist-deduplicated`. Each publication adds those cards to the same cumulative `output/shortlist_history.json`.
A source-specific run records only its canonical selection. Automatic source views, channel checks, previews, and
dry runs contribute zero deliveries. During `qf` and per-item LinkedIn imports, intermediate rebuilds can save
raw records and refresh derived views. The final publication writes the canonical report, history, and summary
together. A completed partial `qf` counts as a delivery even when the command exits 1.

Ranking skips matches from every previous delivery before applying the size limit, so lower-ranked fresh candidates
can fill the shortlist. An empty report preserves history. These commands allow repeats for one publication.

```bash
uv run qf 1w all 20 --include-seen
uv run python -m job_assistant shortlist --source lj -n 20 --include-seen
uv run python -m job_assistant shortlist-deduplicated -n 20 --include-seen
```

The option keeps ordinary eligibility checks, including closure and confirmed-application blockers. New entries
in that run also enter history. The shared identity rules below apply across sources and to reposts. Raw and
combined vacancy stores retain seen records. The structured `previously_exported` field describes the comparison
at selection time.

### Conflicting geography across copies

If deduplication finds two saved copies of the same vacancy and one explicitly allows remote work from Georgia
while another explicitly restricts it, the vacancy is held for manual review, even with `--include-seen`.
`output/geography_review.md` shows the conflicting source copies, locations and original wording. Ordinary
shortlists, source views and `shortlist-deduplicated` omit the vacancy; the conflict adds no delivery or history alias.
The shared run summary counts these cases as `geography_review_count`; `combined_jobs.json` and CSV keep the
structured `geography_conflict_versions` evidence. The review report is regenerated from the available saved copies.

A reliably newer complete version with a comparable posting timestamp and shared vacancy identity can supersede
the older evidence. Fetch times, email receipt times, ties, and a newer repost on another platform do not establish
supersession. `Germany or Georgia` within one copy is an alternative, not a conflict between copies. Missing
geography alone does not trigger this rule.

On first publication the exporter seeds the history from ranked vacancy links in available canonical, deduplicated,
and legacy shortlist snapshots, including saved repair copies. It also retains identities from
`recovered_shortlist_state.json` together with the original evidence and exclusions. A matching historical
card can acquire aliases from the legacy `previous_combined_shortlist.json`. That baseline alone cannot establish
delivery. Source views, preview files and `combined_jobs.json` supply no delivery evidence. Older deliveries whose
snapshots and identities are missing remain unknown. Restore a damaged history before retrying publication.

`fetch-all` automatically fetches only HeadHunter. It then runs enabled read-only email ingestion as a separate stage
before rebuilding outputs. `fetch --source linkedin` starts neither LinkedIn workflow and makes no LinkedIn request; it
only prints instructions for extension capture and explicit `linkedin-fetch`. Playwright never starts implicitly
through `fetch` or `fetch-all`.

## Persistence

Combined outputs under `output/` are derived data. They are rebuilt only from these authoritative stores:

- latest successful `output/headhunter_raw.json`;
- LinkedIn records stored in `output/manual_imports.json` by the extension, explicit `linkedin-fetch`, or explicit manual import.
- LinkedIn Posts observations and assessments in `output/linkedin_posts.json` from explicit search or local import.
- Telegram records stored in `output/telegram_raw.json` by explicit `telegram-fetch` runs.

Posts use role identities and strong vacancy evidence. A shared post URL or matching title, company and
location alone cannot merge them. For other sources, shared deduplication uses canonical URLs and source IDs, exact normalized descriptions, and company/title/location
identity. The company/title/location key is sufficient on its own, even when URLs, IDs, or descriptions differ;
the user accepts this tradeoff for otherwise indistinguishable titles. Text inside parentheses is part of the title.
Another rule matches different-URL reposts when normalized company and title are exact and substantive descriptions
have at least 98% word-multiset overlap. A Telegram post URL or recruiter handle is a contact/provenance link, not a vacancy ID: one post can contain several openings. An exact provider ID or vacancy link can establish an alias to a delivered card; a similarity-only match is not remembered as a new delivery.

Email ingestion writes `output/email_candidates.json`, `output/linkedin_email_queue.md`, and `output/email_state.json`.
Re-importing can recover vacancy links from messages still available in the configured mailbox within the selected lookback period.
Back up `output/email_candidates.json`: it is the processing ledger, not just a derived report. A non-dry sync journals this ledger, the queue view, the mailbox checkpoint and any updated HH raw snapshot as one recoverable set. A failed HH lookup remains pending for a later explicit sync, even if the message has left the lookback window. A normal rerun does not resurrect already imported records after a successful empty HH search. `--full-refresh` rescans the selected window, refreshing HH entries found there without resetting completed LinkedIn entries. Checkpoints are scoped to the account, mailbox and IMAP UIDVALIDITY. A legacy unscoped checkpoint triggers a one-time rescan; keep the candidate ledger.

Telegram checkpoints and deterministic extraction failures are stored separately in `output/telegram_checkpoints.json`
and `output/telegram_failures.json`. Rebuilds do not trust old `combined_jobs.json`. Failed or skipped HeadHunter runs
do not replace valid LinkedIn or Telegram records with empty output.

Both `fetch` and `fetch-all` replace the HeadHunter snapshot only after a **complete successful search**, including
an empty result (`[]`). A failed, incomplete or skipped search preserves the preceding snapshot. Completeness requires
consistent pagination and all requested pages and relevant vacancy details. Reaching `pages_per_query` before the
last page, a truncated API result, malformed records, a page failure or a detail failure makes the whole search
incomplete. The configured page cap is never silently expanded. Narrow the queries/window or adjust the cap when
necessary. Successfully retrieved email HH records are added to the new complete snapshot or to the preserved one.
The daily successful-run status is recorded only after the resulting outputs have been published.

Same-ID HH updates use explicit successful-response metadata (`__hh_response`: origin, completeness and UTC
receipt time) recorded only after validating a full API detail response. The newer successful observation wins
in search/email merges regardless of list order; errors, incomplete details or unverified observations cannot
replace a proven successful record. A verified full response can replace a legacy record without metadata.
Legacy records remain readable; when neither observation proves freshness (or receipt times tie), the existing
record is retained. Repeated imports keep one record per HH ID. These rules do not change cross-source deduplication
or complete-snapshot replacement, including a successful empty snapshot. Receipt-time ordering assumes a reliable
local clock; HH publication dates are not used as update timestamps.

Authoritative HH, manual/LinkedIn Jobs, Posts and Telegram stores are read strictly. Missing files are allowed on the first
run; existing malformed JSON, invalid record containers, incompatible source markers or invalid core fields stop
processing with a content-free error. The original file stays in place, including when a replacement HH result is
available. Existing wrapped/unwrapped records and legacy LinkedIn source markers remain supported. An HH record
without a title is rejected at the read boundary instead of being silently dropped by normalization. Repair invalid
data before retrying.
The email candidate queue and its checkpoint are also strict: a damaged ledger stops the run, not an empty replacement. Other callers such as derived source status have their own recovery semantics. If a publishing command first restores a pending final delivery, it stops so that you can read the restored shortlist. Run the command again only to request another delivery.

`export_all` prepares a complete publication before replacing any destination: HH raw, `combined_jobs.json`,
`combined_jobs.csv`, canonical and source-specific shortlists, blocked/role-review Markdown and summary. Every source
view is refreshed, including empty ones. The publication keeps prepared bytes and checksums under
`output/.publication-stage-*` and writes `output/.publication.json` before any replacement. Summary is replaced last.
A write/replace failure or process interruption after that point leaves the journal, so mixed results are detectable.
The next authoritative read/rebuild finishes **the same prepared set** before proceeding. Recovery validates every
staged file first, then repeats the replacements; it is safe to retry after another interruption. It never rebuilds
HH from a possibly mixed combined output. Recovery can also be invoked without any vacancy collection:

```bash
uv run python -m job_assistant recover-output
```

Do not use reports while `.publication.json` exists, or delete the journal or its referenced staging directory.
If either is damaged or missing data, automatic recovery stops without further replacements; restore the complete
staging set from a backup before retrying. Interrupted preparation may leave unreferenced staging directories, but
does not change the published files. A leftover `.publication.lock` file is normal: the operating-system lock is
released on process exit. Both final shortlist reports use the same publication protocol with their cumulative history.
Telegram raw/failure/checkpoint updates and each channel-check report set also publish together. Standalone Markdown
exports use a flushed temporary file and replacement instead of truncating the destination.

These sequential replacements are **not an atomic multi-file transaction**. External readers can see intermediate
files during publication and must coordinate with writers; the journal makes interruption visible but does not give
readers a snapshot. Run one ingestion/rebuild command at a time per output directory: the publication lock protects
publication/recovery, not the entire read/modify/write workflow. Source-first LinkedIn/Telegram ingestion and
email/status state remain separate from the combined report publication; if ingestion stops before export, rerun
`shortlist` to bring reports up to date with saved sources. Prepared files are flushed; directory syncing is used
where supported. Windows/WSL file replacement is supported without renaming open temporary files, but power-loss
durability depends on the filesystem and platform (portable directory syncing is unavailable on Windows). The
journal is recovery state, not a substitute for backups.

## HeadHunter

Use `--last day`, `--last 3-days`, `--last week`, `--last 10-days`, or `--last 2-weeks` with `fetch` or `fetch-all` for a quick
publication-date window. HeadHunter receives the corresponding official API `period` value; on `fetch-all`, the email
alert lookback uses the same window. Omitting `--last` preserves the configured HH behavior and the existing 30-day
email lookback. LinkedIn Jobs remains queue-driven, while Telegram keeps its explicit `--since-days` option.

Permanent and dated employer exclusions are listed in [config/preferences.yaml](config/preferences.yaml).
`until` is inclusive: the day after it, the temporary exclusion no longer blocks a vacancy. A dated entry
remaining in the configuration is not evidence that the employer is still blocked.

HeadHunter uses configured official API search groups:

- remote search without timezone restrictions;
- onsite/hybrid search restricted to Tbilisi;
- strict title prefiltering before detail requests;
- optional OAuth through `HH_ACCESS_TOKEN` if `require_authentication: true` is configured.

The connector does not use Playwright, browser automation, CAPTCHA bypasses, or live requests in tests.
An explicit `archived: true` response blocks a HeadHunter vacancy even without an archive date.
An availability audit can retain a confirmed HTTP 404/410 as `__hh_unavailable` on the saved raw record;
normalization blocks that record without deleting its successful description. Network/authentication errors are
not closure evidence.
The shared filter also blocks passed application deadlines. Publication age alone is not a closure signal.

## Application emails and exclusion history

```bash
uv run python -m job_assistant email-applications-sync
uv run python -m job_assistant email-applications-sync --dry-run
uv run python -m job_assistant email-applications-sync --rescan
uv run python -m job_assistant application-record https://www.linkedin.com/jobs/view/1234567890
```

`application-record URL [URL ...]` records your explicit confirmation of an application and rebuilds locally.
It supports HH and LinkedIn vacancy URLs, keeps user confirmations separate from email evidence, and is idempotent.
Use it when an application has no matching confirmation email; it makes no external requests.

`email-applications-sync` uses the existing Gmail IMAP credentials and selects Gmail's All Mail folder read-only.
It searches the entire incoming history, including archived mail, with Gmail's server-side **subject** search for
configured target roles plus project-manager titles. The sender can be HH or any employer/ATS. Sent mail and
drafts are excluded. Spam and Trash are outside Gmail All Mail. It fetches only the matching messages' headers,
checks the subject again, then fetches bodies with `BODY.PEEK`. Unrelated subjects and recognizable job digests
do not have their bodies downloaded. Failed restricted searches never fall back to reading the mailbox broadly.
The restricted IMAP search declares `CHARSET UTF-8` and sends the query as a UTF-8 literal, including Russian roles.

Only explicit application evidence in the subject or body (including confirmations and rejections) creates an exclusion. Invitations to
apply and job alerts do not prove an application. Job IDs/links identify the application; recommendation-footer
links are ignored. When there is no job link, one exact title-and-company match in the complete saved vacancy set
can resolve it. Missing or ambiguous identities remain recorded but do not hide vacancies. Resolved identities
are retained, so later openings cannot silently replace the target of an earlier email.
Linkless subjects in the form `Role — Company` (also a spaced hyphen or pipe) use the same unique, exact pair check.
IMAP header folding is compared after whitespace normalization, with Message-ID checked independently.

`output/application_history.json` retains minimal application evidence and independent incremental checkpoints;
`output/applications.md` shows the history and unresolved entries. Full email bodies and attachments are not saved.
Confirmed applications are blocked through the shared duplicate identities after merging sources, so canonical,
source-specific and deduplicated shortlists exclude them. Raw vacancy records and application history are preserved.
The run summary includes `already_applied_count`, history availability and unresolved evidence counts.
Canonical and source shortlists show when history is missing or application evidence remains unmatched.

`fetch-all`, `email-sync`, and therefore `qf ... all ...` sync this restricted application history before their
existing alert ingestion. The standalone command above reads only application-subject mail and rebuilds results;
it does not run the separate JobAlerts reader. Collection windows and alert `--full-refresh` do not truncate or
reset application history. `--rescan` revisits matching messages and can resolve an older unmatched entry without
changing identities that were already resolved. `--dry-run`
writes nothing. Tests use synthetic messages and fake IMAP exclusively.

## LinkedIn Posts

Use `uv run qf 1w lp 20` for explicit collection or `uv run python -m job_assistant lp-import posts.jsonl` for
local ingestion. The [Posts guide](docs/linkedin-posts.md) covers settings, sample JSONL and review commands.

## LinkedIn Capture

Recapturing a saved vacancy with an explicit closure marker persists that closure while retaining its original
description. English and Russian closure markers are recognized. If a later LinkedIn page triggers a protective
stop, closures already observed in that run are still applied to local shortlists before the stop is reported.

Start the local receiver:

```bash
uv run python -m job_assistant capture-server
```

Install `browser_extension/` as an unpacked Chromium extension and configure the local token from `data/capture_token`. Open a LinkedIn job page, review/edit the prefilled vacancy title and company in the popup, then save. Capture is always user-triggered and sends visible page text to `http://127.0.0.1:8765/api/v1/manual-capture`.

Queued LinkedIn links can also be processed explicitly with Playwright:

```bash
uv run python -m job_assistant linkedin-fetch --login
uv run python -m job_assistant linkedin-fetch --limit 5 --dry-run
uv run python -m job_assistant linkedin-fetch --limit 5
```

`linkedin-fetch` is opt-in queue processing, not a scheduled or automatic source. `--login` opens a headed Chromium window for manual login and stores browser state only in the dedicated local persistent profile. A normal run applies the title prefilter before navigation, uses a newly selected 5–20 second delay after each opened vacancy, blocks image/media/font requests, extracts semantic job content, and checkpoints each processed queue item. `--recheck-shortlist` additionally rereads already saved, currently eligible LinkedIn candidates; `qf` enables that mode automatically. Login-required, CAPTCHA, account-restriction, or similar barrier pages stop the run and are never bypassed. An explicit rate-limit signal also stops immediately without retry, writes only sanitized local block timing to `output/linkedin_rate_limit_state.json`, and requires a separate invocation after two minutes. Successful extension and Playwright captures enter the same normalization, deduplication, filtering, scoring, persistence, and export pipeline. LinkedIn pages marked as no longer accepting applications are persisted as expired with a blocker reason and excluded from rebuilt shortlists.

## Telegram Ingestion

Use a separate Telegram account and create API application credentials locally at `my.telegram.org`. Copy
`.env.example` to `.env` and populate these values only on the local machine:

```dotenv
TELEGRAM_API_ID=
TELEGRAM_API_HASH=
TELEGRAM_PHONE=
TELEGRAM_SESSION_PATH=data/telegram_sessions/job_assistant
```

Do not paste credentials, verification codes, 2FA passwords, or session data into chat, logs, fixtures, or committed
files. `telegram-login` prompts for the normal verification code and optional 2FA password with hidden terminal input.
The resulting `.session*` files live under the ignored session directory and are restricted to the local user where
the platform permits. On POSIX systems, a newly created session directory is mode `0700` and session database artifacts
are mode `0600`. If `TELEGRAM_SESSION_PATH` uses an existing directory, restrict that directory to the local user first;
the command stops instead of changing permissions on an arbitrary existing parent directory. Before prompting, it prints
only Telegram's non-sensitive delivery metadata: the current
delivery type, next delivery type, and retry timeout. If the current type is `app`, check an already logged-in
Telegram client; Telegram may deliver the code there instead of by SMS. Connection failures are reported separately
from invalid credentials or verification-code errors.

Use `telegram-login --qr` to authorize by scanning a QR code from an already logged-in Telegram client. On an Android
or iPhone Telegram app, open `Settings` → `Devices` → `Link Desktop Device`, then point that built-in scanner at the
terminal. A regular phone is sufficient if it is already logged in to the same account; do not use the ordinary camera
or a third-party QR scanner. The QR matrix is generated locally in the terminal with the pure-Python `qrcode` package;
explicit black/white terminal cells keep it scannable on both light and dark terminal themes. No QR URL/token is printed,
saved, or sent to an external service. Telegram controls each token's individual expiry, so
the command refreshes an expired token locally and keeps the QR login window open for up to 60 seconds total. After
that window it stops safely and asks you to rerun the command. If the account requires 2FA, the password is requested
with hidden terminal input after the QR scan.

```bash
uv run python -m job_assistant telegram-login
uv run python -m job_assistant telegram-login --qr
uv run python -m job_assistant telegram-fetch --limit 5 --dry-run
uv run python -m job_assistant telegram-fetch --limit 1000 --all-history --show-targets --export-shortlist --dry-run
uv run python -m job_assistant telegram-fetch --since-days 3
```

The adapter is read-only: it never sends, edits, deletes, forwards, joins, or globally searches. It first enumerates
the account's existing dialogs, resolves only configured usernames found there, then reads each source sequentially
with the configured pause. Missing/unjoined sources are reported and never joined automatically. Telegram flood waits
up to the configured safe limit are honored; longer waits stop the run without a bypass.

The sole configured Telegram source is `careerspace`, based on the latest 30-day trial. All other evaluated sources
were removed from the active allowlist and are not read by future Telegram runs. `tbilisi_work` remains unconfigured
while membership approval is pending.
The zero-yield sources from the 30-day check were removed from the active allowlist; they are not read by future
Telegram runs. The excluded list is retained in configuration but never read:

- `habrcareer_bot`: duplicates Habr Career by origin;
- `g_jobbot`: interactive personalized bot requiring a separate adapter;
- `myjobit`: mixes office vacancies and candidate resumes with weak geographic precision;
- `twinslashjobs`: predominantly a low-volume single-employer feed.

The first fetch reads three days by default. Later runs start from each source checkpoint with a 12-hour configurable
lookback so recent edits are revisited. Identity is `channel_id:message_id:vacancy_index`; replacing an edited record
never changes its original `published_at`. A dry run reads and parses but does not import, checkpoint, update source
status, rebuild combined outputs, or write an audit. The explicit `--export-shortlist` option may write only the
eligible preview report to `output/shortlist_tg.md`; its vacancy URLs remain visible as copyable text. `--limit` is deliberately dry-run-only: persisting a newest-first partial
history could otherwise advance a checkpoint past unread older messages. Add `--all-history` to ignore the day cutoff:
the adapter inspects up to the limit from each joined source, globally selects the newest messages up to that limit,
then parses only that selection. `--show-targets` prints eligible vacancies after the shared normalization,
deduplication, filtering, and scoring pipeline in the same score/publication-date order as the canonical shortlist.
In both normal and `--dry-run` mode, Telegram ingestion may send an external HTTPS GET to a target vacancy’s
public `apply_url` to read the linked page for role and location checks. If the page cannot be read, the Telegram
message text is still used. It does not submit an application or crawl links found on that page.

`telegram-fetch --since-days` accepts a deterministic read window of 1–90 days. A one-off dry-run recheck can
temporarily add a previously removed source to the local allowlist, then restore the configured active sources.

`--export-channel-check` ignores saved checkpoints only for that dry run so it can inspect the complete requested
`--since-days` window. It creates a timestamped directory under `output/`, one Markdown shortlist for every configured
channel (including zero-result or unavailable channels), and a count-sorted `index.md`. Filenames are prefixed with
rank and passed-vacancy count. These reports contain only vacancies that pass the same deterministic normalization,
deduplication, filtering, and scoring path. Telegram-derived shortlist entries include the original `@channel` and
Telegram post URL alongside the copyable application URL.

Vacancy detection, multi-vacancy splitting, title prefiltering, and extraction are deterministic. Posts tagged
`#резюме` or `#resume` are rejected as candidate resumes, regardless of case. Other candidate resumes,
news, courses, advertising, events, and under-specified link-only posts are rejected or recorded as extraction
failures. Telegram content is never sent to an LLM, embeddings service, or other AI/ML system. Accepted records enter
the existing deterministic normalize, deduplicate, filter, score, and export path used by HeadHunter and LinkedIn.
The source-specific command writes `output/shortlist_tg.md` using the same eligibility and score/date ordering
as the combined shortlist:

```bash
uv run python -m job_assistant shortlist --source telegram
```

`telegram-audit --since-days 3` reports the current three-day window and reads the preceding equal window only to test
the conservative two-window removal rule. It reports per-source yield, parse failures, unique relevant vacancies,
and ordered pairwise containment:

```text
containment(X, Y) = vacancies from X also found in Y / valid vacancies from X
```

It only recommends review when both consecutive windows meet at least 80% containment, the containing source is no
later, and its relevant yield is at least as good. Removal review is emitted only for the specified consecutive
three-day windows; other `--since-days` values remain descriptive audits. It never changes source configuration. The report explicitly states
whether `it_job_offers` was active in the current window if that source is configured; otherwise it reports that the
source is not configured.

## Gmail Job Alerts

Create local environment configuration, then fill only the variables required for the workflows you enable:

```bash
cp .env.example .env
```

Configure `.env` with an app password for a dedicated Gmail label/mailbox:

```dotenv
EMAIL_IMAP_HOST=imap.gmail.com
EMAIL_IMAP_PORT=993
EMAIL_IMAP_USER=you@gmail.com
EMAIL_IMAP_APP_PASSWORD=your-app-password
EMAIL_IMAP_MAILBOX=JobAlerts
```

Run:

```bash
uv run python -m job_assistant email-sync --since-days 30
```

The alerts reader opens the configured mailbox read-only and uses `BODY.PEEK[]`. The separate applications check searches Gmail All Mail by target-role subject and fetches a body only after the header matches (see Application history). Neither reader moves, deletes or marks messages as read. Recognized LinkedIn job links enter the opt-in queue; HH IDs are looked up through the official API. A protective HH stop also stops email detail lookups during that run.

## Quality Rules

- Unknown work mode is not treated as remote.
- Remote roles with unconfirmed eligibility from Georgia remain in the shortlist with a warning. Broad labels such
  as Europe/EMEA are not proof of a legal restriction; explicit restrictions still block.
- Onsite/hybrid outside Tbilisi is blocked.
- Explicit Russia-only work-location restrictions are blocked (e.g. `удалённо (с территории РФ, UTC +3)`).
  A time zone alone or the employer’s city in HeadHunter is not a remote-work residence restriction.
- Russian citizenship by itself is not blocked.
- Posts require a substantive RU/EN version and exclude mandatory third languages, including Spanish.
- For other sources, explicit requirements for languages other than Russian, English, or Spanish are blocked.
  This includes fluency requirements such as “Fluent in German, both written and spoken,” even when the
  description itself is English. Requirements in either the full description or its requirements section are checked.
- Mandatory advanced Spanish (C1/C2, fluent or native) is blocked; optional proficiency and alternatives satisfied
  by English are not mandatory Spanish requirements. The accepted description languages remain `en`, `ru`, `es`.
- Outside Posts, descriptions must be identified as Russian, English, or Spanish (`languages.accepted: [en, ru, es]`).
  This is a hard filter for every source, reapplied after deduplication. Unsupported, empty, or unidentified
  descriptions are excluded; an English title, requirements excerpt, or declared language cannot override the body.
  LinkedIn language checks isolate the description from page controls and the language-selector footer; captures
  containing only the job header and promotional interface text are excluded as unidentified descriptions.
  Detection is local and rule-based, including Polish with or without accents, with no network or AI/ML service.
  Ambiguous descriptions are conservatively excluded, so some valid descriptions may need review.
- Salary is blocked when the known maximum is **strictly below 200,000 RUB** **or** the known minimum is **strictly below 150,000 RUB**, in monthly net equivalents. Test each available bound independently: 149–250k fails; 150–200k passes the salary check. `1 USD = 87 RUB`, `1 GEL = 33 RUB`; yearly amounts are divided by 12. An absent bound is not zero. Unsupported currencies/periods do not establish a salary blocker. HH accepts structured `salary`/`salary_range`; a supplied range unit is not the payment frequency. Telegram text distinguishes “from” and “up to”, explicit periods and gross/net. The Russian phrase “за месяц” is an explicit monthly period, not an unknown qualifier (see [the Telegram salary boundary test](tests/test_pipeline_selection_audit.py)).
  Thresholds refer to net pay; an unspecified gross/net basis is treated as net. Explicit structured gross markers
  are retained. The user's screening assumption estimates Russian-market net as `gross / (1 + 13/87)`,
  equivalently `gross × 87/100`: 100 gross consists of 87 net and 13 tax.
  other markets use gross as approximate net (the user's stated Georgia 1% is ignored). Explicit `hiring_country`
  or an explicit hiring statement such as `The employer will hire you in Georgia` takes precedence; otherwise
  RUB/RUR/₽ means Russia. Recognition is limited to supported country names and unambiguous hiring statements.
  Source, description language and employer office location do not establish the hiring country. Markdown shows the
  original gross and estimated net together; the filter uses that estimate without modifying stored gross amounts.
- For versions sharing a vacancy ID or URL, unequal timezone-aware posting datetimes select the newer complete
  description and conditions. Receipt, capture and fetch times do not establish posting freshness. Missing/equal dates,
  partial descriptions or unresolved conflicts retain combined evidence with a warning. Closure/application evidence
  survives this content selection. This does not change raw-store availability checks or the accepted C15 identity rule.
  Conflicting salary offers are retained in JSON and the CSV `salary_variants` column, and shown in Markdown with
  their sources; a salary blocker applies only if every offer
  can be evaluated and fails the threshold. A passing or unevaluable offer keeps the vacancy available for review.
- A remote keyword alone is insufficient: negated remote options and remote access/client/system references do not
  establish remote work. Working hours/timezone preferences impose no additional filter.
- Role relevance normally requires a target-title match.
- Description-only relevance requires at least two distinct strong BA/SA, modeling, integration/API, Atlassian administration, SQL/data, or technical documentation signal groups.
- Token-boundary matching prevents `intern` from matching `internal` and `AI` from matching ordinary words.
- There is no percentage-match threshold. All sources use shared eligibility rules and deterministic
  score/publication-date sorting.
