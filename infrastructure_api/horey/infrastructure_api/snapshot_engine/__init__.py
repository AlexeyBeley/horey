"""
The generic snapshot engine: storage, resumable runs, findings, reports, compare, health and preflight. Products plug in
through the providers of horey.snapshot_contract; the engine never imports a provider (and never loads aws_api).
"""
