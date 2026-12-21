# horey.snapshot_api

Snapshots of a product before and after an upgrade, compared to find regressions. The wiring layer of the snapshot
feature: the product registry, the OpenSearch composite, the target configuration schema, the MCP tools and the CLI.

The generic logic is `horey.infrastructure_api.snapshot_engine`, the product logic lives in the providers behind
`horey.snapshot_contract` (see its README, section "Contract").
