"""
JFrog Artifactory API

Artifactory REST API (storage, AQL, properties, repositories) and the Docker registry v2 API of the
Artifactory Docker repositories: tags, manifests, blobs. Image layers are streamed and inspected
without pulling the image or a Docker daemon.

"""

import datetime
import fnmatch
import json
import posixpath
import re
import tarfile
from contextlib import contextmanager

import requests
import urllib3
from horey.h_logger import get_logger
from horey.jfrog_api import pgp_keys
from horey.jfrog_api.jfrog_api_configuration_policy import (
    JFrogAPIConfigurationPolicy,
)

logger = get_logger()


class JFrogAPI:
    """
    Main Class.

    """

    MANIFEST_LIST_MEDIA_TYPES = [
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
    ]
    MANIFEST_MEDIA_TYPES = [
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    ]
    MANIFEST_ACCEPT = ", ".join(MANIFEST_LIST_MEDIA_TYPES + MANIFEST_MEDIA_TYPES)

    # Artifactory stores a Docker tag as <image>/<tag>/manifest.json, a multi-arch tag as list.manifest.json
    DOCKER_MANIFEST_FILE_NAMES = ["manifest.json", "list.manifest.json"]

    APT_FILE_PATTERNS = [
        "/etc/apt/sources.list",
        "/etc/apt/sources.list.d/*",
        "/etc/apt/trusted.gpg",
        "/etc/apt/trusted.gpg.d/*",
        "/etc/apt/keyrings/*",
        "/usr/share/keyrings/*",
    ]

    WHITEOUT_PREFIX = ".wh."
    OPAQUE_WHITEOUT = ".wh..wh..opq"

    def __init__(self, configuration: JFrogAPIConfigurationPolicy = None):
        self.configuration = configuration
        self.session = requests.Session()
        self.session.headers.update({"Authorization": f"Bearer {self.configuration.token}"})
        self.session.verify = not self.configuration.no_check_certificate
        if self.configuration.no_check_certificate:
            logger.warning(f"TLS certificate validation is disabled for {self.configuration.url}")
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        self._docker_tokens = {}

    # region generic requests

    def create_request(self, request_path: str):
        """
        Construct request url.

        #request_path = "/artifactory/api/storage/{repo_key}/{path}"
        @param request_path:
        @return:
        """

        if request_path.startswith("http"):
            return request_path

        return f"{self.configuration.url}/{request_path.lstrip('/')}"

    def get_response(self, request_path, params=None, headers=None, stream=False):
        """
        Send GET request, raise on error status.

        @param request_path:
        @param params:
        @param headers:
        @param stream:
        @return: requests.Response
        """

        response = self.session.get(self.create_request(request_path), params=params, headers=headers,
                                    stream=stream, timeout=self.configuration.timeout)
        self.raise_for_status(response)
        return response

    def get(self, request_path, params=None):
        """
        Compose and send GET request.

        @param request_path:
        @param params:
        @return: parsed JSON, or text
        """

        response = self.get_response(request_path, params=params)
        try:
            return response.json()
        except ValueError:
            return response.text

    def post(self, request_path, data, content_type="application/json"):
        """
        Compose and send POST request.

        @param request_path:
        @param data: str body, or an object sent as JSON
        @param content_type:
        @return: parsed JSON, or text
        """

        if not isinstance(data, str):
            data = json.dumps(data)
        response = self.session.post(self.create_request(request_path), data=data,
                                     headers={"Content-Type": content_type}, timeout=self.configuration.timeout)
        self.raise_for_status(response)
        try:
            return response.json()
        except ValueError:
            return response.text

    @staticmethod
    def raise_for_status(response):
        """
        raise_for_status with the response body in the message: Artifactory explains its errors there.

        @param response:
        @return:
        """

        if response.status_code < 400:
            return
        text = (response.text or "")[:2000]
        raise requests.HTTPError(f"{response.status_code} {response.reason} for url {response.url}: {text}",
                                 response=response)

    # endregion

    # region system and repositories

    def ping(self):
        """
        GET /artifactory/api/system/ping

        @return: "OK" when the instance is healthy
        """

        return self.get_response("/artifactory/api/system/ping").text.strip()

    def get_version(self):
        """
        GET /artifactory/api/system/version

        @return: {"version", "revision", "addons", "license"}
        """

        return self.get("/artifactory/api/system/version")

    def get_repositories(self, repository_type=None, package_type=None):
        """
        GET /artifactory/api/repositories

        @param repository_type: local, remote, virtual, federated, distribution
        @param package_type: e.g. docker
        @return: [{"key", "type", "packageType", "url", "description"}]
        """

        params = {}
        if repository_type:
            params["type"] = repository_type
        if package_type:
            params["packageType"] = package_type
        return self.get("/artifactory/api/repositories", params=params or None)

    # endregion

    # region storage, properties, AQL

    @staticmethod
    def storage_path(repo_key, path=""):
        """
        repo_key/path without duplicated slashes.

        @param repo_key:
        @param path:
        @return:
        """

        path = path.strip("/")
        return f"{repo_key.strip('/')}/{path}" if path else repo_key.strip("/")

    @staticmethod
    def epoch_ms_to_iso(value):
        """
        Artifactory statistics timestamps are epoch milliseconds.

        @param value:
        @return:
        """

        if not value:
            return None
        return datetime.datetime.fromtimestamp(value / 1000, datetime.timezone.utc).isoformat()

    def get_storage_info(self, repo_key, path):
        """
        GET /artifactory/api/storage/{repo_key}/{path}
        File: created, lastModified, lastUpdated, createdBy, modifiedBy, size, checksums.
        Folder: created, lastModified, children.

        @param repo_key:
        @param path:
        @return:
        """

        return self.get(f"/artifactory/api/storage/{self.storage_path(repo_key, path)}")

    def get_storage_stats(self, repo_key, path):
        """
        GET /artifactory/api/storage/{repo_key}/{path}?stats
        downloadCount, lastDownloaded (epoch ms), lastDownloadedBy, remoteDownloadCount, remoteLastDownloaded.

        @param repo_key:
        @param path:
        @return: {} when the item has no statistics
        """

        response = self.session.get(
            self.create_request(f"/artifactory/api/storage/{self.storage_path(repo_key, path)}"),
            params="stats", timeout=self.configuration.timeout)
        if response.status_code == 404:
            return {}
        self.raise_for_status(response)
        return response.json()

    def get_item_properties(self, repo_key, path, property_names=None):
        """
        GET /artifactory/api/storage/{repo_key}/{path}?properties[=name1,name2]

        @param repo_key:
        @param path:
        @param property_names: return only these properties
        @return: {name: [values]}, {} when the item has no properties
        """

        params = "properties" if not property_names else f"properties={','.join(property_names)}"
        response = self.session.get(
            self.create_request(f"/artifactory/api/storage/{self.storage_path(repo_key, path)}"),
            params=params, timeout=self.configuration.timeout)
        # 404 "No properties could be found." - an item without properties. Other 404s - a missing item.
        if response.status_code == 404 and "propert" in (response.text or "").lower():
            return {}
        self.raise_for_status(response)
        return response.json().get("properties", {})

    def search_aql(self, query):
        """
        POST /artifactory/api/search/aql
        Note: AQL searches local and remote-cache repositories, not virtual ones.

        @param query: e.g. items.find({"repo":"repo-horey"}).sort({"$desc":["modified"]}).limit(10)
        @return: {"results": [...], "range": {...}}
        """

        return self.post("/artifactory/api/search/aql", query, content_type="text/plain")

    @staticmethod
    def build_docker_manifests_aql(repo_key, image, limit=20):
        """
        AQL query: the manifest files of all tags of an image, newest modified first.

        @param repo_key:
        @param image: e.g. image-horey or namespace-horey/image-horey
        @param limit:
        @return:
        """

        criteria = {
            "repo": repo_key,
            "path": {"$match": f"{image.strip('/')}/*"},
            "$or": [{"name": name} for name in JFrogAPI.DOCKER_MANIFEST_FILE_NAMES],
        }
        return (f"items.find({json.dumps(criteria)})"
                f".include(\"repo\",\"path\",\"name\",\"created\",\"modified\",\"updated\",\"size\")"
                f".sort({{\"$desc\":[\"modified\"]}}).limit({int(limit)})")

    def get_docker_tags_by_modified(self, repo_key, image, limit=20):
        """
        Tags of an image, newest modified first, via AQL on their manifest files.
        Digest folders (sha256__...) and nested images are skipped.

        @param repo_key:
        @param image:
        @param limit:
        @return: [{"tag", "manifest", "created", "modified", "updated", "size"}]
        """

        image = image.strip("/")
        response = self.search_aql(self.build_docker_manifests_aql(repo_key, image, limit=limit))
        ret = []
        for item in response.get("results", []):
            parent, tag = posixpath.split(item.get("path", ""))
            if parent != image or tag.startswith("sha256__"):
                continue
            ret.append({"tag": tag, "manifest": item.get("name"), "created": item.get("created"),
                        "modified": item.get("modified"), "updated": item.get("updated"),
                        "size": item.get("size")})
        return ret

    def get_docker_tag_storage_info(self, repo_key, image, tag, include_stats=True):
        """
        Storage info of a tag's manifest file (manifest.json, or list.manifest.json for multi-arch tags):
        when the tag was created and last modified (re-pushed), and optionally the download statistics.

        @param repo_key:
        @param image:
        @param tag:
        @param include_stats:
        @return:
        """

        last_error = None
        for file_name in self.DOCKER_MANIFEST_FILE_NAMES:
            path = f"{image.strip('/')}/{tag}/{file_name}"
            try:
                info = self.get_storage_info(repo_key, path)
            except requests.HTTPError as error_instance:
                if error_instance.response is None or error_instance.response.status_code != 404:
                    raise
                last_error = error_instance
                continue
            info["manifest_file"] = file_name
            if include_stats:
                info["stats"] = self.get_storage_stats(repo_key, path)
            return info
        raise last_error

    # endregion

    # region docker registry v2

    def docker_v2_url(self, repo_key, path=""):
        """
        Docker registry v2 API url of a repository.

        @param repo_key:
        @param path: e.g. image-horey/tags/list
        @return:
        """

        base = self.configuration.docker_v2_url_template.format(url=self.configuration.url, repo_key=repo_key)
        return f"{base}/{path.lstrip('/')}" if path else f"{base}/"

    @staticmethod
    def parse_www_authenticate(header):
        """
        Bearer realm="...",service="...",scope="..." -> {"realm", "service", "scope"}

        @param header:
        @return:
        """

        return dict(re.findall(r'(\w+)="([^"]*)"', header or ""))

    def _get_docker_token(self, challenge):
        """
        Docker token exchange, for registries rejecting the access token with a Bearer challenge.

        @param challenge: parsed WWW-Authenticate
        @return:
        """

        cache_key = (challenge.get("realm"), challenge.get("service"), challenge.get("scope"))
        if cache_key in self._docker_tokens:
            return self._docker_tokens[cache_key]

        params = {key: challenge[key] for key in ("service", "scope") if challenge.get(key)}
        if self.configuration.user:
            response = requests.get(challenge["realm"], params=params,
                                    auth=(self.configuration.user, self.configuration.token),
                                    verify=not self.configuration.no_check_certificate,
                                    timeout=self.configuration.timeout)
        else:
            response = self.session.get(challenge["realm"], params=params, timeout=self.configuration.timeout)
        self.raise_for_status(response)
        body = response.json()
        token = body.get("token") or body.get("access_token")
        self._docker_tokens[cache_key] = token
        return token

    def docker_get(self, repo_key, path, params=None, headers=None, stream=False):
        """
        GET a Docker registry v2 API path. Answers a Bearer token challenge once.

        @param repo_key:
        @param path:
        @param params:
        @param headers:
        @param stream:
        @return: requests.Response
        """

        url = self.docker_v2_url(repo_key, path)
        headers = dict(headers or {})
        response = self.session.get(url, params=params, headers=headers, stream=stream,
                                    timeout=self.configuration.timeout)
        if response.status_code == 401:
            challenge_header = response.headers.get("WWW-Authenticate", "")
            if challenge_header.lower().startswith("bearer") and "realm" in challenge_header:
                response.close()
                token = self._get_docker_token(self.parse_www_authenticate(challenge_header))
                headers["Authorization"] = f"Bearer {token}"
                response = self.session.get(url, params=params, headers=headers, stream=stream,
                                            timeout=self.configuration.timeout)
        self.raise_for_status(response)
        return response

    def get_docker_tags(self, repo_key, image, page_size=1000):
        """
        GET {docker v2}/{image}/tags/list, all pages (n / last pagination).

        @param repo_key:
        @param image:
        @param page_size:
        @return: list of tags
        """

        tags = []
        seen = set()
        params = {"n": page_size}
        while True:
            response = self.docker_get(repo_key, f"{image.strip('/')}/tags/list", params=params)
            page = response.json().get("tags") or []
            new_tags = [tag for tag in page if tag not in seen]
            tags += new_tags
            seen.update(new_tags)
            has_next = "next" in response.links or len(page) >= page_size
            if not has_next or not new_tags:
                return tags
            params = {"n": page_size, "last": page[-1]}

    @staticmethod
    def tag_version_pattern(reference_tag):
        """
        Regex matching tags shaped like the reference tag, every number run captured:
        3.12.12-jammy-horey -> ^(\\d+)\\.(\\d+)\\.(\\d+)\\-jammy\\-horey$

        @param reference_tag:
        @return:
        """

        parts = re.split(r"(\d+)", reference_tag)
        return re.compile("^" + "".join(r"(\d+)" if part.isdigit() else re.escape(part)
                                        for part in parts) + "$")

    @staticmethod
    def find_newer_tags(tags, reference_tag):
        """
        Tags shaped like reference_tag (same text, numbers may differ) with a higher numeric version.

        @param tags:
        @param reference_tag:
        @return: newer tags, highest version first
        """

        pattern = JFrogAPI.tag_version_pattern(reference_tag)
        reference_version = tuple(int(number) for number in pattern.match(reference_tag).groups())
        newer = []
        for tag in tags:
            match = pattern.match(tag)
            if not match:
                continue
            version = tuple(int(number) for number in match.groups())
            if version > reference_version:
                newer.append((version, tag))
        return [tag for _, tag in sorted(newer, reverse=True)]

    @staticmethod
    def parse_image_reference(reference):
        """
        registry-horey.horey.com/repo-horey/namespace-horey/image-horey:tag-horey[@sha256:...] ->
        {"registry", "repo_key", "image", "tag", "digest"}.
        Repository path method: the first path segment is the repository key.

        @param reference:
        @return:
        """

        reference = reference.strip()
        for scheme in ("https://", "http://", "docker://"):
            if reference.startswith(scheme):
                reference = reference[len(scheme):]
        digest = None
        if "@" in reference:
            reference, digest = reference.split("@", 1)
        tag = None
        last_segment = reference.rsplit("/", 1)[-1]
        if ":" in last_segment:
            reference, tag = reference.rsplit(":", 1)
        segments = reference.split("/")
        registry = None
        if len(segments) > 1 and ("." in segments[0] or ":" in segments[0] or segments[0] == "localhost"):
            registry = segments.pop(0)
        if len(segments) < 2:
            raise ValueError(f"Expected <registry>/<repo_key>/<image>[:tag], received: {reference}")
        return {"registry": registry, "repo_key": segments[0], "image": "/".join(segments[1:]),
                "tag": tag, "digest": digest}

    def get_docker_manifest_raw(self, repo_key, image, reference):
        """
        GET {docker v2}/{image}/manifests/{reference}, accepting manifests and manifest lists (Docker and OCI).

        @param repo_key:
        @param image:
        @param reference: tag or digest
        @return: (manifest dict, digest, media type)
        """

        response = self.docker_get(repo_key, f"{image.strip('/')}/manifests/{reference}",
                                   headers={"Accept": self.MANIFEST_ACCEPT})
        manifest = response.json()
        media_type = manifest.get("mediaType") or response.headers.get("Content-Type", "").split(";")[0]
        digest = response.headers.get("Docker-Content-Digest")
        return manifest, digest, media_type

    @staticmethod
    def _platform_string(platform):
        platform = platform or {}
        ret = f"{platform.get('os')}/{platform.get('architecture')}"
        if platform.get("variant"):
            ret += f"/{platform['variant']}"
        return ret

    def get_docker_manifest(self, repo_key, image, reference, platform="linux/amd64"):
        """
        Image manifest of a tag or digest. A manifest list / OCI index is resolved to the platform manifest.

        @param repo_key:
        @param image:
        @param reference: tag or digest
        @param platform: os/architecture[/variant], used for multi-arch tags
        @return: {"reference", "digest", "media_type", "index_digest", "index_media_type", "platform",
                  "platforms", "config_digest", "config_size", "layers": [{"digest", "size", "media_type"}],
                  "total_size"}
        """

        manifest, digest, media_type = self.get_docker_manifest_raw(repo_key, image, reference)
        ret = {"reference": reference, "index_digest": None, "index_media_type": None, "platform": None,
               "platforms": None}
        if media_type in self.MANIFEST_LIST_MEDIA_TYPES or "manifests" in manifest:
            entries = [entry for entry in manifest.get("manifests", [])
                       # attestation manifests of buildx are listed as unknown/unknown
                       if (entry.get("platform") or {}).get("os") != "unknown"]
            ret["index_digest"] = digest
            ret["index_media_type"] = media_type
            ret["platforms"] = [self._platform_string(entry.get("platform")) for entry in entries]
            selected = None
            for entry in entries:
                entry_platform = self._platform_string(entry.get("platform"))
                if entry_platform == platform or entry_platform.startswith(platform + "/"):
                    selected = entry
                    break
            if selected is None:
                raise ValueError(f"Platform {platform} not found in {reference}, available: {ret['platforms']}")
            ret["platform"] = self._platform_string(selected.get("platform"))
            manifest, digest, media_type = self.get_docker_manifest_raw(repo_key, image, selected["digest"])
            digest = digest or selected["digest"]

        config = manifest.get("config") or {}
        layers = [{"digest": layer.get("digest"), "size": layer.get("size"), "media_type": layer.get("mediaType")}
                  for layer in manifest.get("layers", [])]
        ret.update({"digest": digest, "media_type": media_type, "config_digest": config.get("digest"),
                    "config_size": config.get("size"), "layers": layers,
                    "total_size": sum(layer["size"] or 0 for layer in layers)})
        return ret

    def get_docker_blob(self, repo_key, image, digest, max_bytes=None):
        """
        GET {docker v2}/{image}/blobs/{digest}

        @param repo_key:
        @param image:
        @param digest:
        @param max_bytes: read at most this many bytes
        @return: bytes
        """

        with self.open_docker_blob(repo_key, image, digest) as response:
            if max_bytes is None:
                return response.content
            return response.raw.read(max_bytes, decode_content=True)

    def get_docker_blob_json(self, repo_key, image, digest):
        """
        Blob parsed as JSON, e.g. the image config blob.

        @param repo_key:
        @param image:
        @param digest:
        @return:
        """

        return json.loads(self.get_docker_blob(repo_key, image, digest))

    def get_image_config(self, repo_key, image, reference, platform="linux/amd64"):
        """
        Image config blob of a tag: creation time, env, labels, entrypoint, build history.

        @param repo_key:
        @param image:
        @param reference: tag or digest
        @param platform:
        @return: (manifest summary, config dict)
        """

        manifest = self.get_docker_manifest(repo_key, image, reference, platform=platform)
        return manifest, self.get_docker_blob_json(repo_key, image, manifest["config_digest"])

    @contextmanager
    def open_docker_blob(self, repo_key, image, digest):
        """
        Streamed blob response. Redirects to a storage url are followed (requests drops the auth header
        on a different host).

        @param repo_key:
        @param image:
        @param digest:
        @return:
        """

        response = self.docker_get(repo_key, f"{image.strip('/')}/blobs/{digest}", stream=True)
        try:
            yield response
        finally:
            response.close()

    @staticmethod
    def normalize_tar_path(name):
        """
        Tar member name -> absolute path: ./etc/apt -> /etc/apt

        @param name:
        @return:
        """

        name = name[2:] if name.startswith("./") else name
        return "/" + name.strip("/")

    @staticmethod
    def path_matches(path, patterns):
        """
        fnmatch any of the patterns ("*" also matches "/"). A pattern without wildcards also matches
        everything under it (directory prefix).

        @param path:
        @param patterns:
        @return:
        """

        for pattern in patterns:
            pattern = "/" + pattern.strip().lstrip("/")
            if any(char in pattern for char in "*?["):
                if fnmatch.fnmatchcase(path, pattern):
                    return True
            elif path == pattern.rstrip("/") or path.startswith(pattern.rstrip("/") + "/"):
                return True
        return False

    @staticmethod
    def _member_type(member):
        if member.isdir():
            return "dir"
        if member.issym():
            return "symlink"
        if member.islnk():
            return "hardlink"
        if member.isfile():
            return "file"
        return "other"

    @contextmanager
    def open_layer(self, repo_key, image, digest):
        """
        Layer blob as a streamed tarfile (gzip, zstd, xz, bzip2 or plain tar). Members are read in order, once.

        @param repo_key:
        @param image:
        @param digest:
        @return: tarfile.TarFile
        """

        with self.open_docker_blob(repo_key, image, digest) as response:
            response.raw.decode_content = True
            with tarfile.open(fileobj=response.raw, mode="r|*") as tar:
                yield tar

    def list_layer_entries(self, repo_key, image, digest, path_filters=None, max_entries=500):
        """
        Stream a layer blob and list its entries, without extracting.

        @param repo_key:
        @param image:
        @param digest: layer digest
        @param path_filters: glob patterns or directory prefixes, e.g. ["/etc/apt/*"]. Default: all.
        @param max_entries: stop after this many matching entries
        @return: {"entries": [{"path", "type", "size", "mode", "mtime", "link_target", "whiteout"}],
                  "truncated", "scanned_entries"}
        """

        entries = []
        scanned = 0
        truncated = False
        with self.open_layer(repo_key, image, digest) as tar:
            for member in tar:
                scanned += 1
                path = self.normalize_tar_path(member.name)
                if path_filters and not self.path_matches(path, path_filters):
                    continue
                if len(entries) >= max_entries:
                    truncated = True
                    break
                entries.append(self._entry_summary(member, path))
        return {"entries": entries, "truncated": truncated, "scanned_entries": scanned}

    def _entry_summary(self, member, path):
        base_name = posixpath.basename(path)
        return {"path": path, "type": self._member_type(member), "size": member.size,
                "mode": oct(member.mode), "mtime": datetime.datetime.fromtimestamp(
                    member.mtime, datetime.timezone.utc).isoformat(),
                "link_target": member.linkname or None, "whiteout": base_name.startswith(self.WHITEOUT_PREFIX)}

    def _read_member(self, tar, member, path, max_bytes):
        ret = self._entry_summary(member, path)
        ret["content"] = None
        ret["truncated"] = False
        if member.isfile():
            file_object = tar.extractfile(member)
            ret["content"] = file_object.read(max_bytes)
            ret["truncated"] = member.size > max_bytes
        return ret

    def read_layer_files(self, repo_key, image, digest, file_patterns, max_bytes_per_file=1024 * 1024,
                         max_files=100):
        """
        Stream a layer blob and read the files matching the patterns.

        @param repo_key:
        @param image:
        @param digest: layer digest
        @param file_patterns: exact paths or glob patterns, e.g. ["/etc/apt/sources.list.d/*"]
        @param max_bytes_per_file:
        @param max_files:
        @return: [{"path", "type", "size", "link_target", "content" (bytes, None for non files), "truncated"}]
        """

        ret = []
        with self.open_layer(repo_key, image, digest) as tar:
            for member in tar:
                path = self.normalize_tar_path(member.name)
                if member.isdir() or not self.path_matches(path, file_patterns):
                    continue
                ret.append(self._read_member(tar, member, path, max_bytes_per_file))
                if len(ret) >= max_files:
                    break
        return ret

    @classmethod
    def _hidden(cls, path, deleted_paths, opaque_dirs):
        for deleted in deleted_paths:
            if path == deleted or path.startswith(deleted + "/"):
                return True
        for opaque_dir in opaque_dirs:
            if path.startswith(opaque_dir.rstrip("/") + "/"):
                return True
        return False

    def find_image_files(self, repo_key, image, reference, file_patterns, platform="linux/amd64",
                         max_bytes_per_file=1024 * 1024, max_files=200):
        """
        Files of the image filesystem (all layers merged, whiteouts applied) matching the patterns.
        Streams every layer from the top one down: costs the download of the whole image.

        @param repo_key:
        @param image:
        @param reference: tag or digest
        @param file_patterns: exact paths or glob patterns
        @param platform:
        @param max_bytes_per_file:
        @param max_files:
        @return: (manifest summary, {path: file dict with "layer_index" and "layer_digest"})
        """

        manifest = self.get_docker_manifest(repo_key, image, reference, platform=platform)
        found = {}
        deleted_paths = set()
        opaque_dirs = set()
        for layer_index in reversed(range(len(manifest["layers"]))):
            layer_digest = manifest["layers"][layer_index]["digest"]
            layer_found = {}
            layer_deleted = set()
            layer_opaque = set()
            with self.open_layer(repo_key, image, layer_digest) as tar:
                for member in tar:
                    path = self.normalize_tar_path(member.name)
                    directory, base_name = posixpath.split(path)
                    if base_name == self.OPAQUE_WHITEOUT:
                        layer_opaque.add(directory)
                        continue
                    if base_name.startswith(self.WHITEOUT_PREFIX):
                        layer_deleted.add(posixpath.join(directory, base_name[len(self.WHITEOUT_PREFIX):]))
                        continue
                    if member.isdir() or path in found or not self.path_matches(path, file_patterns):
                        continue
                    if self._hidden(path, deleted_paths, opaque_dirs):
                        continue
                    entry = self._read_member(tar, member, path, max_bytes_per_file)
                    entry.update({"layer_index": layer_index, "layer_digest": layer_digest})
                    layer_found[path] = entry
            for path, entry in layer_found.items():
                if len(found) < max_files:
                    found[path] = entry
            deleted_paths |= layer_deleted
            opaque_dirs |= layer_opaque
            logger.info(f"Scanned layer {layer_index} {layer_digest}: {len(layer_found)} matching files")
        return manifest, dict(sorted(found.items()))

    @staticmethod
    def describe_file_content(content, max_text_chars=20000):
        """
        Text content or parsed PGP keys of file bytes.

        @param content: bytes or None
        @param max_text_chars:
        @return: {"text", "text_truncated", "binary", "pgp_keys", "pgp_error"}
        """

        ret = {"text": None, "text_truncated": False, "binary": False, "pgp_keys": None, "pgp_error": None}
        if content is None:
            return ret
        if pgp_keys.looks_like_pgp_key(content):
            try:
                ret["pgp_keys"] = pgp_keys.parse_keys(content)
            except Exception as error_instance:  # malformed or unsupported key material
                ret["pgp_error"] = f"{type(error_instance).__name__}: {error_instance}"
        try:
            text = content.decode("utf-8")
            if "\x00" in text:
                raise UnicodeDecodeError("utf-8", content, 0, 1, "NUL byte")
        except UnicodeDecodeError:
            ret["binary"] = True
            return ret
        ret["text"] = text[:max_text_chars]
        ret["text_truncated"] = len(text) > max_text_chars
        return ret

    def get_image_apt_keys(self, repo_key, image, reference, key_ids=None, platform="linux/amd64",
                           extra_patterns=None):
        """
        apt sources and trusted keys of an image: whether a key (e.g. from an EXPKEYSIG error) is present,
        which file holds it and whether it is expired.

        @param repo_key:
        @param image:
        @param reference: tag or digest
        @param key_ids: key ids or fingerprints to look for
        @param platform:
        @param extra_patterns: more file patterns to scan
        @return: {"manifest", "sources": [...], "keyrings": [...], "key_matches": {...}}
        """

        patterns = self.APT_FILE_PATTERNS + list(extra_patterns or [])
        manifest, files = self.find_image_files(repo_key, image, reference, patterns, platform=platform)
        sources = []
        keyrings = []
        for path, entry in files.items():
            described = self.describe_file_content(entry["content"])
            base = {"path": path, "type": entry["type"], "size": entry["size"], "link_target": entry["link_target"],
                    "layer_index": entry["layer_index"]}
            if path.startswith("/etc/apt/sources.list"):
                # deb822 *.sources may carry the key inline in Signed-By
                sources.append({**base, "content": described["text"], "keys": described["pgp_keys"]})
                continue
            error = described["pgp_error"]
            if entry["type"] == "file" and described["pgp_keys"] is None and error is None:
                error = "not an OpenPGP key"
            keyrings.append({**base, "keys": described["pgp_keys"], "error": error})

        key_matches = {}
        for key_id in key_ids or []:
            matches = []
            for keyring in keyrings + sources:
                match = pgp_keys.find_key(keyring["keys"] or [], key_id)
                if match:
                    key = match["key"]
                    matches.append({"path": keyring["path"], "primary_key_id": match["primary_key_id"],
                                    "is_subkey": match["is_subkey"], "key_id": key["key_id"],
                                    "created": key["created"], "expires": key["expires"],
                                    "expired": key["expired"], "revoked": key["revoked"]})
            key_matches[pgp_keys.normalize_key_id(key_id)] = matches
        return {"manifest": manifest, "sources": sources, "keyrings": keyrings, "key_matches": key_matches}

    # endregion
