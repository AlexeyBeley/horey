"""
The OpenSearch AWS snapshot provider: sections domain (1) and cloudwatch (11) of an Amazon OpenSearch Service domain,
read through the inspection APIs of horey.infrastructure_api (horey.snapshot_contract's provider protocols; the
OpenSearch composite of horey.snapshot_api joins it with the REST provider of horey.opensearch_api).

    descriptor  the offline hooks (compare, health, version), no AWS client and no horey.aws_api import
    provider    the live provider: options, preflight checks, manifest keys, capture
    client      the domain's reads with the run's deadline
    capture     the phases domain and cloudwatch
    compare     the areas aws_domain and aws_metrics
    health      the health checks of one snapshot
    findings    the categories, finding settings and report profile
    rules       version-pair rules and metric rules (data)

The package imports nothing here, so importing the descriptor does not load the live provider.
"""
