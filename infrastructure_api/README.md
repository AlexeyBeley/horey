




Per package configuration.

File located at the top-most package directory: `git_api_package_config.py`

force: Means the package should be always rebuilt and reinstalled.
Useful when you are working on package integration, and you know there are many changes to be done.
If rebuilt is forced - you do not need to increase the package version.

## Snapshot engine and the OpenSearch AWS provider

- `snapshot_engine/`: the generic engine of the snapshot feature (horey.snapshot_api wires it): storage and retention
  (`storage`), resumable bounded runs with retries, budgets and process-wide request slots (`runtime`), the preflight
  runner (a gate, then parallel lanes; every failure listed: `preflight`), comparisons and health checks (`compare`,
  `health`), findings and reports. It imports only horey.snapshot_contract, h_logger and the standard library.
- `opensearch_aws_snapshot/`: the OpenSearch snapshot provider of an Amazon OpenSearch Service domain (sections domain
  and cloudwatch), reading only through the inspection APIs below: the domain's status and configuration (the access
  policy as statement count, principals, sorted IP allow-list and hashes), health, nodes, upgrades, latest change,
  scheduled actions, compatible versions, packages, latest dry run, and the AWS/ES CloudWatch metrics over fixed
  windows ending at the anchor. Its preflight gate checks the credentials and that the domain is Active with no change
  in progress; its comparisons judge the engine version (expected on an engine upgrade to the target), the
  configuration per key, the access policy, packages, nodes and metric regressions; its health checks report changes
  in progress, upgrade eligibility, failed upgrade checks, dry runs, service software updates and metric problem
  levels. `descriptor` loads without horey.aws_api (offline compare and health).
- The read-only inspection tools and the IAM policy they need: `docs/aws_read_only_inspection_tools.md` and
  `docs/aws_read_only_inspection_policy.json` (regenerated from the AWS_OPERATIONS declarations; the snapshot provider
  needs no other action).
