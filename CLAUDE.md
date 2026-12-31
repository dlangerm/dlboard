# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

DLBoard — a free, self-hosted ML experiment-tracking server.
It's a Dash/Dash-Mantine web app for browsing ML training runs, plus a `pytorch_lightning`-compatible logger client that ships metrics/hyperparams/artifacts to it over a REST API.
Published as two PyPI distributions from one source tree -- `dlboard-client` (the client; Python >=3.10) and `dlboard` (the Dash app; Python >=3.12) -- see "Packaging" under Architecture.

## Commands

Run everything through `uv`, from the repo root (deps pinned in `uv.lock`).
This repo's own `pyproject.toml` is a virtual uv workspace root with no package of its own -- `uv sync`/`uv run` default to every member (`client/`, `server/`) without needing `--all-packages`, so the commands below need no extra flags.
Never run raw python commands, if a python command doesn't work through `uv` ask for further instructions.
Never use python to edit files, just use your normal mechanisms to do so.

```bash
uv run --env-file .env dlboard serve local     # start the dlboard server (this is how the user runs the app)
uv run pytest                       # run the full test suite
uv run pytest dlboard/serve/_backend/tests/sql_store_test.py  # run a single test file
uv run pytest dlboard/serve/_backend/tests/sql_store_test.py::test_name  # run a single test
uv run pytest --cov                 # run with coverage (see pyproject.toml for config)
uv run pytest -m browser            # run only the browser/e2e tests
uv run pytest -m browser --shard=2/3  # only the 2nd of 3 shards split by recorded duration, as CI runs them (`=`, not a space)
uv run pytest -m "not browser"      # run everything except the browser/e2e tests
uv run pytest -m postgres           # run the store suites against a real Postgres (needs Docker; testcontainers)
uv run pytest -m s3                 # run the S3 artifact store against a real S3 endpoint (needs Docker; testcontainers)
uv run pytest -m "not browser and not postgres and not s3"  # everything that needs neither a browser nor Docker
uv run pytest --screenshots=check   # re-render the docs screenshots and fail if docs/images is stale
uv run pytest --screenshots=update  # rewrite docs/images (dlboard serves its own font, so a local render matches CI's -- commit it)
uv run pytest dlboard/tests/browser_types_test.py  # write types/models.d.ts again from the models a script reads (fails once when stale -- commit it)
uv run pytest --record-durations    # re-measure test-durations.json and drop deleted tests (run the full suite, then commit it)
uv run pytest path/to/new_test.py --record-durations  # add just new tests' durations; durations_test.py fails until every test has one
uv run ruff check                   # lint
uv run ruff format                  # format
uv run pyrefly check              # type check (strict mode)
uv run prek run --all-files         # run pre-commit hooks manually
uv run prek run tsc --all-files     # type-check every browser-side script (tsconfig.json, strict)
```

Tests live next to the code they test, not in one top-level directory: a `tests/` subfolder sits beside every source directory that has tests (e.g. `dlboard/plugins/charts/tests/table_chart_test.py` next to `dlboard/plugins/charts/table_chart.py`).
A test that exercises multiple files across directories (an integration/end-to-end test, not a unit test that merely needs some object as fixture data) lives in the `tests/` dir of those files' lowest common parent directory instead — e.g. a test spanning `serve/_pages/` and `plugins/charts/` belongs in `dlboard/tests/` (see `chart_render_isolation_test.py`).
Shared fixtures (`store`, `experiment_id`, the `props`/`find_props` Dash-component helpers) live in `dlboard/conftest.py` at the package root, which pytest's conftest discovery makes visible to every nested `tests/` dir automatically.

`dlboard/serve/_pages/` is the one place this needs a tweak: Dash's `pages_folder` scanner walks it looking for `register_page`-calling modules, and prunes any `_`-prefixed file or directory from that walk (see "Page layout" below).
A plain `_pages/tests/` would *not* be pruned, so page-implementation tests live in `_pages/_tests/` instead — underscore-prefixed for the same reason every other implementation module under `_pages/` is.
`_pages/_experiment/`'s own tests need no such adjustment; `_experiment/` itself is already underscore-prefixed, so `_pages/_experiment/tests/` is pruned before the scanner ever looks inside it.

Ruff lint config lives in `pyproject.toml`; `**/tests/*` gets relaxed rules (docstrings, private-member access, etc).
Pyrefly checks `dlboard/` (tests included, since they now live under it) with the strict error set in `[tool.pyrefly.errors]`.

A plugin that needs its own browser-side JS or CSS (a clientside callback helper, a functions-as-props formatter for dash-mantine-components) keeps that file next to its own module and serves/registers it itself from `plug()` — via `dlboard.serve.serve_asset(app, AssetKind.SCRIPT, path.name, path.read_bytes())`, which serves it from that app only, under a content-hashed URL the browser caches forever.
Never drop it in a shared `assets/` folder or use the global `dash.hooks.route`/`hooks.script` registry: both leak across every `Dash` app built in the same process, not just the one that owns the file, and a shared assets folder would tie a plugin's JS to the main app package instead of the plugin.
A hint over an element is `dlboard.serve.tooltip(target, label=...)` (or `**hint_attributes(label)` on a plain `html` element, or `element.dataset.dlHint` in a script), shown by the page's one floating hint (`serve/hint.js`): never a `dmc.Tooltip`, which slows every update of the page it is on (#878, refused by `forbid-strings`), nor a native `title`.

Every `dlboard/**/*.js` and `*.css` file, and `types/browser.d.ts`, is linted/formatted by Biome (`biome.json`), wired into `prek`/pre-commit via the `biome-check` hook.
It runs in an isolated Node environment pre-commit provisions itself, so no system Node/npm is required.
Every script is also type-checked, by the `tsc` hook (`tsconfig.json`, strict): its JSDoc says what each of its arguments is, and `types/browser.d.ts` says what is on `window` (Dash's `dash_clientside`, `dlUrl`, ...).
What a script reads from the server is typed in `types/models.d.ts`, generated from the pydantic model that sends it by `dlboard/tests/browser_types_test.py` (a model a script reads is listed there in `SENT`; a `UrlState` bound into one, in `URL_PARAMS`), so a renamed field fails `tsc`.
That test rewrites the file when it is stale and fails: commit what it wrote.
The script's unit test still builds its input from the model (`PinCell(...).model_dump(mode="json")`).
A script that puts something on `window` for others declares it in `browser.d.ts`.
These files target whatever JS the installed Dash/browser runtime supports, not a specific Node version — keep that in mind before accepting an autofix/suggestion that assumes newer syntax.
A script changes the page's address only through `window.dlUrl` (`serve/url.js`, served on every page before any other script): `write` to mirror a page's state into it (its Python reader, a `UrlState`, reads it back), `go` to go somewhere as an in-app link does; never `history` itself (the `address-through-url-js` hook refuses it).
A script finds the element an event is on through `window.dlDom.closest` (`serve/dom.js`, served on every page like `url.js`), not an `instanceof Element` check of its own.
What a clientside callback's script needs that Python owns is bound into it (`ClientsideScript.bind`): a `UrlState`'s query param names, from its `url_params`, so the script never spells one.
The script still names the reader's fields (`params.search`), so a renamed field is caught by the `url_sync` round-trip test, not by the binding.
A script's behavior is unit-tested in a blank page, with no app or server behind it: the `script_page` fixture (`dlboard/conftest.py`) calls a `ClientsideScript` as Dash would, and is fast enough for a Hypothesis property (a URL a script writes is the state its Python reader reads back, `_pages/_tests/url_sync_test.py`).
Every script has such a test, whose module names it in its docstring (in backticks): `dlboard/tests/scripts_tested_test.py` fails a script no test beside or above it names.
Keep an app-driven browser test for what needs the app: the callback wiring, a layout, a round trip through the server.

A failed, cancelled or unfinished CI run on `main` is an incident (the `latest`/`beta` images are a promise that they hold main's head): when asked about one, follow "When main is red" in `CONTRIBUTING.md`, starting with whether the run is really `main`'s (a `pull_request` run of an already merged PR is not).

## Architecture

### Packaging: two distributions, one source tree

Everything still lives under one `dlboard/` directory, as one git repo -- but it's published as two separate PyPI distributions, built from different subsets of that same tree:

- **`client/`** -- the `dlboard-client` distribution: `dlboard/__init__.py`, `dlboard/_identity.py`, `dlboard/_batching.py`, `dlboard/_mp_context.py`, `dlboard/_wire.py`, `dlboard/client/`, and `dlboard/models/`.
  Python >=3.10, and intentionally light -- pydantic, numpy, pendulum, requests, and the like.
  `pytorch_lightning` (needed only by `dlboard.client.dlboard_logger`) is the `[lightning]` extra, not a base dependency, so a client install never needs torch unless it actually wants the Lightning adapter.
- **`server/`** -- the `dlboard` distribution: `dlboard/serve/`, `dlboard/plugins/` (every plugin *except* `dlboard/client/artifacts/`, which is client-owned), `dlboard/_cli.py`, and `dlboard/scripts/`.
  Python >=3.12, depends on `dlboard-client` for the shared models, and is where dash/granian/sqlalchemy/pandas actually live -- a client install never needs any of them.

Each side's `pyproject.toml` lives in its own directory (`client/pyproject.toml`, `server/pyproject.toml`) and pulls its files from `../dlboard/...` via a `hatch_build.py` build hook (plain `[tool.hatch.build] include`/`exclude` can't reach outside its own project directory, and `force-include` -- the one mechanism that can -- ignores `exclude` entirely, so each hook walks its own subset of the tree and builds the `force_include` mapping itself, skipping every `tests`/`_tests` directory on the way).
Neither side ships `dlboard/__init__.py` *and* claims to own the whole package: only `client/`'s wheel has it, so `dlboard`'s wheel is an implicit namespace package (PEP 420) that layers its `dlboard/serve`, `dlboard/plugins`, etc. on top of the client's `dlboard/` when both are installed together -- verified by building both wheels and installing them into a clean venv, not just by inspecting the config.

This repo's own root `pyproject.toml` is a **virtual workspace root**: no `[project]` table of its own, just `[tool.uv.workspace] members = ["client", "server"]` plus the shared dev tooling config (`[tool.ruff]`, `[tool.pyrefly]`, `[tool.pytest.ini_options]`, `[dependency-groups] dev`, ...).
A virtual root is what makes bare `uv run`/`uv sync` default to every workspace member instead of just one -- give it a real `[project]` table and those commands go back to defaulting to that one package alone.

A change to the client/server boundary itself (moving a file between `dlboard/client/` and `dlboard/serve/`, say) means updating whichever `hatch_build.py`'s include/exclude logic notices it -- both are driven by path, not an explicit file list, so most changes within an existing top-level directory need no change there at all.

### Plugin system

Genuinely swappable functionality — storage, auth, chart types, themes, backend routes — is composed at startup as a flat list of plugins passed into `dlboard.serve.app.app(plugins)`.
Each plugin is any module implementing `PluginProtocol` (`dlboard/models/_plugin.py`): a `plug(cls, app: Dash) -> None` classmethod that registers itself with the Dash app (adds routes, sets the data store, registers a chart renderer, etc).

A logged artifact's *kind* (`dlboard/client/artifacts/`: `Image`, `Link`) isn't part of this list -- there's nothing server-side to register.
Each is a plain client-side value type structurally matching `AnyArtifact` (`dlboard/models/_artifact.py`): the client builds one and calls its own `to_artifact()` to turn it into bytes/a ref the generic upload path sends, and the server never imports the concrete class at all.
Lives under `client/`, not `plugins/`, so a client install never needs the server stack just to construct one.

`dlboard/plugins/__init__.py` defines the bundles used for a local deployment:

- `LOCAL_STORAGE` = `[sqlite, filesystem, artifact_purge_worker, trash_retention, lost_runs, retention]` — the metadata DB, artifact blob storage, the background tasks that purge what an admin asks to and delete the blobs purges orphan, and the one that empties the Trash of what has been in it `DLBOARD_TRASH_RETENTION_DAYS` (see "Background tasks"), and `retention` (`plugins/retention/`), which holds projects to the retention rule their owners set: it keeps its rules and status as scoped settings, adds its section to the project page, and deletes through the generic `get_runs`/`delete_runs`
- `BUILTIN_CHARTS` = image_series, file_list, line_chart, bar_chart, table_chart, histogram, series_band, plotly_chart, console, scatter, parallel_coordinates, run_context, git_diff
- `LOCAL_DEPLOYMENT` = all of the above, used by `dlboard serve local`
- `POSTGRES_STORAGE` = `[postgres, filesystem, artifact_purge_worker, trash_retention, lost_runs, retention]` — for a shared deployment, composed into a `dlboard serve custom --plugins` list; configured by `DLBOARD_POSTGRES_*` env vars (`PostgresSettings`)
- `POSTGRES_S3_STORAGE` = `[postgres, s3, artifact_purge_worker, trash_retention, lost_runs, retention]` — same, but artifacts go to any S3-protocol object store (AWS, MinIO, VAST, ...) instead of local disk; configured by `DLBOARD_S3_*` env vars (`S3Settings`).
  `filesystem` and `s3` are both just a `BlobBackend` (`plugins/data_stores/_blob_store.py`) plugged into the shared `BlobArtifactStore` -- see `docs/plugins/storage.md` for the pattern and `S3Settings`'s full env var list.
- `LOCAL_AUTH` = `[anonymous]` (no sign-in, access control off); `PASSWORD_AUTH` = `[password]` -- swap it in for a deployment where people sign in (needs `DLBOARD_SECRET_KEY`; see `docs/plugins/auth.md`); `TRUSTED_HEADER_AUTH` = `[trusted_header]` -- a proxy that signs people in names them in headers, believed from `DLBOARD_TRUSTED_HEADER_PROXIES` alone

New functionality (a new chart type, storage backend, or artifact kind) is added by writing a new plugin module and including it in the list passed to `app()`, not by editing the core app.
The core app should expose minimal `Store` hooks for these plugins to use, but any opinionated design choices should rest with them.

Page layout is deliberately **not** part of this plugin surface.
The built-in pages (home, project, admin, experiment, account) are opinionated, non-optional dlboard behavior — nobody swaps out the experiment page's tab+accordion layout the way they might swap sqlite for postgres.
They live under `dlboard/serve/_pages/` and are wired unconditionally by `dlboard.serve.app.app()` itself, never listed in `dlboard/plugins/__init__.py` and never something a `dlboard serve custom --plugins ...` deployment can omit or override.
Only chart *types* remain plugin-owned within a page — a chart's actual rendering is always reached polymorphically through `ChartTypeRegistry` (`dlboard/models/_view.py`) via `ChartInstance.render()`, never a direct import of a specific chart plugin's render function (auto-suggestion logic is a narrow exception: it references concrete chart classes to decide what to suggest, not to render).

One more exception: a plugin may add a tab to a project's page or a line under an experiment's header (`register_project_tab`, `register_experiment_section`, `serve/_pages/_page_sections.py`), for a project setting of its own.
Such a setting is plugin-owned JSON under the plugin's key (`DataStore.put_scoped_setting`), whose `SettingRule` (`register_setting`) says who may read it and write each scope, and may check a value first (a cap only an admin may pass): `AuthorizingDataStore` enforces it, so the plugin never authorizes by hand, and a key with no rule is the system's alone.
A feature that needs policy over what was logged (which runs to delete, say) builds it on these and the generic reads (`get_runs`'s `created_before`/`oldest_first`/`include_kept`, `kept_runs`, `trashed_before`) in its plugin, not in `SQLStoreBase`.

### Data flow: client → server

1. `dlboard.client.run.Run` (started by `dlboard.client.run.init`, from any training loop) creates an experiment/run via `BasicDlboardAPI` (`dlboard/client/_rest_api.py`) and spawns two daemon subprocesses, one for metrics and one for artifacts (`_start_worker`, each running `dlboard._batching.ship_batches`), that batch and flush them from multiprocessing queues to the REST backend on an interval, so training isn't blocked on network I/O.
   `dlboard.client.dlboard_logger.DLBoardLogger` is the `pytorch_lightning.loggers.Logger` adapter over a `Run`, adding only what is Lightning's (rank-zero decorators, `finalize`'s statuses, checkpoints); anything a run does for every training loop belongs in `run.py`, which must never import Lightning.
2. `dlboard/plugins/backend/basic_rest_backend.py` (server side) exposes the REST API that ingests these batches.
3. Server-side storage is split into a `DataStore` (structured metadata: projects, experiments, runs, metrics, hparams) and an `ArtifactStore` (blob storage), both defined as generic protocols in `dlboard/models/_data_store.py`.
   `SQLStoreBase` (`dlboard/serve/_backend/_sql_store_base.py`) implements the `DataStore` contract on SQLAlchemy Core (not the ORM): `_sql.py` generates each table from its pydantic model, and every query is a Core expression, so SQLAlchemy owns everything dialect-specific (types, identity columns, quoting, bind style).
   A concrete store only hands `SQLStoreBase` an `Engine` and implements `_insert_ignoring_conflicts`; `plugins/data_stores/sqlite.py` is the reference one, and `filesystem.py` supplies artifact blob storage on disk.
   Schema changes go through Alembic (`dlboard/serve/_backend/migrations/`): `build_metadata()` in `_sql_store_base.py` is the one place the full schema is assembled from the pydantic models, used both to build a concrete store's live tables and, with `schema=None`, as `migrations/env.py`'s `target_metadata` for autogenerating future revisions.
   Every store runs `alembic upgrade head` at construction (`_schema_upgrade.run_migrations`), in the same transaction as any Postgres-only schema-creation step (`_prepare_schema`).
   Released versions exist, so migrations follow expand/contract (`docs/compatibility.md`): additive and data-preserving, a destructive step only lands one minor release after the code stopped using it, and a released migration is never edited.

   A read that summarizes what was logged (which keys, where each run ended up, a mean per run) must not cost more because more was logged.
   The per-step tables (metrics, histograms, artifacts) are indexed by their access path, `(experiment_id, key, run_id, step)`, so a read seeks into one experiment instead of scanning every experiment's rows -- an index that leads with anything else is one Postgres can only read whole.
   A read that describes the *shape* of what was logged (which keys, whether each has one step per run, a series' latest value) asks the index for endpoints: `_distinct_keys` hops from key to key and `min`/`max`/`ORDER BY    ... LIMIT 1` probe each series, rather than counting or `DISTINCT`-ing rows.
   A read that reduces (a mean per run) reduces in SQL, as `fetch_histograms` does, not by fetching a history to reduce in pandas.
   `query_plans_test.py` fails a read that can only scan, and `read_scaling_test.py` one that reads more because more was logged; add yours to them.
   A chart that draws a series reads it, and that is allowed to grow with what was logged: don't trade a common case for a worst one (thinning a history in the database made a typical line chart slower), and tell people how to log less in `docs/client.md` instead.
   The per-step tables' indexes are budgeted: each is written on every logged step, so `per_step_indexes_test.py` pins them, and a PR that changes the set measures ingest before and after.

### Server-side app (Dash)

`dlboard/serve/app.py` builds a Mantine `AppShell` (header, collapsible navbar, page container) and wires global callbacks: breadcrumbs, navbar collapse/expand (persisted to `localStorage` via `dcc.Store`), and navbar content (lists a project's experiments).
Actual routed pages live under `dlboard/serve/_pages/` and use Dash's `use_pages` file-based routing, split into two halves per page: a flat, non-underscore-prefixed file (`home.py`, `project.py`, `admin.py`, `experiment.py`, `account.py`) that Dash's `pages_folder` scanner picks up — it calls `dash.register_page(...)` and defines `layout()` — plus an underscore-prefixed sibling (or, for experiment, a whole underscore-prefixed package: `_experiment/`) holding the actual implementation (callbacks, a `register(app)` entry point, everything else).
The underscore prefix isn't cosmetic: Dash's scanner prunes any `_`-prefixed file or directory from its walk, so that's what keeps the implementation invisible to it while still being an ordinary Python import for `app.py` and the routed file to use.
Unlike a real plugin's `plug(app)`, these `register(app)` functions aren't called through Dash's own `plugins=` constructor kwarg — `app.py` imports the page modules directly and calls `register(_app)` on each itself, right after `Dash(...)` construction, since they aren't `PluginProtocol` and were never meant to be swappable.

Callbacks that need storage reach it via `dlboard/serve/_backend/_data_store.py`: `get_data_store()` / `get_artifact_store()` return per-request authorizing wrappers (`_authorization.py`) around the store a storage plugin set on the app, bound to the user the request gate (`_auth.py`) authenticated -- every route, callback included, is behind that gate.
Never authorize by hand in a page or handler, and never reach for `get_system_data_store()` from request code: it bypasses authorization, and is only for work no user is behind (background workers, the gate itself, the password provider's credential checks).
A new `DataStore` method needs an explicit rule in `AuthorizingDataStore` -- `authorization_test.py` fails without one.
Constants for Dash component IDs live in `dlboard/serve/_constants.py`.
Constants should only be added for globally-accessed values, not for per-plugin items that won't be used in other contexts.

### Background tasks

Custodial work (purges, blob deletion) runs in one custodian process per server, never in a web worker (`dlboard/serve/_custodian/`).
Granian's master starts it before its workers (`on_startup`), stops it after them, reaps and restarts it when it exits, and replaces it when its shared-memory heartbeat goes stale; it dies with the master (`PR_SET_PDEATHSIG`), and so does every web worker (`_wsgi.py`).
A plugin never starts a thread or process for background work: it registers a `Task` in `plug()` (`register_task`), which every process registers and only the custodian runs.
A task is `SINGLETON` (one at a time across every server, under a lease of three beats renewed every beat) or `SHARED` (each custodian claims its own batch of `WorkItem`s, `SKIP LOCKED` on Postgres).
Work goes in a batch at a time inside `ctx.batch()` (duty-cycle pacing), checks `ctx.should_stop()` between batches, and reports its backlog (`ctx.report`).
A plugin that acts on every run's end asks for a work item per end (`register_run_end_work`), which the store queues in the transaction that records the end; never a cursor over `done_at` or `ended_at`, whose order is not the order ends commit in.
The database holds the truth (`TaskState`, `Custodian`, `WorkItem`, through the `TaskStore` protocol, separate from `DataStore`); a request reads it through `get_task_store()` and queues only kinds a plugin lets it (`register_work_kind`, with the scope it needs).
Tests never start a custodian: they call a task's `run_once` with a `TaskContext`, or a `Supervisor` directly (`dlboard/serve/_custodian/tests/`); `custodian_process_test.py` drives the real process.

The custodian is for work nobody waits on.
Ingest is not that: metrics are written in the request, and an upload is journaled to disk (`_upload_journal.py`) and handed to its web worker's own blob writer (`_blob_store.py`), which retries it, while the worker restarts a dead writer and takes over what a dead worker left (an `flock` per upload says who holds it).
A custodian task would add a database row and a poll to every upload, pace it to yield the database, run it on a host that may not hold the staged file, and let a slow object store restart the custodian.
Keep ingest out of it.

### Telemetry

Operational metrics and OTLP logs are opt-in (`DLBOARD_TELEMETRY_*`, the `otel` extra) and live in `dlboard/serve/telemetry/`.
Instrumented code only ever touches the facade in its `__init__.py`: define a `Counter`/`UpDownCounter`/`Histogram` at module level (free, import-safe, and a single pid comparison per call while telemetry is off) and call `.add()`/`.record()` with a frozen-dataclass `Attributes` of enum-valued labels (each named by an `AttributeKey`).
A level (a queue's depth, connections in use) is an `ObservedGauge`, read each time metrics are collected from what the process says holds it (`.observe(read)`), never an `UpDownCounter` counted up and down: a process that dies between the two leaves that count wrong for good.
Telemetry must never impact what it measures: instruments swallow their own failures, and counts are taken as a handler consumes its data (`Tally`), never by materialising or re-reading it.
Never import `opentelemetry` at runtime outside `telemetry/_sdk.py` (and tests): a local deployment must not load it, and `client_import_isolation_test.py` enforces that.
The SDK objects are built lazily, once per *process* (`_PerProcess`), because Granian forks its workers while the blob writer is spawned -- so never build a meter provider in a process that goes on to fork, and don't cache SDK objects in module globals.
`/metrics` adds up every process through snapshot files; see `_prometheus.py` and `docs/telemetry.md`.
A new instrument needs a row in `docs/telemetry.md` and a panel in `docs/grafana/dlboard.json` (or an entry in `NOT_CHARTED` saying why not): `telemetry/tests/dashboard_test.py` fails without them.

Traces (`DLBOARD_TELEMETRY_TRACES`) are the same discipline, in `dlboard/_telemetry/` -- shared with the client, so Python 3.10 and OpenTelemetry API from the client `otel` extra's floor (1.16) only, enforced by `tools/check_client_tracing.py` in CI.
`traces.py` is the facade (`span`, `carrier`, `flush`, ...) and, with `_sdk.py`, the only code that may import `opentelemetry` there (plus `serve/telemetry/_sdk.py` and `serve/telemetry/_instrument.py`).
The client never patches a library or installs a global provider -- it is the user's process -- and makes its HTTP spans by hand in `BasicDlboardAPI._send`; the server, which dlboard owns, instruments Flask per app and everything else through the `opentelemetry_instrumentor` entry points (`serve/telemetry/_instrument.py`).
No instrumentation covers a `multiprocessing` queue, so a `Carrier` rides in the queued item (`_blob_store.py`) and the consumer continues it with `span(..., parent=carrier)`.
Never record a bound value, a header or a local variable on a span (engines set `hide_parameters=True` for that reason).
A dlboard-only process (the server, its writer) calls `own_process()` first, which makes its tracer join the process's OpenTelemetry -- a platform's provider if there is one, else it becomes the global one; a training process never does.
Read-only accessors (`carrier`, `trace_ids`, `flush`) use `TRACES.peek()`, never `get()`, so a log line cannot build a tracer before the process has said what it is.

### Models

`dlboard/models/` holds the Pydantic data models shared between client and server (`Experiment`, `Run`, `Project`, `HyperParams`, `LoggedMetrics`, `Artifact`, chart/view models like `Page`/`ChartType`).
Most have a `New*` variant (e.g. `NewExperiment`, `NewRun`) for creation payloads versus the persisted/read model.
An id that is easily passed for another has a type of its own (`ExperimentId`, `ProjectId`, `RunId`, `UserId`, `ViewId`; `_ids.py`): a model gives it, and one that comes from elsewhere (a path, an address) is given it where it arrives, never passed on as an `int`.

### Charts

Charts are plugins under `dlboard/plugins/charts/`.
Chart rendering plugins register how a `Page`/`ChartType` gets turned into a Dash component; `_chart_autogen.py` under `serve/_pages/_experiment/` auto-generates default charts for an experiment's logged metrics.

### One-way doors

Resist changing the database schema and the store APIs (`DataStore`, `ArtifactStore`, `TaskStore`): a released change to either is hard to undo.
Build a new chart, view or metric on the data models and store methods that are there.
Change them only where doing without would be unusable, in performance or for the person using it; imperfect is not unusable, and a new feature is probably not special enough.

### Changes and stacks

A stack of PRs is made of single-commit PRs, each modified in place: amend its commit and restack the ones above it, rather than adding fixup commits.
[Charcoal](https://github.com/danerwilliams/charcoal) (`ch create`, `ch modify`, `ch restack`) works this way.

When asked to change something that is also done elsewhere in the codebase, never silently move on from the other places.
Ask whether to change them too or, in the middle of a long-running task, open an issue about them.

### Code Style

Always prefer strong-types, enums, literals, classes, protocols, etc. Never use stringly-typed interfaces, they are brittle and hard to maintain.
A tuple of more than four members is a `NamedTuple`, whose fields say what each one is, a callback's return included (Dash takes it as the tuple it is); the `long-tuples` hook refuses any other.
Rely on static analysis wherever possible, specifically ensuring codepaths can only execute deterministically (use `match` in place of multiple `if/elif` where appropritate, leave off the default case so the static analyzer can catch failures).
Prefer end to end tests that assert behavior, not implementation.
Don't make man-in-the-middle functions that only exist to call other functions, prefer logical breakdowns of functional units that do actual work.

Pytest should always use functional-style tests, never class-based tests.
Use parametrized tests instead of multiple test files.
Where a contract fits in a sentence (a round trip, an invariant, agreement with a brute-force answer), state it as a Hypothesis property rather than a table of cases, drawing from small alphabets and ranges so the edges come up; keep a table where it is the clearer statement (one example per validation rule, or every member of a real set).
A store property makes an experiment of its own per example (the fixture's store is shared, so it suppresses `HealthCheck.function_scoped_fixture`) and caps `max_examples`.
An edge case Hypothesis finds is fixed, then kept with `@example(...)`; see "When Hypothesis finds an edge case" in `CONTRIBUTING.md`.
Keep test files short, orthogonal, and specific, the test should never be harder to maintain than the target module.

Always keep in mind this code is meant to be read and maintained by humans, lines of code and complexity really matter.
Exploded interfaces and extra functions that serve only to break up blocks of code but not to separate logic are hard to parse and reason about.
Wherever possible, fold large blocks or repeated logic into compartmentalized units that can easily be reused.

Whenever you finish an instruction, make sure to at least run `uv run ruff check` and `uv run ruff format` as well as `uv run pyrefly check` to ensure code quality is maintained before review.

Markdown (the docs, the CHANGELOG, this file) is written one sentence per line, a bold lead sentence included; Vale's `Dlboard.OneSentencePerLine` (`.vale/styles/`) fails a line on which one sentence ends and another starts.

Always rely on pydantic validation instead of performing your own, use `pendulum` instead of `datetime` and use `pydantic_settings` for environment variables.

What a Dash callback receives from the browser is validated where it arrives, never read through a `TypedDict` or a cast `dict`: a payload dlboard's own code sends (a `set_props` drop request, a store's data) is a frozen pydantic model with `extra="forbid"`, and the callback's first line is its `model_validate`.
A pattern-matched id is a `TriggeredId` subclass, read with `require_triggered_id(Model)`.
A third-party component's event (ag-grid's `cellClicked`) carries keys dlboard does not read, so its model ignores extras rather than forbidding them.

A callback that would take more arguments than ruff's `max-args` groups them in a `CallbackStates` (`serve/_pages/_dash_helpers.py`): each field is `Annotated` with the `State` (or `Input`) it is read from, the decorator lists `Model.states()`, and the callback validates the one dict Dash hands back (as keyword arguments, `**states`, when the grouping is all it reads).
Not `# noqa: PLR0913` on a callback.
