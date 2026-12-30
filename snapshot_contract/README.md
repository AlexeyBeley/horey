# horey.snapshot_contract

The contract between the snapshot engine and the products it snapshots: protocols, value types, pure helpers and test
fakes. Standard library only, no stateful logic (threads, storage and clocks belong to the engine).

Packages around it:

| package | role |
|---|---|
| `horey.snapshot_contract` | this package: what an engine and a provider agree on |
| `horey.infrastructure_api.snapshot_engine` | the generic engine: storage, resumable runs, findings, reports, compare, health, preflight |
| `horey.grafana_api`, `horey.opensearch_api`, `horey.infrastructure_api` | providers: product logic behind the contract |
| `horey.snapshot_api` | wiring: product registry, the OpenSearch composite, target configuration, MCP tools, CLI |

A provider imports only this package (and its own package): never the engine, never `horey.snapshot_api`. The engine
calls the provider's hooks with context objects it implements.

## Contract

`CONTRACT_VERSION = "1.0.0"`. The contract evolves additively; `horey.snapshot_api` refuses a provider whose
`contract_version` has another major version.

### Modules

| module | content |
|---|---|
| `hashing` | `canonical_json`, `sha256_text`, `json_sha256`, `short_hash` |
| `sanitize` | what a snapshot writes never holds a secret or an email address: `sanitize`, `sanitize_text`, `sanitize_url`, `sanitize_message`, `drop_secret_keys`, `mask_email`, `mask_identity`, `secret_fingerprint`; masking of volatile values before texts are compared: `mask_volatile`, `DEFAULT_MASK_PATTERNS`, `MaskProfile` |
| `timeutil` | `utc_now`, `parse_time`, `parse_iso`, `to_iso`, `to_unix_seconds`, `to_unix_milliseconds`, `to_query_time`, `check_time_range`, `to_milliseconds`, `from_milliseconds`, `compute_anchor` |
| `output` | tool output shaping: `truncate`, `truncate_strings`, `redact_text`, `redact_message`, `redact_output`, `fit_to_size`, `fit_dict`, `output_size`, `check_limit`, `page`, `MAX_OUTPUT_CHARACTERS` |
| `model` | value types and constants (below) |
| `diff` | `values_equal`, `json_diff`, `changes_message`: JSON comparison for the compare areas |
| `versions` | `parse_version`, `version_satisfies` (requirements like ">=10.4.0 <12.0.0") |
| `paths` | `safe_name`, `check_relative_path` |
| `findings` | the finding model (`Finding`: ids, serialization under the product's names) and `FindingCatalog` (a finding of a product's category: conditions, title, next steps), `short_text`, `plural`, `occurrence_locations` |
| `protocols` | the provider and context protocols (below) |
| `testing` | `FakeSnapshotView`, `FakeCaptureContext`, `FakeCompareContext`, `FakeHealthContext`, `ProviderConformanceTests` |

### Value types (`model`)

| name | fields / meaning |
|---|---|
| `SEVERITIES` | `critical`, `major`, `minor`, `info` |
| `CLASSIFICATIONS` | `regression`, `unknown`, `environment_change`, `expected_upgrade_change`, `pre_existing`, `improvement`, `current_state`; `PROBLEM_CLASSIFICATIONS` = regression, unknown |
| `StorageSettings` | `product` (storage directory and product name), `environment_variable` (the root override), `version_block`, `version_field` (where the manifest keeps the product version: list and summary key `<version_block>_version`), `default_directory` (default `<system temp>/horey_mcp/<product>/snapshots`), `retention_limit` (3), `server_label` (messages, e.g. "Grafana server"), `tool_names` (the tool names storage messages point to) |
| `FindingCategory` | `severity`, `classification`, `title` (format template), `hint`, `next_steps` (templates; a step is offered only when all its fields are known), `conditions` ((name, severity or None, classification or None), applied in order), `data` (a data finding: the panel/data classification rules apply) |
| `FindingSettings` | `location_keys` (kept in a location), `location_id_keys` (identify a finding: they and the masked message make its id), `url_key` / `urls_key` (the serialized names of `Finding.url(s)`, e.g. `grafana_url(s)`), `display_fields(location) -> dict` (extra title fields), `location_sort_key(location) -> tuple` (order after severity and classification) |
| `ReportProfile` | `title` (product name in report titles), `upgrade_risk_categories`, `headline(finding) -> str or None` (per category sentences), `always_headline_categories`, `comparison_sides(summary) -> list[str]`, `health_header(manifest) -> list[str]`, `link_text`, `occurrence_keys` |
| `Identity` | `server_key` (what retention, locks and "one incomplete snapshot" group by), `server_host`, `server_url` (link base, no credentials) |
| `Phase` | `name`, `run(ctx) -> bool` (True: finished, False: the budget stopped it) |
| `Area` | `name`, `run(ctx) -> None` |
| `PreflightCheck` | `id` (stable), `area`, `lane` (`gate`, `rest`, `aws`, `local`, ...), `title`, `run(ctx) -> PreflightResult`, `required` (True), `stage` (`gate` or `lanes`), `permission` (what it needs), `fix` (one sentence) |
| `PreflightResult` | `outcome` (`passed`, `failed`, `not_available`, `warning`), `message`, `status_code`, `request`, `data`, `duration_ms` |
| `SnapshotOptionsBase` | generic options: anchor, anchor_lag_minutes, anchor_granularity_minutes, concurrency, request_timeout_seconds, request_delay_seconds, max_runtime_seconds, max_total_seconds, retry_attempts, retry_max_seconds, context; `validate`, `to_dict`, `from_dict` |
| `CompareOptionsBase` | tolerance_relative, tolerance_absolute, mask, mask_patterns, ignore_paths, suppressions, severity_overrides; `validate(category_ids)`, `to_dict` |
| `SnapshotError` | a snapshot can not be created or continued; raised by a phase it fails the snapshot |
| `BudgetStop` | the call's time budget does not allow an item: it stays pending for the next call |

### Provider protocols (`protocols`)

`SnapshotProviderDescriptor` - static, no client; enough for everything offline (compare, health, list, get, delete):

| member | meaning |
|---|---|
| `name` | product name, e.g. `grafana_api`, `opensearch` |
| `contract_version` | the `CONTRACT_VERSION` it was written against |
| `format_version` | the snapshot format; another major version is refused by compare |
| `tool_label`, `tool_version_key` | the package that writes the snapshots and the manifest key of its version (messages, "different versions" warning) |
| `storage_settings`, `finding_settings`, `categories`, `report_profile` | the value types above |
| `local_preflight` | use the engine's full preflight: the local lane (storage, incomplete snapshot, retention preview, baseline, options, clock skew) and preflight.json in the snapshot |
| `make_compare_options(**raw) -> CompareOptionsBase` | typed compare options from tool or CLI arguments |
| `compare_areas(ctx) -> Sequence[Area]` | the areas of one comparison, in order |
| `compare_summary(view) -> dict` | the product keys of a side in a comparison's inputs |
| `health_checks(ctx) -> None` | the problems one snapshot shows and the upgrade risks, through `ctx.add` |
| `version_of(manifest) -> tuple or None` | the product version a snapshot was taken of |

`SnapshotProvider(SnapshotProviderDescriptor)` - live, bound to a configured client:

| member | meaning |
|---|---|
| `make_options(**raw) -> SnapshotOptionsBase` | typed options from tool / CLI arguments or a manifest |
| `error_classifier() -> ErrorClassifier` | `is_budget_stop`, `is_retryable`, `describe` (structured, sanitized error), `unwrap` |
| `identity() -> Identity` | the server the provider captures |
| `configure_client(timeout, deadline, clock, budget) -> client` | a client for one run or preflight: its own timeout, the run's deadline (monotonic seconds), clock and budget |
| `preflight_checks(options) -> Sequence[PreflightCheck]` | every access check, run before anything is written |
| `preflight_record(report) -> dict` | what the manifest keeps of the preflight (default: the report) |
| `manifest_fields(options, baseline, preflight) -> dict` | the product keys of a new manifest |
| `capture_phases(ctx) -> Sequence[Phase]` | the capture, in order; each phase skips what is done (resumable) |
| `capture_progress(ctx) -> None` | before every manifest save: progress per item type (and other provider keys) |
| `finish_capture(ctx) -> None` | after the last phase: counts, errors, final files |

### Context protocols (implemented by the engine, faked in `testing`)

`CaptureContext` - one create call:

| member | Grafana use today (snapshot.py at 255e28e0) |
|---|---|
| `snapshot_id`, `manifest`, `baseline`, `options`, `anchor_ms`, `clock`, `client`, `timeout`, `budget` | `_SnapshotRun.__init__` 675-702 |
| `attempt(key, function) -> (result, info)` | `attempt` 728-768: retries by the provider's classifier, attempts carried across calls |
| `run_jobs(jobs) -> bool` | `run_jobs` 791-821: at most `concurrency` at once, no new job once the budget says so |
| `slots(keys, ceiling)` | `datasource_slots` 771-789: process-wide keyed slots, acquired in key order |
| `can_start()`, `abandoned`, `abandon_error()` | 706-717, 969-977 |
| `write`, `write_text`, `write_gzip`, `read`, `has`, `list_files`, `read_baseline` | 863-905 (`write` sanitizes) |
| `file_item(path, kind, produce) -> bool` | 907-931 |
| `item_done(kind, error)`, `guarded(path, kind, job)`, `internal_error(error)` | 842-861, 933-967 |
| `save()` | 1025-1039 |

`CompareContext` - one comparison: `options`, `before` and `after` (`SnapshotView`), `both_have(path)`, `mask(text)`,
`new_finding(category, location, conditions, **fields)`, `add(finding)`, `findings`, `warnings`, `partial`,
`baseline_matches`, `evidence(before_path, after_path, pointer)`, `state` (a dict shared by the areas of the run).

`HealthContext` - one health check: `view`, `target_version`, `new_finding(...)`, `add(finding)`.

`SnapshotView`: `id`, `manifest`, `read(path, default)`, `files(directory)`.

### Grafana hooks and where their code is today

| hook | grafana_api code at 255e28e0 |
|---|---|
| `storage_settings` | snapshot_storage.py 34-35 (`DEFAULT_ROOT`, `ROOT_ENVIRONMENT_VARIABLE`), 441-453 (`grafana` version block) |
| `categories` | snapshot_findings.py 62-224 (`CATEGORIES`), 26-40 (next step templates), 225 (`DATA_CATEGORIES` -> `data`) |
| `finding_settings` | snapshot_findings.py 18-22 (location keys), 232-239 and 393-398 (display), 424-437 (sort key), 285-300 (`grafana_url(s)`) |
| `report_profile` | snapshot_report.py 13 (upgrade risks), 58-99 (headlines), 185-187 and 218-221 (headers) |
| `error_classifier` | snapshot.py 351-383 (`error_info`), 745-768 (budget stop, retryable) |
| `identity` | snapshot.py 319-336, 406 |
| `configure_client` | snapshot.py 418-435, 687-696 |
| `preflight_checks` | snapshot.py 437-518 (one gate check keeping today's sequential messages) |
| `manifest_fields` | snapshot.py 558-593 |
| `capture_phases` | snapshot.py 993-996 and the phases 1080-2045 |
| `capture_progress` | snapshot.py 1041-1076 |
| `finish_capture` | snapshot.py 2057-2058, 2069-2166 |
| `compare_areas`, `compare_summary` | snapshot_compare.py 328-341, 424-437, and the 25 compare_* methods |
| `health_checks` | snapshot_health.py 293-301 and the producers 305-599 |
| `version_of` | snapshot.py 307-316 |

### OpenSearch against the same hooks

Two providers and a composite:

- REST provider (`horey.opensearch_api`): sections 2 cluster, 3 indices, 4 ISM and jobs, 5 alerting, 6 security, 7
  Dashboards saved objects, 8 data fingerprints, 9 live check, 10 backups.
- AWS provider (`horey.infrastructure_api`): sections 1 domain and 11 CloudWatch.
- Composite (`horey.snapshot_api`): `name = "opensearch"`, delegates every hook.

| hook | composite behavior |
|---|---|
| `capture_phases` | the AWS phases (domain, CloudWatch) then the REST phases; section names (the first path part of the files) are disjoint, checked when the composite is built |
| `preflight_checks` | gate: the composite's cross-provider checks (endpoint belongs to the configured domain and region, engine version equals the REST version, no domain change in progress) plus each provider's gate checks; lanes: the REST lane (at most 2 requests in flight) and the AWS lane run in parallel with the engine's local lane |
| `compare_areas` | the AWS areas, the REST areas, then the composite's reclassification area (REST findings explained by the AWS upgrade history become `expected_upgrade_change`) |
| `health_checks` | both providers |
| `capture_progress`, `finish_capture` | both providers, in phase order |

Per-item cursors: a phase that walks items (indices, monitors, tenants, days) writes one file per item and skips the
items whose file exists; the order of items is fixed by the list stored in the manifest on the first call (as Grafana's
dashboard plan), so a resumed call continues exactly where the last one stopped. A phase may keep its own cursor in
`ctx.manifest["plan"][<section>]`.

Load: the REST provider holds `ctx.slots([<endpoint key>], 2)` around every request: the slots are process wide, so two
runs against one endpoint never exceed 2 requests in flight together.

### Decisions

1. Exceptions a provider raises (`SnapshotError`, `BudgetStop`) live in the contract; the engine subclasses them
   (`PreflightError(SnapshotError)`).
2. The engine never names a product: titles, keys and tool names come from the descriptor's settings.
3. A Grafana manifest keeps its keys: the product is implied by the storage (one storage per product); new products add
   `product` themselves through `manifest_fields`.
4. Grafana keeps its preflight messages: its `preflight_checks` is one gate check; a single failed check is reported with
   its message as is, several are listed.
5. Cross-provider reclassification is a composite area that runs after the providers' areas and changes their findings
   in `ctx.findings` before they are grouped.
6. The finding model and the catalog are pure value logic and live in the contract (not the engine): the providers
   create and adjust findings in their areas, and the contract's fakes make exactly the findings the engine makes,
   without a second implementation. The engine groups, orders, counts, judges and filters them.
7. `ProviderConformanceTests` (in `testing`), for every provider: the descriptor members exist and have the right
   types; every category has a severity of `SEVERITIES` and a classification of `CLASSIFICATIONS`; every next step and
   title template formats with the display fields; `make_options()` validates and round-trips through `to_dict` /
   `from_dict`; the phases have unique names; `capture_progress` and `finish_capture` run on an empty
   `FakeCaptureContext`; `compare_areas` on two empty views adds no finding; `health_checks` on an empty view runs;
   `contract_version` has the contract's major version.
