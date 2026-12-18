# PacktoWorkEU — Codebase Manual

Technical reference for the desktop application: architecture, execution paths,
data ownership, collection, persistence and packaging. Paths below are relative
to the repository root unless stated otherwise.

## Stack and entry points

- Python 3.10+, PySide6 desktop UI, SQLite local storage.
- Requests and urllib for HTTP; Playwright for supported browser collection.
- `regex` for bounded pattern matching; `truststore` for OS certificate trust.
- Runtime dependencies are declared in `pyproject.toml` and `requirements.txt`.

| Command | Purpose |
|---|---|
| `python -m packtoworkeu.main` | Launch the desktop application |
| `packtoworkeu` | Installed desktop entry point |
| `packtoworkeu-scan --help` | Show supported command-line scan options |

## Run from source

Create a virtual environment and install from the project root:

```sh
python -m venv .venv
# Linux: source .venv/bin/activate
# Windows PowerShell: .\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e .
python -m packtoworkeu.main
```

A desktop session is required for interactive use. Configure and save a browser
through Browser setup before browser-based collection. Linux requires the native
Qt and browser libraries appropriate to the distribution.

## Runtime data

`paths.py` owns mutable locations:

| Item | Default |
|---|---|
| Windows user data | `%APPDATA%\PacktoWorkEU` (home-directory fallback if APPDATA is absent) |
| Other platforms' user data | `~/.packtoworkeu` |
| Database | `packtoworkeu.db` inside the user-data folder |
| Editable company lists | `seeds/` inside the user-data folder |
| Scan CSVs, logs and Assisted checkpoints | `scan_output/` inside the user-data folder |

`PACKTOWORKEU_DATA_DIR` overrides the data folder;
`PACKTOWORKEU_DB_PATH` independently overrides the database path. Both are read
during module import. Set them **before** launching/importing the app and prefer
absolute paths. A custom database outside the data folder needs its own backup.

Bundled defaults are `packtoworkeu/data/seeds/company_ATS_seed.csv` and
`packtoworkeu/data/seeds/company_Career_seed.csv`. The app creates editable user
copies; Data Management edits those copies, not the installed resources.
Resetting to bundled defaults is an explicit user action.

Before updating source or running maintenance, stop the app and back up the
user-data folder plus any custom database. SQLite uses WAL mode: do not assume
copying only a live `.db` file is a complete backup. Preserve applications,
manual country corrections, company lists, tailoring documents and scan history.
Do not delete user data to troubleshoot an import error or apply a source update.

The AI Prompt Kit stores explicitly saved prompt/CV/cover-letter text locally;
its JD editor is session-only. It assembles clipboard text rather than calling
an AI service. Scanning and JD loading still make network requests to job sites;
opening a posting uses the external browser. Local storage does not mean offline operation.

## UI and module map

The tab order is defined in `ui/app.py`:

| Tab | Implementation | Responsibility |
|---|---|---|
| Dashboard | `ui/tabs/dashboard.py` | Saved-job overview and summaries |
| Search | `ui/tabs/search.py` | Filters, paginated results, original links and saving to Applications |
| Applications | `ui/tabs/applications.py` | Local saved/applied/interview/offer/rejected states and notes |
| Tools | `ui/tabs/tools.py` | Campaign controls, progress, history and collapsed advanced operations |
| Data Management | `ui/tabs/data_management.py` | Editable ATS/Career company lists and explicit save/reset actions |
| AI Prompt Kit | `ui/tabs/tailoring.py` | Session JD, saved text documents and clipboard assembly |
| Insights | `ui/tabs/insights.py` | Filtered charts, term refresh/rebuild and cancellation |
| Assisted Ingestion | `ui/tabs/assisted_ingestion.py` | Portal queue, app-browser collection and saved continuation |

Supporting modules, relative to `packtoworkeu/`:

| Path | Responsibility |
|---|---|
| `main.py`, `paths.py`, `i18n.py` | Startup/smoke checks, runtime paths and localization |
| `application/scan_coordinator.py` | Worker lifecycle, pause/stop signals and scan start |
| `application/scan_scope.py` | Frozen target rows, saved campaign plans and remaining targets |
| `application/scan_progress.py` | Separate portal/JD work accounting |
| `application/seed_manager.py` | Bundled/user company-list handling |
| `scanning/pipeline.py` | ATS then Career orchestration, live/final ingestion and summaries |
| `scanning/ats/ats_scanner.py` | ATS-provider adapters and captured provider descriptions |
| `scanning/career/career_scanner.py` | Career collection, provider/DOM extraction and detail reads |
| `scanning/detail_state.py` | Shared per-run detail cache, admission, outcomes and budgets |
| `scanning/response_evidence.py`, `scanning/listing_completion.py` | Access/error evidence and listing termination evidence |
| `scanning/jd_support.py` | Shared sponsorship, relocation and Blue Card evidence rules |
| `core/saved_details.py` | Proven-capture validation, refresh policy, observation priority and counters |
| `core/session_details.py`, `core/browser_evidence.py` | Assisted HTTP/rendered primary-detail evidence |
| `core/blocked_portals.py` | Assisted collection, persistence and outcome reporting |
| `core/assisted_workflow.py`, `core/assisted_resume.py` | Continuation planning and exact-scope checkpoints |
| `core/assisted_control.py` | Thread-safe attention, continue, show and save/stop commands |
| `core/job_identity.py`, `core/url_normalizer.py` | Posting identity and safe URL handling |
| `core/persistence.py`, `core/integrity.py` | Upsert, provenance/manual-data preservation and integrity guards |
| `core/support_application.py` | Shared support rules applied to observed text |
| `core/location_country.py`, `core/location_evidence.py`, `core/country_details.py`, `core/place_index.py` | Conservative geographic evidence |
| `core/jd_text.py`, `insights/terms.py`, `insights/queries.py` | Text handling, contextual term extraction and analysis queries |
| `core/verification.py`, `core/verification_service.py` | Availability-check bookkeeping and service |
| `core/maintenance.py`, `core/data_review.py`, `ui/data_review.py` | Explicit preview/backup/audited maintenance |
| `db/database.py`, `db/schema.sql` | SQLite access, initialization and migrations |
| `ui/async_load.py`, `core/db_tasks.py` | Background DB work, cancellation and lifetime management |
| `ui/refresh_options.py` | Shared EN/IT refresh confirmation and result formatting |
| `services/browser_fetcher.py` | HTTP/rendered fetching; browser identity delegated to shared policy |
| `services/browser_policy.py` | Installed Chromium-family discovery, explicit selection, isolated dual-mode validation, consent-gated single full Chromium |
| `services/data_ownership.py` | Stable per-account registry, custom app-file tracking and headless safe purge |
| `ui/browser_setup.py` | Localized setup dialog; probes/downloads run in AsyncLoader, no UI-thread network work |


## Collection architecture

`application/scan_coordinator.py` manages an owned spawned scan process and an
IPC progress receiver. Pause/resume use shared events; Stop terminates the owned
process tree without waiting for blocked network calls or executor shutdown.
`application/scan_process.py` owns process isolation, IPC and interrupted-run status.
Already committed SQLite data and immutable scope plans remain available for Resume. `application/scan_scope.py` records selected source rows,
method and refresh options. `scanning/pipeline.py` orchestrates ATS and Career
phases and imports exported results into SQLite.

ATS adapters live under `packtoworkeu/scanning/ats/`. Career extraction lives
under `packtoworkeu/scanning/career/`, including provider detection, supported
native boards, static HTML and browser-based extraction. Preserve the configured
URL, provider, board, country and scope when dispatching a target.

Listings are revisited to discover postings. A known posting is not a reason to
stop pagination. Completion requires supported publisher totals or a reliable
terminal state; repeated page links and interrupted traversal are incomplete.
A missing posting in a partial listing does not establish expiration.

Static HTML continuation links and redirects are restricted to the current
listing origin. Cross-origin or unverified numbered continuations remain
incomplete rather than being silently treated as a terminal page. Some legitimate
cross-origin boards may therefore need a separately verified adapter or browser
path; this restriction does not rewrite configured seed URLs. It applies to
static continuation, not every request or redirect elsewhere in the app.

### Descriptions and persistence

`scanning/career/published_detail.py` reads supported publisher state (Inertia,
Next.js rich text), explicitly embedded Greenhouse boards and verified provider
redirects. Provider IDs and the actual detail route must agree. Oracle vanity
sites resolve their public API origin from the page's published base element.
No board tenant is inferred from an employer name.

`scanning/career/primary_capture.py` extracts identity-bound primary descriptions.
JobPosting metadata and supported semantic containers must belong to the requested
posting. Ambiguous identity, challenge content and incomplete bodies cannot supply
full-capture proof. Eligible full captures have a 32,000-character bound.

`core/saved_details.py` owns reuse and capture-proof policy. Normal reuse requires
an eligible saved description, matching integrity metadata and capture age under
24 hours by default (configurable via `PACKTOWORKEU_REUSE_TTL_HOURS`, e.g. `168`
for 7 days). Last-seen time does not renew capture freshness. Observed title or
revision changes may require a new read.

`scanning/detail_state.py` holds bounded run-local detail state. Listing cards,
readable text, proven full descriptions and successfully persisted descriptions
are distinct states. `core/job_identity.py` and `core/url_normalizer.py` support
posting matching; `core/persistence.py` preserves provenance and protected manual
data during upsert. `scanning/pipeline.py` performs ingestion: `_ingest_output_csv()` flushes each
500-row batch inside `BEGIN IMMEDIATE ... COMMIT`, rolls back before bounded
retries on SQLite `locked`/`busy` errors, tracks intra-batch duplicates via
`batch_identities`, waits up to 60s for `live.join()`, and reports the first
failure's stage/error in `Final ingestion:`. `db/database.py` aligns
`PRAGMA busy_timeout=30000` with `sqlite3.connect(..., timeout=30.0)`.

### Status model

Portal statuses include `ok`, `partial`, `empty`, `unverified_empty`, `error`
and `cancelled`. `empty` requires positive empty-result evidence; no extracted
rows alone is insufficient. Description statuses include `readable`, `thin`,
`empty`, `failed`, `blocked` and `unattempted`. Availability, listing completeness,
description readability and sponsorship evidence must remain separate.

### Resume, retry and review

Resume continues unfinished tasks from the saved campaign scope. Retry creates
a new scan of eligible incomplete routes. Review displays supported unresolved
description cases without launching collection. User edits to seed files must
not silently change the scope of a resumed campaign. `application/scan_scope.py`
walks the full resume chain (oldest ancestor to child, child overriding parent)
in `retry_plan()` so settled parent targets keep their real outcome instead of
reporting `No scan-log outcome was saved`. Healthy `partial` targets with no
error, 100% readable observed JDs, and only `listing completeness unverified`
are excluded from Retry via `_unverified_only_complete_jds()` while remaining
`partial` in `scan_log` for closure safety.

## Browser and Assisted Ingestion

`services/browser_policy.py` discovers Chromium-family installations and stores
an explicit selection. Validation uses isolated temporary profiles. Personal
profiles, cookies and extensions are not imported. An app-managed Chromium
download requires user consent; browser binaries are not bundled.

`core/blocked_portals.py` coordinates Assisted collection.
`core/assisted_workflow.py` and `core/assisted_resume.py` own continuation plans;
`core/assisted_control.py` carries attention and cancellation commands.
Browser/database work belongs to the worker thread, not GUI callbacks.

Human-verification steps are user-controlled. Cloudflare and similar challenges
are not automatically solved or bypassed. Where supported, Workable tries its
official API routes and one ordinary browser pass; this can allow a normal
JavaScript verification to finish, but does not solve a human challenge. A
confirmed interstitial records an access limitation, not an empty board; a bare
HTTP 403/429 is not sufficient to call it a confirmed Cloudflare challenge. An
unresolved gate leaves the posting/listing blocked or partial and its unread
description Unknown. Other eligible hosts can continue. Opening a site
externally does not transfer browser clearance. `unverified_empty` is not
evidence that a portal has no vacancies. Maintain exact portal and posting scope
in saved checkpoints; do not create retry loops for a persistent wall.

## Evidence, geography and Insights

Support classifications are Yes/No/Unknown observations, not legal eligibility
or a guarantee of sponsorship. Missing or blocked text is not a negative verdict.
Country inference uses posting evidence; company headquarters and search filters
do not by themselves establish the posting country.

`ui/role_skills.py` provides the role-scoped skills panel; `insights/role_skills.py`
matches titles and analyzes descriptions. Matching supports role terms, wildcards
and bounded regular expressions. Counts are per eligible posting; percentages
use analyzed descriptions. Verified text is the default, with optional eligible
legacy inclusion. Identical description digests can share extraction work without
merging posting counts.

Other Insights extraction and queries live in `insights/terms.py` and
`insights/queries.py`. Term refresh/rebuild is cancellable and separate from scan
upsert. Keep chart populations, selected subsets and text coverage distinct.

## Localization and UI concurrency

Static UI strings use `_()` and explicit English/Italian entries in `i18n.py`.
Retranslation preserves values, selections and worker state. Employer descriptions
and user-entered text are not automatically translated.

Use `ui/async_load.py` and `core/db_tasks.py` for background database work.
Cancellation and widget lifetime checks belong at asynchronous boundaries.
Do not perform network collection or heavyweight analysis on the GUI thread.

## Source catalog

Bundled source CSVs live in `packtoworkeu/data/seeds/`. Their fields include
`name`, `careers_url`, `provider`, `board_slug`, `source_type`, `target_country`,
`scope_policy`, `industry`, `sponsorship_history`, `english_friendly`,
`remote_score` and `notes`.

Preserve URL query strings and country/scope distinctions. Different aliases
are not grounds to merge distinct configurations. User seed copies are editable
through Data Management; bundled files are application resources.

## Packaging

- `PacktoWorkEU.spec`: shared PyInstaller application specification.
- `build_exe.ps1` and `installer.iss`: Windows build and per-user installer.
- `build_deb.sh`: Debian-family packaging.
- `build_rpm.sh`: RPM-family packaging.
- `build_hooks/`: collection hooks for packaged dependencies.
- `MANIFEST.in`: source-distribution resources.

Install build tooling with `python -m pip install -e ".[dev]"`. Build on the
target operating system using the corresponding script. Package application
resources, icons, SQL and dependency metadata. Do not include mutable user data,
scan output, personal browser profiles or browser binaries in the distribution.

`services/data_ownership.py` tracks application-owned files for explicit removal.
Uninstall and cleanup operations must respect custom paths and unrelated files.
Back up user data before maintenance or replacement of an installed application.

## Runtime integrity during packaging

`build_hooks/runtime_contract.py` generates `data/runtime_modules.json` from the
current source tree. It records first-party source hashes and scanner import
contracts, including imports inside detail-reading functions. The shared
PyInstaller specification regenerates this resource and collects local modules.

All native builders run the source integrity check before freezing. The packaged
`--self-check` also runs an isolated `--self-check-runtime` child process, so
missing scanner modules or exported symbols stop payload validation. Source files
present alongside the package must match the generated manifest. Import checks
use temporary app-data paths and make no portal requests. Optional browser
validation remains separate and uses the explicitly selected browser.

After editing first-party source, regenerate the manifest before running the
standalone integrity command:

```sh
python build_hooks/runtime_contract.py
python -m packtoworkeu.main --self-check-runtime
```

Build from one complete source directory. Do not merge individual runtime files
into a previously frozen application; replace the complete generated payload or
install the newly built native package. User databases and customized seeds are
stored separately and do not need to be removed.

## ATS listing reconciliation

Workday pagination advances offsets by raw page size while counting distinct
posting paths. Duplicate paths are read once. Searches at the publisher's
2,000-result boundary are probed for additional identities. An empty page can
supply a terminal boundary. Duplicate or unidentified observations, repeated
pages, missing counts, interrupted requests and page limits cannot produce a
complete result; a wrapped page containing duplicates is conservatively partial. Already collected pages are retained
after a transport interruption. Workday ATS and Career API traffic shares an in-process cooldown and admission
gate across tenant hosts. By default, one request is in flight and request starts
are spaced by at least 0.5 seconds; `PACKTOWORKEU_WORKDAY_MIN_INTERVAL_SEC`
can set an interval from 0 to 10 seconds, and the existing
`PACKTOWORKEU_HOST_CONCURRENCY` setting can change the gate limit. A long
`Retry-After` is deferred rather than retried early or waited out indefinitely.
This can slow scans and cannot guarantee access. After ATS request-level retries,
the same listing offset is retried up to two times per page, with at most six
cooldown retries per target and progressively longer cooldowns. Each
page retry is one request rather than a fresh burst. If bounded recovery fails,
already collected rows remain partial and the scan log retains the uncovered
total. `PACKTOWORKEU_WORKDAY_MAX_PAGES` bounds listing traversal (default 2,000
pages); description budgets remain separate. Career Workday traversal also
uses this page cap, continues capped searches to an empty terminal page and
reports duplicates, missing identities or an unreconciled census as incomplete.
Career has a separate maximum of two listing cooldown retries per board. For Bol.com's Greenhouse fallback,
transient transport failures on the official sitemap or JSON-LD read may use a
capped delayed recovery probe; HTTP refusals and verification walls do not.

Completion classification splits combined diagnostic records into individual
messages before filtering activity notes. Missing description coverage therefore
remains visible even when preceded by a successful or failed fallback message.

Provider compatibility rules must not cross employer identities. Known mismatched
name/tenant configurations are rejected before adapter collection, without
rewriting configured URLs. An abbreviated provider title can be expanded only
when the provider description explicitly states the corresponding occupation;
the original title remains in `Raw Job Title`.

By default, country metadata does not discard other countries' postings.
`PACKTOWORKEU_SCOPE_FILTER=1` opts into restrictive country filtering; an
`unfiltered` scope label describes the default policy, not a verified country match.

## Scan process lifecycle

The GUI does not execute scanner or browser code in its own process. The scan
subprocess owns browser/driver descendants. Progress and final summaries cross a
one-way pipe; writes are serialized. Unexpected pipe closure becomes an explicit
interrupted/error outcome rather than a permanently running UI. Force-stop uses
the owned POSIX process group or Windows process-tree termination, never unrelated
browser processes. Committed SQLite transactions survive; unwritten in-memory
results are not promised after force-stop. Pause and force-stop are distinct actions.

Host-specific DNS failures and connection timeouts do not establish machine-wide
offline status. Explicit connectivity failures can enter a bounded recovery wait
(default 30 seconds, maximum 120 seconds via `PACKTOWORKEU_ROUTE_WAIT_SEC`).
Recovery does not perform unbounded hostname-resolution calls.

`--self-check-scan-control` validates subprocess startup, pause/resume, forced stop,
descendant termination and preservation of a committed row using temporary data.
The native payload self-check runs this validation in a separate process.

## Recent updates (December 2026)

- **Worker scaling (`scanning/common.py`)**: Manual High-Performance Mode (`turbo`) unlocks `browser = 2` on 4-core hosts with at least `5.5 GiB` available RAM at launch (stays `1` below that threshold).
- **Browser queue waits (`scanning/career/career_scanner.py`)**: Sweep-2 waits with `max_wait_sec=None` no longer expire the `started` per-company execution budget while queued (cancel/Stop polling remains active every 1s). Default `DETAIL_SCAN_TIME_BUDGET_SEC` raised from `900` to `1200` and `MAX_DETAIL_SCAN_TOTAL` raised from `20000` to `45000`.
- **SQLite WAL ingestion (`scanning/pipeline.py`, `db/database.py`)**: Fixed stale-snapshot `database is locked` failures via `BEGIN IMMEDIATE` 500-row batch flushes, rollback-and-retry, intra-batch deduplication, and `PRAGMA busy_timeout=30000`.
- **Resume/Retry accuracy & reuse TTL (`application/scan_scope.py`, `core/saved_details.py`)**: Added resume-chain inheritance in `retry_plan()`, exact `budget_skipped > 0` reporting, exclusion of healthy 100%-readable `listing completeness unverified` targets from Retry, and `PACKTOWORKEU_REUSE_TTL_HOURS` override (default `24`).
- **Italian job-listing seeds (`data/seeds/company_Career_seed.csv`, `tests/test_italian_new_portals.py`)**: Added 11 unique Italian recruitment portals under `# ----- ITALY (48) -----` (503 active rows total; `Adecco(Italy)` kept single/unduplicated). Offline checks run by default; live HTTP/HTML probes require `PACKTOWORKEU_LIVE_TESTS=1`.
