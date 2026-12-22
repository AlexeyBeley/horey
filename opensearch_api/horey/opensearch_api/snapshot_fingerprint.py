"""
Normalizers of the OpenSearch REST snapshot: what a capture keeps of each answer, without the volatile values (node ids
and names, uuids, creation dates, seq_no / primary_term, took, counters that move with traffic), so two captures of an
unchanged cluster are equal; mapping hashes; the rendering of a monitor's search input for an anchored period end.
"""

import copy
import json
import re
from typing import Any

from horey.snapshot_contract.hashing import json_sha256

# Index settings that differ between two copies of an equal index.
VOLATILE_INDEX_SETTINGS = ("index.uuid", "index.creation_date", "index.provided_name", "index.version.upgraded", "index.creation_date_string",
                           "index.resize.source.uuid", "index.resize.source.name", "index.routing.allocation.initial_recovery._id")
MONITOR_VOLATILE_KEYS = ("_version", "_seq_no", "_primary_term", "_index", "_score")
MUSTACHE_PERIOD_REGEX = re.compile(r"\{\{\s*period_(end|start)\s*\}\}")
MONITOR_PERIOD_MS = 300000


def system_index(name: str) -> bool:
    """
    A system or hidden index (".kibana", ".opendistro-...", ".plugins-...", ".opensearch-..."): left out of the per-index
    capture, its contents move by themselves.
    """

    return name.startswith(".")


def cluster_info(info: dict[str, Any]) -> dict[str, Any]:
    """
    GET / without the answering node's name and the tagline.
    """

    version = info.get("version") or {}
    keys = ("number", "distribution", "build_type", "lucene_version", "minimum_wire_compatibility_version", "minimum_index_compatibility_version")
    return {"cluster_name": info.get("cluster_name"), "cluster_uuid": info.get("cluster_uuid"),
            "version": {key: version[key] for key in keys if key in version}}


def cluster_health(health: dict[str, Any]) -> dict[str, Any]:
    """
    _cluster/health?level=indices without the moving numbers (pending task counts stay: they matter).
    """

    keep = ("cluster_name", "status", "number_of_nodes", "number_of_data_nodes", "active_primary_shards", "active_shards", "relocating_shards",
            "initializing_shards", "unassigned_shards", "number_of_pending_tasks")
    ret = {key: health.get(key) for key in keep if key in health}
    ret["indices"] = {name: {"status": index.get("status"), "number_of_shards": index.get("number_of_shards"),
                             "number_of_replicas": index.get("number_of_replicas")}
                      for name, index in sorted((health.get("indices") or {}).items()) if not system_index(name)}
    return ret


def nodes(nodes_document: Any) -> dict[str, Any]:
    """
    The nodes (OpensearchAPI.list_nodes) by name: version, roles, JVM version, plugins; ids left out (a blue/green change
    replaces them). The count per version.
    """

    if not isinstance(nodes_document, list):
        return {"nodes": [], "error": nodes_document}
    rows = [{"name": node.get("name"), "version": node.get("version"), "roles": sorted(node.get("roles") or []), "jvm_version": node.get("jvm_version"),
             "plugins": sorted(f"{plugin.get('name')}:{plugin.get('version')}" for plugin in node.get("plugins") or [])} for node in nodes_document]
    rows.sort(key=lambda row: str(row["name"]))
    versions: dict[str, int] = {}
    for row in rows:
        versions[str(row["version"])] = versions.get(str(row["version"]), 0) + 1
    return {"count": len(rows), "versions": versions, "nodes": rows}


def plugins(rows: Any) -> dict[str, Any]:
    """
    _cat/plugins rows as {component: {"versions": [...], "nodes": count}}.
    """

    ret: dict[str, Any] = {}
    for row in rows if isinstance(rows, list) else []:
        entry = ret.setdefault(str(row.get("component")), {"versions": set(), "nodes": 0})
        entry["versions"].add(str(row.get("version")))
        entry["nodes"] += 1
    return {name: {"versions": sorted(entry["versions"]), "nodes": entry["nodes"]} for name, entry in sorted(ret.items())}


def shards(rows: Any) -> dict[str, Any]:
    """
    _cat/shards rows as counts per state and the unassigned shards (no node names).
    """

    counts: dict[str, int] = {}
    unassigned = []
    for row in rows if isinstance(rows, list) else []:
        if system_index(str(row.get("index"))):
            continue
        state = str(row.get("state"))
        counts[state] = counts.get(state, 0) + 1
        if state == "UNASSIGNED":
            unassigned.append({"index": row.get("index"), "shard": row.get("shard"), "prirep": row.get("prirep")})
    return {"counts": dict(sorted(counts.items())), "unassigned": sorted(unassigned, key=lambda row: (str(row["index"]), str(row["shard"]), str(row["prirep"])))}


def nodes_stats(stats: dict[str, Any]) -> dict[str, Any]:
    """
    _nodes/stats by node name: heap use, disk, thread pool queues and rejections, tripped breakers.
    """

    ret = {}
    for node in (stats.get("nodes") or {}).values():
        pools = node.get("thread_pool") or {}
        disk = (node.get("fs") or {}).get("total") or {}
        ret[str(node.get("name"))] = {"heap_used_percent": ((node.get("jvm") or {}).get("mem") or {}).get("heap_used_percent"),
                                      "disk_available_in_bytes": disk.get("available_in_bytes"), "disk_total_in_bytes": disk.get("total_in_bytes"),
                                      "thread_pool": {name: {"queue": (pools.get(name) or {}).get("queue"), "rejected": (pools.get(name) or {}).get("rejected")}
                                                      for name in ("search", "write") if name in pools},
                                      "breakers_tripped": sum(int((breaker or {}).get("tripped") or 0) for breaker in (node.get("breakers") or {}).values())}
    return dict(sorted(ret.items()))


def index_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """
    An index's flat settings without the volatile ones.
    """

    return {key: value for key, value in sorted(settings.items()) if key not in VOLATILE_INDEX_SETTINGS}


def mapping_hash(mapping: Any) -> str:
    """
    The sha256 of a mapping's canonical JSON.
    """

    return json_sha256(mapping)


def field_types(mapping: Any, prefix: str = "") -> dict[str, str]:
    """
    The fields of a mapping and their types, sub-fields included ("message.keyword": "keyword").
    """

    ret: dict[str, str] = {}
    properties = (mapping or {}).get("properties") if isinstance(mapping, dict) else None
    for name, field in sorted((properties or {}).items()):
        path = f"{prefix}{name}"
        if not isinstance(field, dict):
            continue
        ret[path] = str(field.get("type") or ("object" if "properties" in field else "?"))
        for sub_name, sub_field in sorted((field.get("fields") or {}).items()):
            ret[f"{path}.{sub_name}"] = str((sub_field or {}).get("type"))
        ret.update(field_types(field, f"{path}."))
    return ret


def monitor(definition: dict[str, Any]) -> dict[str, Any]:
    """
    A monitor's definition without the search hit's bookkeeping (last_update_time stays: it shows an edit).
    """

    return {key: copy.deepcopy(value) for key, value in sorted(definition.items()) if key not in MONITOR_VOLATILE_KEYS}


def render_period(value: Any, period_end_ms: int, period_ms: int = MONITOR_PERIOD_MS) -> Any:
    """
    A monitor's search input with {{period_end}} / {{period_start}} replaced by the anchored epoch milliseconds.
    """

    def replace(match: re.Match[str]) -> str:
        return str(period_end_ms if match.group(1) == "end" else period_end_ms - period_ms)

    return json.loads(MUSTACHE_PERIOD_REGEX.sub(replace, json.dumps(value)))


def dry_run(result: dict[str, Any]) -> dict[str, Any]:
    """
    A monitor dry run without took and shard bookkeeping: error, period, per input the total hits and aggregations, per
    trigger whether it triggered and its error.
    """

    inputs = []
    for item in ((result.get("input_results") or {}).get("results") or []):
        hits = (item.get("hits") or {}).get("total") if isinstance(item, dict) else None
        inputs.append({"total": hits.get("value") if isinstance(hits, dict) else hits, "aggregations": item.get("aggregations") if isinstance(item, dict) else None,
                       "timed_out": item.get("timed_out") if isinstance(item, dict) else None,
                       "shards_failed": ((item.get("_shards") or {}).get("failed")) if isinstance(item, dict) else None})
    triggers = {trigger_id: {"name": trigger.get("name"), "triggered": trigger.get("triggered"), "error": trigger.get("error")}
                for trigger_id, trigger in sorted((result.get("trigger_results") or {}).items())}
    return {"error": result.get("error"), "input_error": (result.get("input_results") or {}).get("error"), "period_start": result.get("period_start"),
            "period_end": result.get("period_end"), "inputs": inputs, "triggers": triggers}
