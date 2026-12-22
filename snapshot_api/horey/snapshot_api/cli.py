"""
Command line of horey.snapshot_api: python -m horey.snapshot_api.cli <command>.

    preflight --product <product> [--target <file>]          exit code 0 passed, 1 failed
    create    --product <product> [--target <file>] --label <label> [--baseline <id>] [product options]
    resume    <snapshot id> [--max-runtime-seconds <s>]
    status | delete <snapshot id>
    list      [--label-contains <text>] [--product <product>]
    health    <snapshot id> [--target-version <v>] [--min-severity <s>]
    compare   <before id> <after id> [--json]               exit code 0 PASS, 1 WARN, 2 FAIL, 3 error
    report    <before id> <after id> | <snapshot id>
    export    <snapshot id> <path> | import <path> --product <product>

--configurations is the directory with the target configurations (snapshot_api_configuration*.json) and the provider
configuration files they name (default: the current directory). --root keeps every product's snapshots in one directory
(default: each product's environment variable, else the system temporary directory). --product is needed only when two
products hold an id.
"""

import argparse
import json
import sys
from typing import Any

from horey.infrastructure_api.snapshot_engine import operations
from horey.infrastructure_api.snapshot_engine.findings import filter_findings
from horey.infrastructure_api.snapshot_engine.report import health_report
from horey.infrastructure_api.snapshot_engine.runtime import Snapshotter

from horey.snapshot_api.api import SnapshotApi
from horey.snapshot_api.config import TargetResolver
from horey.snapshot_api.products import ProductRegistry

EXIT_CODES = {"PASS": 0, "WARN": 1, "FAIL": 2}
EXIT_ERROR = 3


def build_parser(products: ProductRegistry) -> argparse.ArgumentParser:
    """
    The argument parser; every product adds its create options.

    :param products:
    :return:
    """

    parser = argparse.ArgumentParser(prog="python -m horey.snapshot_api.cli", description="Product snapshots and upgrade comparisons")
    parser.add_argument("--root", help="one snapshot storage directory for every product")
    parser.add_argument("--configurations", default=".", help="the directory of the target and provider configuration files")
    commands = parser.add_subparsers(dest="command", required=True)
    add_create_commands(commands, products)
    add_read_commands(commands, products)
    return parser


def add_create_commands(commands: Any, products: ProductRegistry) -> None:
    """
    preflight, create (with every product's options), resume.

    :param commands:
    :param products:
    :return:
    """

    preflight = commands.add_parser("preflight", help="the access checks of a create, nothing written")
    preflight.add_argument("--product", required=True, choices=products.names)
    preflight.add_argument("--target", help="a target configuration file name, default: the product's only one")
    create = commands.add_parser("create", help="create a snapshot (runs until complete unless --max-runtime-seconds)")
    create.add_argument("--product", required=True, choices=products.names)
    create.add_argument("--target", help="a target configuration file name, default: the product's only one")
    create.add_argument("--label", required=True)
    create.add_argument("--baseline", help="the snapshot to replay (the before snapshot)")
    create.add_argument("--anchor", help="ISO 8601 or epoch ms; default: an hour ago, rounded to 5 minutes")
    create.add_argument("--max-runtime-seconds", type=float)
    create.add_argument("--context", action="append", default=[], help="key=value stored in the manifest, e.g. image_tag=tag-horey")
    for name in products.names:
        try:
            product = products.product(name)
        except Exception:  # pylint: disable= broad-exception-caught
            continue
        if hasattr(product, "cli_arguments"):
            product.cli_arguments(create)
        if hasattr(product, "cli_preflight_arguments"):
            product.cli_preflight_arguments(preflight)
    resume = commands.add_parser("resume", help="continue an incomplete snapshot")
    resume.add_argument("snapshot_id")
    resume.add_argument("--target")
    resume.add_argument("--max-runtime-seconds", type=float)
    resume.add_argument("--product", default="")


def add_read_commands(commands: Any, products: ProductRegistry) -> None:
    """
    status, delete, list, health, compare, report, export, import.

    :param commands:
    :param products:
    :return:
    """

    for name in ("status", "delete"):
        command = commands.add_parser(name)
        command.add_argument("snapshot_id")
        command.add_argument("--product", default="")
    listing = commands.add_parser("list")
    listing.add_argument("--label-contains", default="")
    listing.add_argument("--product", default="")
    health = commands.add_parser("health")
    health.add_argument("snapshot_id")
    health.add_argument("--target-version")
    health.add_argument("--min-severity", default="minor")
    health.add_argument("--product", default="")
    compare = commands.add_parser("compare", help="exit code 0 PASS, 1 WARN, 2 FAIL, 3 error")
    compare.add_argument("before_id")
    compare.add_argument("after_id")
    compare.add_argument("--min-severity", default="minor")
    compare.add_argument("--json", action="store_true", help="print summary.json instead of the headlines")
    compare.add_argument("--ignore-path", action="append", default=[], dest="ignore_paths")
    compare.add_argument("--suppress", action="append", default=[], dest="suppressions")
    compare.add_argument("--target", help="the target whose suppressions apply")
    compare.add_argument("--product", default="")
    report = commands.add_parser("report", help="print report.md of a comparison (two ids) or of a snapshot's health (one id)")
    report.add_argument("ids", nargs="+")
    report.add_argument("--product", default="")
    export = commands.add_parser("export")
    export.add_argument("snapshot_id")
    export.add_argument("path")
    export.add_argument("--product", default="")
    importing = commands.add_parser("import")
    importing.add_argument("path")
    importing.add_argument("--product", required=True, choices=products.names)


def print_json(value: Any) -> None:
    """
    Print indented JSON.

    :param value:
    :return:
    """

    print(json.dumps(value, indent=1, sort_keys=True, default=str))


def progress(done: int, total: int) -> None:
    """
    The progress of a create, on stderr.

    :param done:
    :param total:
    :return:
    """

    print(f"{done}/{total}", file=sys.stderr)


def create_values(arguments: argparse.Namespace, product: Any) -> dict[str, Any]:
    """
    The options of a create: the generic ones and the product's.

    :param arguments:
    :param product:
    :return:
    """

    values = {"anchor": arguments.anchor, "max_runtime_seconds": arguments.max_runtime_seconds,
              "context": dict(item.split("=", 1) for item in arguments.context if "=" in item)}
    if hasattr(product, "cli_options"):
        values.update(product.cli_options(arguments))
    return values


def list_snapshots(api: SnapshotApi, label_contains: str, product: str) -> list[dict[str, Any]]:
    """
    Every product's snapshot summaries, oldest first, each with its product.

    :param api:
    :param label_contains:
    :param product:
    :return:
    """

    listing = []
    for found, manifest in sorted(api.manifests(product), key=lambda pair: api.storage(pair[0]).age_key(pair[1])):
        item = next(item for item in api.storage(found).list() if item["snapshot_id"] == manifest.get("snapshot_id"))
        if label_contains.lower() in str(item.get("label") or "").lower():
            listing.append({**item, "product": found.name})
    return listing


def run(arguments: argparse.Namespace, api: SnapshotApi) -> int:  # pylint: disable= too-many-return-statements, too-many-branches
    """
    Run a parsed command.

    :param arguments:
    :param api:
    :return: exit code
    """

    if arguments.command == "preflight":
        product = api.products.get(arguments.product)
        if hasattr(product, "preflight"):
            report, _ = product.preflight(api, product.cli_options(arguments) if hasattr(product, "cli_options") else {}, "", arguments.target)
        else:
            provider, name = api.provider(api.target(arguments.target, product.name))
            report = Snapshotter(provider, api.storage(product), configuration_name=name).check_preflight(provider.make_options())
        print_json(report.to_dict())
        return 0 if report.status == "passed" else 1
    if arguments.command in ("create", "resume"):
        if arguments.command == "create":
            product = api.products.get(arguments.product)
            snapshot, _, _ = product.create(api, arguments.label, create_values(arguments, product), arguments.baseline or "", "", arguments.target,
                                            progress_callback=progress)
        else:
            product, _ = api.locate(arguments.snapshot_id, arguments.product)
            snapshot, _, _ = product.create(api, "", {"max_runtime_seconds": arguments.max_runtime_seconds}, "", arguments.snapshot_id, arguments.target,
                                            progress_callback=progress)
        print_json(snapshot.summary())
        return 0 if snapshot.status == "complete" else EXIT_CODES["WARN"]
    if arguments.command == "list":
        print_json(list_snapshots(api, arguments.label_contains, arguments.product))
        return 0
    if arguments.command == "import":
        print(operations.import_snapshot(api.storage(api.products.get(arguments.product)), arguments.path))
        return 0
    ids = arguments.ids if arguments.command == "report" else [arguments.before_id, arguments.after_id] if arguments.command == "compare" else [arguments.snapshot_id]
    product, storage = api.locate(ids[0], arguments.product)
    if arguments.command == "status":
        snapshot, _ = operations.status(storage, arguments.snapshot_id)
        print_json(snapshot.summary())
        return 0
    if arguments.command == "delete":
        print_json({"deleted": arguments.snapshot_id, "comparisons_deleted": storage.delete(arguments.snapshot_id)})
        return 0
    if arguments.command == "health":
        findings = filter_findings(operations.health(storage, product.descriptor, arguments.snapshot_id, arguments.target_version), arguments.min_severity)
        print_json([finding.to_compact() for finding in findings])
        return 0
    if arguments.command == "compare":
        options = product.compare_options(api.target(arguments.target, product.name) if arguments.target else None)
        options.ignore_paths = list(arguments.ignore_paths)
        options.suppressions = list(options.suppressions) + list(arguments.suppressions)
        comparison = operations.compare(storage, product.descriptor, arguments.before_id, arguments.after_id, options)
        if arguments.json:
            print_json(comparison.summary)
        else:
            print(f"{comparison.verdict}: {comparison.paths['report.md']}")
            for line in comparison.summary.get("headlines") or []:
                print(f"- {line}")
        return EXIT_CODES[comparison.verdict]
    if arguments.command == "report":
        if len(ids) == 2:
            print(storage.read_comparison_file(storage.comparison_id(ids[0], ids[1]), "report.md"))
        else:
            print(health_report(storage.load_manifest(ids[0]), operations.health(storage, product.descriptor, ids[0]), product.descriptor.report_profile))
        return 0
    print(operations.export(storage, arguments.snapshot_id, arguments.path))
    return 0


def main(argv: list[str] | None = None, products: ProductRegistry | None = None) -> int:
    """
    The command line entry point.

    :param argv:
    :param products: default ProductRegistry() (tests pass their own)
    :return: exit code: compare 0 PASS, 1 WARN, 2 FAIL; preflight 0 / 1; 3 on any error
    """

    products = products or ProductRegistry()
    arguments = build_parser(products).parse_args(argv)
    api = SnapshotApi(products, TargetResolver.from_directory(arguments.configurations, products.names), arguments.root)
    try:
        return run(arguments, api)
    except Exception as error_inst:  # pylint: disable= broad-exception-caught
        print(f"{type(error_inst).__name__}: {error_inst}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
