"""
Command line of the Grafana snapshots: python -m horey.grafana_api.snapshot <command>.

    create   --configuration <file> --label <label> [--baseline <id>] [scope and options]
    resume   --configuration <file> <snapshot id>
    status | health | delete | export | import | list
    compare  <before id> <after id>   exit code 0 PASS, 1 WARN, 2 FAIL, 3 error
    report   <before id> <after id> | <snapshot id>

--configuration is a GrafanaAPIConfigurationPolicy file (.py or .json). --root (or HOREY_GRAFANA_SNAPSHOTS_DIR) chooses
where the snapshots are kept, default the system temporary directory.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from horey.grafana_api.grafana_api import GrafanaAPI
from horey.grafana_api.grafana_api_configuration_policy import GrafanaAPIConfigurationPolicy
from horey.grafana_api.snapshot import GrafanaSnapshotter, SnapshotOptions, snapshot_from_storage
from horey.grafana_api.snapshot_compare import CompareOptions, SnapshotComparator
from horey.grafana_api.snapshot_findings import filter_findings
from horey.grafana_api.snapshot_health import health_check
from horey.grafana_api.snapshot_report import health_report
from horey.grafana_api.snapshot_storage import SnapshotStorage

EXIT_CODES = {"PASS": 0, "WARN": 1, "FAIL": 2}
EXIT_ERROR = 3


def build_parser() -> argparse.ArgumentParser:
    """
    The argument parser.

    :return:
    """

    parser = argparse.ArgumentParser(prog="python -m horey.grafana_api.snapshot", description="Grafana snapshots and upgrade comparisons")
    parser.add_argument("--root", help="snapshot storage directory (default: HOREY_GRAFANA_SNAPSHOTS_DIR or the system temp directory)")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="create a snapshot (runs until complete unless --max-runtime-seconds)")
    create.add_argument("--configuration", required=True, help="GrafanaAPIConfigurationPolicy file")
    create.add_argument("--label", required=True)
    create.add_argument("--baseline", help="the snapshot to replay (the before snapshot)")
    create.add_argument("--dashboard-uid", action="append", dest="dashboard_uids")
    create.add_argument("--folder-uid", action="append", dest="folder_uids")
    create.add_argument("--tag", action="append", dest="tags")
    for flag, dest in (("--no-data", "include_data"), ("--no-alerting", "include_alerting"), ("--no-live-check", "include_live_check"),
                       ("--no-rows", "store_rows")):
        create.add_argument(flag, action="store_false", dest=dest)
    create.add_argument("--anchor", help="ISO 8601 or epoch ms; default: an hour ago, rounded to 5 minutes")
    create.add_argument("--max-runtime-seconds", type=float)
    create.add_argument("--low-impact", action="store_true", help="one request at a time, with a pause")
    create.add_argument("--context", action="append", default=[], help="key=value stored in the manifest, e.g. image_tag=tag-horey")
    resume = commands.add_parser("resume", help="continue an incomplete snapshot")
    resume.add_argument("--configuration", required=True)
    resume.add_argument("snapshot_id")
    resume.add_argument("--max-runtime-seconds", type=float)
    for name in ("status", "delete"):
        commands.add_parser(name).add_argument("snapshot_id")
    listing = commands.add_parser("list")
    listing.add_argument("--label-contains", default="")
    health = commands.add_parser("health")
    health.add_argument("snapshot_id")
    health.add_argument("--target-version")
    health.add_argument("--min-severity", default="minor")
    compare = commands.add_parser("compare", help="exit code 0 PASS, 1 WARN, 2 FAIL, 3 error")
    compare.add_argument("before_id")
    compare.add_argument("after_id")
    compare.add_argument("--min-severity", default="minor")
    compare.add_argument("--json", action="store_true", help="print summary.json instead of the headlines")
    compare.add_argument("--ignore-path", action="append", default=[], dest="ignore_paths")
    compare.add_argument("--suppress", action="append", default=[], dest="suppressions")
    report = commands.add_parser("report", help="print report.md of a comparison (two ids) or of a snapshot's health (one id)")
    report.add_argument("ids", nargs="+")
    export = commands.add_parser("export")
    export.add_argument("snapshot_id")
    export.add_argument("path")
    importing = commands.add_parser("import")
    importing.add_argument("path")
    return parser


def load_api(configuration_file: str) -> tuple[GrafanaAPI, str]:
    """
    A GrafanaAPI from a configuration file.

    :param configuration_file:
    :return: (api, configuration file name)
    """

    configuration = GrafanaAPIConfigurationPolicy()
    configuration.configuration_file_full_path = configuration_file
    configuration.init_from_file()
    return GrafanaAPI(configuration), Path(configuration_file).name


def print_json(value: Any) -> None:
    """
    Print indented JSON.

    :param value:
    :return:
    """

    print(json.dumps(value, indent=1, sort_keys=True, default=str))


def run(arguments: argparse.Namespace) -> int:  # pylint: disable= too-many-return-statements, too-many-branches
    """
    Run a parsed command.

    :param arguments:
    :return: exit code
    """

    storage = SnapshotStorage(arguments.root)
    if arguments.command in ("create", "resume"):
        api, name = load_api(arguments.configuration)
        snapshotter = GrafanaSnapshotter(api, storage, configuration_name=name, progress_callback=lambda done, total: print(f"{done}/{total}", file=sys.stderr))
        if arguments.command == "create":
            values = {key: getattr(arguments, key) for key in ("dashboard_uids", "folder_uids", "tags", "include_data", "include_alerting",
                                                               "include_live_check", "store_rows", "anchor", "max_runtime_seconds")}
            values["context"] = dict(item.split("=", 1) for item in arguments.context if "=" in item)
            options = SnapshotOptions.low_impact(**values) if arguments.low_impact else SnapshotOptions(**values)
            snapshot = snapshotter.create(arguments.label, options, baseline_id=arguments.baseline)
        else:
            snapshot = snapshotter.create("", SnapshotOptions(max_runtime_seconds=arguments.max_runtime_seconds), snapshot_id=arguments.snapshot_id)
        print_json(snapshot.summary())
        return 0 if snapshot.status == "complete" else EXIT_CODES["WARN"]
    if arguments.command == "status":
        print_json(snapshot_from_storage(storage, arguments.snapshot_id).summary())
        return 0
    if arguments.command == "list":
        print_json([item for item in storage.list() if arguments.label_contains.lower() in str(item.get("label") or "").lower()])
        return 0
    if arguments.command == "delete":
        print_json({"deleted": arguments.snapshot_id, "comparisons_deleted": storage.delete(arguments.snapshot_id)})
        return 0
    if arguments.command == "health":
        findings = filter_findings(health_check(storage, arguments.snapshot_id, arguments.target_version), arguments.min_severity)
        print_json([finding.to_compact() for finding in findings])
        return 0
    if arguments.command == "compare":
        comparison = SnapshotComparator(storage).compare(arguments.before_id, arguments.after_id,
                                                         CompareOptions(ignore_paths=arguments.ignore_paths, suppressions=arguments.suppressions))
        if arguments.json:
            print_json(comparison.summary)
        else:
            print(f"{comparison.verdict}: {comparison.paths['report.md']}")
            for line in comparison.summary.get("headlines") or []:
                print(f"- {line}")
        return EXIT_CODES[comparison.verdict]
    if arguments.command == "report":
        if len(arguments.ids) == 2:
            print(storage.read_comparison_file(storage.comparison_id(arguments.ids[0], arguments.ids[1]), "report.md"))
        else:
            print(health_report(storage.load_manifest(arguments.ids[0]), health_check(storage, arguments.ids[0])))
        return 0
    if arguments.command == "export":
        print(storage.export(arguments.snapshot_id, arguments.path))
        return 0
    print(storage.import_snapshot(arguments.path))
    return 0


def main(argv: list[str] | None = None) -> int:
    """
    The command line entry point.

    :param argv:
    :return: exit code: compare 0 PASS, 1 WARN, 2 FAIL; 3 on any error
    """

    arguments = build_parser().parse_args(argv)
    try:
        return run(arguments)
    except Exception as error_inst:  # pylint: disable= broad-exception-caught
        print(f"{type(error_inst).__name__}: {error_inst}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
