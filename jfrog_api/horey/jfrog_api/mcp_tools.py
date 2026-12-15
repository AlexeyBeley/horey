"""
MCP tools of horey.jfrog_api. Loaded by horey.mcp, see mcp/README.md.

Docker images are addressed by repo_key (the Artifactory Docker repository key) and image (the path inside
it): registry-horey.horey.com/repo-horey/namespace-horey/image-horey:tag-horey is repo_key "repo-horey",
image "namespace-horey/image-horey", tag "tag-horey". parse_image_reference splits a full reference.
Images are inspected over the API, without pulling them or a Docker daemon.
"""

import base64
import json
import re
from typing import TYPE_CHECKING, Any

from horey.jfrog_api import pgp_keys
from horey.jfrog_api.jfrog_api import JFrogAPI
from horey.jfrog_api.jfrog_api_configuration_policy import JFrogAPIConfigurationPolicy

if TYPE_CHECKING:
    from horey.mcp.mcp_tools_registry import MCPToolsRegistry

STORAGE_INFO_FIELDS = ["repo", "path", "created", "createdBy", "lastModified", "modifiedBy", "lastUpdated",
                       "size", "mimeType", "checksums", "downloadUri", "uri"]


def _storage_info(info: dict[str, Any]) -> dict[str, Any]:
    ret = {field: info.get(field) for field in STORAGE_INFO_FIELDS if field in info}
    if "children" in info:
        ret["children"] = [{"uri": child.get("uri"), "folder": child.get("folder")} for child in info["children"]]
    stats = info.get("stats")
    if stats is not None:
        ret["stats"] = {"download_count": stats.get("downloadCount"),
                        "last_downloaded": JFrogAPI.epoch_ms_to_iso(stats.get("lastDownloaded")),
                        "last_downloaded_by": stats.get("lastDownloadedBy"),
                        "remote_download_count": stats.get("remoteDownloadCount"),
                        "remote_last_downloaded": JFrogAPI.epoch_ms_to_iso(stats.get("remoteLastDownloaded"))}
    return ret


def _file_result(entry: dict[str, Any], max_text_chars: int, include_binary_base64: bool) -> dict[str, Any]:
    described = JFrogAPI.describe_file_content(entry.get("content"), max_text_chars=max_text_chars)
    ret = {key: value for key, value in entry.items() if key != "content"}
    ret.update({"text": described["text"], "text_truncated": described["text_truncated"],
                "binary": described["binary"], "pgp_keys": described["pgp_keys"], "pgp_error": described["pgp_error"]})
    if described["binary"] and include_binary_base64 and entry.get("content") is not None:
        ret["content_base64"] = base64.b64encode(entry["content"]).decode()
    return ret


def _truncate(value: str | None, max_chars: int) -> str | None:
    if value is None or len(value) <= max_chars:
        return value
    return value[:max_chars] + "...<truncated>"


def register_mcp_tools(registry: "MCPToolsRegistry") -> None:
    """
    Register the tools.

    :param registry: passed in by horey.mcp
    """

    @registry.cached_per_configuration
    def jfrog_api(configuration_name: str | None) -> JFrogAPI:
        return JFrogAPI(registry.get_configuration(JFrogAPIConfigurationPolicy, configuration_name))

    # region instance and repositories

    @registry.tool(read_only=True)
    def ping(repo_key: str | None = None, configuration_name: str | None = None) -> dict[str, Any]:
        """
        Check the connection and the token: Artifactory ping and version, and the Docker registry v2 url scheme.
        With repo_key, also calls the Docker v2 base url of that repository: docker_v2_ok tells whether the
        configured url template (repository path method by default) works. Call it first on a new instance.
        """
        api = jfrog_api(configuration_name)
        ret: dict[str, Any] = {"url": api.configuration.url, "ping": api.ping(),
                               "version": api.get_version().get("version"),
                               "docker_v2_url_template": api.configuration.docker_v2_url_template}
        if repo_key:
            ret["docker_v2_url"] = api.docker_v2_url(repo_key)
            try:
                response = api.docker_get(repo_key, "")
                ret["docker_v2_ok"] = True
                ret["docker_v2_api_version"] = response.headers.get("Docker-Distribution-Api-Version")
            except Exception as error_instance:  # report the failure instead of failing the whole check
                ret["docker_v2_ok"] = False
                ret["docker_v2_error"] = _truncate(str(error_instance), 500)
        return ret

    @registry.tool(read_only=True)
    def list_repositories(package_type: str | None = "docker", repository_type: str | None = None,
                          name_contains: str = "", configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        List the Artifactory repositories visible to the token: key, type (LOCAL, REMOTE, VIRTUAL, FEDERATED),
        package type, url. package_type: e.g. docker (default), None - all.
        repository_type: local, remote, virtual, federated. Optional substring filter on the key.
        """
        repositories = jfrog_api(configuration_name).get_repositories(repository_type=repository_type,
                                                                      package_type=package_type)
        return [{"key": repository.get("key"), "type": repository.get("type"),
                 "package_type": repository.get("packageType"), "url": repository.get("url"),
                 "description": repository.get("description")}
                for repository in repositories if name_contains in (repository.get("key") or "")]

    @registry.tool(read_only=True)
    def parse_image_reference(reference: str) -> dict[str, Any]:
        """
        Split a Docker image reference into registry, repo_key, image, tag and digest, e.g.
        registry-horey.horey.com/repo-horey/namespace-horey/image-horey:tag-horey ->
        repo_key "repo-horey", image "namespace-horey/image-horey", tag "tag-horey".
        Assumes the repository path method (the first path segment is the repository key).
        """
        return JFrogAPI.parse_image_reference(reference)

    # endregion

    # region tags

    @registry.tool(read_only=True)
    def list_docker_tags(repo_key: str, image: str, name_contains: str = "", regex: str = "",
                         max_results: int = 500, configuration_name: str | None = None) -> dict[str, Any]:
        """
        List the tags of a Docker image (registry v2 tags/list, all pages), sorted by name.
        Optional filters: substring, regex (re.search). Tag names do not tell when an image was built
        or re-pushed: see list_docker_tags_by_modified and get_docker_tag_info.
        """
        tags = jfrog_api(configuration_name).get_docker_tags(repo_key, image)
        pattern = re.compile(regex) if regex else None
        matching = sorted(tag for tag in tags if name_contains in tag and (pattern is None or pattern.search(tag)))
        return {"total_tags": len(tags), "matching_tags": len(matching), "truncated": len(matching) > max_results,
                "tags": matching[:max_results]}

    @registry.tool(read_only=True)
    def find_newer_docker_tags(repo_key: str, image: str, tag: str,
                               configuration_name: str | None = None) -> dict[str, Any]:
        """
        Tags of a Docker image shaped like tag (the same text, only the numbers differ) with a higher version,
        highest first. E.g. tag 3.12.12-jammy-horey finds 3.12.13-jammy-horey and 3.13.1-jammy-horey,
        not 3.12.13-noble-horey. Compares numbers, not strings. Includes whether tag itself exists.
        """
        tags = jfrog_api(configuration_name).get_docker_tags(repo_key, image)
        newer = JFrogAPI.find_newer_tags(tags, tag)
        return {"tag": tag, "tag_exists": tag in tags, "pattern": JFrogAPI.tag_version_pattern(tag).pattern,
                "newest": newer[0] if newer else None, "newer_tags": newer}

    @registry.tool(read_only=True)
    def list_docker_tags_by_modified(repo_key: str, image: str, limit: int = 20,
                                     configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        Tags of a Docker image, most recently modified (pushed or re-pushed) first, in one AQL call:
        tag, manifest file, created, modified, updated. repo_key must be a local repository or a remote
        repository cache (e.g. repo-horey-cache): AQL does not search virtual repositories.
        """
        return jfrog_api(configuration_name).get_docker_tags_by_modified(repo_key, image, limit=limit)

    @registry.tool(read_only=True)
    def get_docker_tag_info(repo_key: str, image: str, tag: str, include_stats: bool = True,
                            configuration_name: str | None = None) -> dict[str, Any]:
        """
        When a Docker tag was created and last modified (a tag can be re-pushed with a new image),
        from the storage info of its manifest.json (or list.manifest.json for multi-arch tags),
        with download statistics (last_downloaded, download_count) when include_stats.
        """
        info = jfrog_api(configuration_name).get_docker_tag_storage_info(repo_key, image, tag,
                                                                         include_stats=include_stats)
        ret = _storage_info(info)
        ret["manifest_file"] = info.get("manifest_file")
        return ret

    # endregion

    # region manifests and blobs

    @registry.tool(read_only=True)
    def get_docker_manifest(repo_key: str, image: str, tag: str, platform: str = "linux/amd64",
                            configuration_name: str | None = None) -> dict[str, Any]:
        """
        Manifest of a Docker tag or digest: manifest digest, config blob digest, layer digests and sizes.
        Multi-arch tags (manifest list / OCI index) are resolved to the platform (os/architecture[/variant],
        default linux/amd64): index_digest and platforms describe the list.
        """
        return jfrog_api(configuration_name).get_docker_manifest(repo_key, image, tag, platform=platform)

    @registry.tool(read_only=True)
    def get_docker_blob(repo_key: str, image: str, digest: str, as_json: bool = True, max_chars: int = 50000,
                        configuration_name: str | None = None) -> dict[str, Any]:
        """
        Read a blob by digest, e.g. the config blob (get_docker_manifest config_digest): JSON with the
        build history, env, labels and creation time. as_json: parse it; otherwise the first max_chars bytes
        as text (or base64 if binary). Not for layers: use list_blob_tar_entries / read_blob_tar_file.
        """
        api = jfrog_api(configuration_name)
        content = api.get_docker_blob(repo_key, image, digest, max_bytes=None if as_json else max_chars)
        if as_json:
            serialized = content.decode("utf-8")
            if len(serialized) > max_chars:
                return {"digest": digest, "size": len(content), "truncated": True,
                        "text": serialized[:max_chars]}
            return {"digest": digest, "size": len(content), "truncated": False, "json": json.loads(serialized)}
        try:
            return {"digest": digest, "bytes_read": len(content), "text": content.decode("utf-8")}
        except UnicodeDecodeError:
            return {"digest": digest, "bytes_read": len(content), "base64": base64.b64encode(content).decode()}

    @registry.tool(read_only=True)
    def get_image_config(repo_key: str, image: str, tag: str, platform: str = "linux/amd64",
                         max_history: int = 100, configuration_name: str | None = None) -> dict[str, Any]:
        """
        Image config of a Docker tag in one call (manifest + config blob): image digest, created, os,
        architecture, env, labels, entrypoint, cmd, user and the build history (the commands of the
        Dockerfile steps, newest last, each cut at 500 chars).
        """
        manifest, config = jfrog_api(configuration_name).get_image_config(repo_key, image, tag, platform=platform)
        container_config = config.get("config") or {}
        history = [{"created": step.get("created"), "created_by": _truncate(step.get("created_by"), 500),
                    "empty_layer": step.get("empty_layer", False), "comment": step.get("comment")}
                   for step in config.get("history", [])]
        return {"digest": manifest["digest"], "index_digest": manifest["index_digest"],
                "config_digest": manifest["config_digest"], "created": config.get("created"),
                "os": config.get("os"), "architecture": config.get("architecture"),
                "env": container_config.get("Env"), "labels": container_config.get("Labels"),
                "entrypoint": container_config.get("Entrypoint"), "cmd": container_config.get("Cmd"),
                "user": container_config.get("User"), "working_dir": container_config.get("WorkingDir"),
                "layers_count": len(manifest["layers"]), "total_size": manifest["total_size"],
                "history_count": len(history), "history": history[-max_history:]}

    # endregion

    # region layer contents

    @registry.tool(read_only=True)
    def list_blob_tar_entries(repo_key: str, image: str, digest: str, path_filter: str = "",
                              max_entries: int = 500, configuration_name: str | None = None) -> dict[str, Any]:
        """
        Stream a layer blob (gzip/zstd tar, by digest from get_docker_manifest) and list its entries without
        extracting: path, type (file, dir, symlink, hardlink), size, mode, mtime, link target, whiteout
        (a .wh. entry deletes the path from lower layers). path_filter: a glob ("*" also matches "/") or a
        directory prefix, e.g. /etc/apt or /usr/share/keyrings/*.gpg; comma separated for several.
        """
        filters = [part for part in path_filter.split(",") if part.strip()] or None
        return jfrog_api(configuration_name).list_layer_entries(repo_key, image, digest, path_filters=filters,
                                                                max_entries=max_entries)

    @registry.tool(read_only=True)
    def read_blob_tar_file(repo_key: str, image: str, digest: str, file_path: str, max_text_chars: int = 20000,
                           max_files: int = 50, include_binary_base64: bool = False,
                           configuration_name: str | None = None) -> list[dict[str, Any]]:
        """
        Read files from a single layer blob (by digest) without extracting the rest. file_path: an exact
        path or a glob, comma separated for several, e.g. /etc/apt/sources.list.d/*,/usr/share/keyrings/*.
        Text files return text. OpenPGP keys (armored or binary keyrings) return pgp_keys: key id, fingerprint,
        created, expires, expired, revoked, user ids and subkeys - like "gpg --show-keys".
        A file can be in any layer, or replaced in a higher one: find_image_files searches the merged image.
        """
        patterns = [part for part in file_path.split(",") if part.strip()]
        files = jfrog_api(configuration_name).read_layer_files(repo_key, image, digest, patterns, max_files=max_files)
        return [_file_result(entry, max_text_chars, include_binary_base64) for entry in files]

    @registry.tool(read_only=True)
    def find_image_files(repo_key: str, image: str, tag: str, file_patterns: list[str],
                         platform: str = "linux/amd64", max_text_chars: int = 20000, max_files: int = 100,
                         include_binary_base64: bool = False,
                         configuration_name: str | None = None) -> dict[str, Any]:
        """
        Files of a Docker image's final filesystem (all layers merged, deleted files removed) matching
        the patterns (exact paths or globs), with the layer each one comes from. Text files return text,
        OpenPGP keys return pgp_keys (key ids, expiry). Streams every layer: as slow as pulling the image.
        """
        manifest, files = jfrog_api(configuration_name).find_image_files(repo_key, image, tag, file_patterns,
                                                                         platform=platform, max_files=max_files)
        return {"digest": manifest["digest"], "layers_count": len(manifest["layers"]),
                "files": [_file_result(entry, max_text_chars, include_binary_base64) for entry in files.values()]}

    @registry.tool(read_only=True)
    def get_image_apt_keys(repo_key: str, image: str, tag: str, key_ids: list[str] | None = None,
                           platform: str = "linux/amd64", configuration_name: str | None = None) -> dict[str, Any]:
        """
        apt configuration of a Docker image without pulling or running it: the sources (/etc/apt/sources.list,
        sources.list.d/*) and the trusted keys (/etc/apt/trusted.gpg[.d], /etc/apt/keyrings, /usr/share/keyrings)
        with their key ids, expiry and revocation. key_ids: ids or fingerprints to look for, e.g. the key of an
        "EXPKEYSIG <key id>" apt error: key_matches tells which files hold it and whether it is still expired.
        Streams every layer: as slow as pulling the image.
        """
        result = jfrog_api(configuration_name).get_image_apt_keys(repo_key, image, tag, key_ids=key_ids,
                                                                  platform=platform)
        manifest = result.pop("manifest")
        return {"digest": manifest["digest"], **result}

    @registry.tool(read_only=True)
    def inspect_pgp_key(key: str) -> list[dict[str, Any]]:
        """
        Parse an ASCII armored OpenPGP public key block (or base64 of a binary keyring): key ids, fingerprints,
        created, expires, expired, revoked, user ids and subkeys - like "gpg --show-keys". Signatures are not verified.
        """
        data = key.encode() if "-----BEGIN PGP" in key else base64.b64decode(key)
        return pgp_keys.parse_keys(data)

    # endregion

    # region storage, properties, AQL

    @registry.tool(read_only=True)
    def get_file_info(repo_key: str, path: str, include_stats: bool = True,
                      configuration_name: str | None = None) -> dict[str, Any]:
        """
        Storage info of an Artifactory file or folder: created, lastModified, lastUpdated, createdBy, modifiedBy,
        size, checksums (folders: children). include_stats adds the download statistics (last_downloaded,
        download_count). A Docker tag is stored as <image>/<tag>/manifest.json (list.manifest.json if multi-arch).
        """
        api = jfrog_api(configuration_name)
        info = api.get_storage_info(repo_key, path)
        if include_stats and "children" not in info:
            info["stats"] = api.get_storage_stats(repo_key, path)
        return _storage_info(info)

    @registry.tool(read_only=True)
    def get_item_properties(repo_key: str, path: str, property_names: list[str] | None = None,
                            configuration_name: str | None = None) -> dict[str, list[str]]:
        """
        Properties set on an Artifactory item: {name: [values]}, e.g. docker.manifest.digest, scan results,
        promotion status, pipeline metadata. For a Docker tag pass <image>/<tag>/manifest.json or the
        <image>/<tag> folder. Empty when the item has no properties. property_names: return only these.
        """
        return jfrog_api(configuration_name).get_item_properties(repo_key, path, property_names=property_names)

    @registry.tool(read_only=True)
    def search_aql(query: str, max_results: int = 100, configuration_name: str | None = None) -> dict[str, Any]:
        """
        Run an Artifactory Query Language search, e.g.
        items.find({"repo":"repo-horey","path":{"$match":"image-horey/*"},"name":"manifest.json"})
        .sort({"$desc":["modified"]}).limit(20)
        Searches local and remote-cache repositories, not virtual ones. Returns up to max_results results.
        """
        response = jfrog_api(configuration_name).search_aql(query)
        results = response.get("results", [])
        return {"range": response.get("range"), "truncated": len(results) > max_results,
                "results": results[:max_results]}

    # endregion
