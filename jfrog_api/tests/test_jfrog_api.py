"""
Testing jfrog api functionality. Offline: the Artifactory server is mocked.

"""

from unittest.mock import MagicMock

import pytest
import requests

from horey.jfrog_api import pgp_keys
from horey.jfrog_api.jfrog_api import JFrogAPI
from horey.jfrog_api.jfrog_api_configuration_policy import JFrogAPIConfigurationPolicy

from jfrog_api_test_helpers import DAY, KEY_CREATED, FakeRegistry, armor, build_key, layer, response

# pylint: disable=missing-function-docstring

URL = "https://artifactory.horey.com"
DOCKER_V2 = f"{URL}/artifactory/api/docker/repo-horey/v2"
INDEX_TYPE = "application/vnd.oci.image.index.v1+json"
MANIFEST_TYPE = "application/vnd.oci.image.manifest.v1+json"


@pytest.fixture(name="registry")
def fixture_registry():
    return FakeRegistry()


@pytest.fixture(name="jfrog_api")
def fixture_jfrog_api(registry):
    configuration = JFrogAPIConfigurationPolicy()
    configuration.url = URL + "/artifactory/"
    configuration.token = "token-horey"
    api = JFrogAPI(configuration=configuration)
    api.session = MagicMock()
    api.session.get.side_effect = registry.get
    return api


def add_image(registry, layers):
    """
    Multi-arch tag tag-horey of image-horey with the given layers (lowest first).
    """

    layer_blobs = [layer(files) for files in layers]
    registry.add("/image-horey/manifests/tag-horey", response(
        {"mediaType": INDEX_TYPE, "manifests": [
            {"digest": "sha256:arm", "platform": {"os": "linux", "architecture": "arm64", "variant": "v8"}},
            {"digest": "sha256:amd", "platform": {"os": "linux", "architecture": "amd64"}},
            {"digest": "sha256:att", "platform": {"os": "unknown", "architecture": "unknown"}}]},
        headers={"Docker-Content-Digest": "sha256:index"}))
    registry.add("/image-horey/manifests/sha256:amd", response(
        {"mediaType": MANIFEST_TYPE, "config": {"digest": "sha256:config", "size": 10},
         "layers": [{"digest": f"sha256:layer{index}", "size": len(blob), "mediaType": "tar+gzip"}
                    for index, blob in enumerate(layer_blobs)]},
        headers={"Docker-Content-Digest": "sha256:amd"}))
    registry.add("/image-horey/manifests/sha256:arm", response(
        {"mediaType": MANIFEST_TYPE, "config": {"digest": "sha256:config-arm"}, "layers": []}))
    for index, blob in enumerate(layer_blobs):
        registry.add(f"/image-horey/blobs/sha256:layer{index}", response(content=blob))


@pytest.mark.unit
def test_configuration_url_strips_context():
    configuration = JFrogAPIConfigurationPolicy()
    configuration.url = URL + "/artifactory/"
    assert configuration.url == URL
    assert configuration.docker_v2_url_template == JFrogAPIConfigurationPolicy.DEFAULT_DOCKER_V2_URL_TEMPLATE


@pytest.mark.unit
def test_no_check_certificate():
    configuration = JFrogAPIConfigurationPolicy()
    configuration.url = URL
    configuration.token = "token-horey"
    assert configuration.no_check_certificate is False
    assert JFrogAPI(configuration=configuration).session.verify is True

    configuration.no_check_certificate = True
    assert JFrogAPI(configuration=configuration).session.verify is False
    with pytest.raises(ValueError):
        configuration.no_check_certificate = "true"


@pytest.mark.unit
def test_docker_token_exchange_with_user_skips_certificate_check(jfrog_api, registry, monkeypatch):
    jfrog_api.configuration.user = "user-horey"
    jfrog_api.configuration.no_check_certificate = True
    token_get = MagicMock(return_value=response({"token": "docker-token-horey"}))
    monkeypatch.setattr("horey.jfrog_api.jfrog_api.requests.get", token_get)
    registry.add("/image-horey/tags/list", [
        response(status_code=401, headers={"WWW-Authenticate": 'Bearer realm="https://artifactory.horey.com/v2/token"'}),
        response({"tags": ["a"]})])
    assert jfrog_api.get_docker_tags("repo-horey", "image-horey") == ["a"]
    assert token_get.call_args.kwargs["verify"] is False
    assert token_get.call_args.kwargs["auth"] == ("user-horey", "token-horey")


@pytest.mark.unit
def test_docker_v2_url_subdomain_template(jfrog_api):
    jfrog_api.configuration.docker_v2_url_template = "https://{repo_key}.artifactory.horey.com/v2/"
    assert jfrog_api.docker_v2_url("repo-horey", "image-horey/tags/list") == \
        "https://repo-horey.artifactory.horey.com/v2/image-horey/tags/list"


@pytest.mark.unit
def test_parse_image_reference():
    assert JFrogAPI.parse_image_reference(
        "artifactory.horey.com/repo-horey/namespace-horey/image-horey:3.12.12-jammy-horey") == {
        "registry": "artifactory.horey.com", "repo_key": "repo-horey", "image": "namespace-horey/image-horey",
        "tag": "3.12.12-jammy-horey", "digest": None}
    parsed = JFrogAPI.parse_image_reference("registry.horey.com:5000/repo-horey/image-horey@sha256:abc")
    assert (parsed["registry"], parsed["image"], parsed["tag"], parsed["digest"]) == \
        ("registry.horey.com:5000", "image-horey", None, "sha256:abc")
    with pytest.raises(ValueError):
        JFrogAPI.parse_image_reference("image-horey:tag")


@pytest.mark.unit
def test_find_newer_tags():
    tags = ["3.12.12-jammy-horey", "3.12.9-jammy-horey", "3.12.13-jammy-horey", "3.13.1-jammy-horey",
            "3.12.14-noble-horey", "3.12.13-jammy-horey-debug", "latest"]
    assert JFrogAPI.find_newer_tags(tags, "3.12.12-jammy-horey") == ["3.13.1-jammy-horey", "3.12.13-jammy-horey"]


@pytest.mark.unit
def test_path_matches():
    assert JFrogAPI.path_matches("/etc/apt/sources.list.d/horey.list", ["/etc/apt/sources.list.d/*"])
    assert JFrogAPI.path_matches("/etc/apt/keyrings/a/b.gpg", ["etc/apt"])
    assert not JFrogAPI.path_matches("/etc/apt-horey", ["/etc/apt"])
    assert not JFrogAPI.path_matches("/etc/apt/sources.list.d", ["/etc/apt/sources.list.d/*"])


@pytest.mark.unit
def test_get_docker_tags_paginates(jfrog_api, registry):
    registry.add("/image-horey/tags/list", [
        response({"tags": ["a", "b"]}, links={"next": {"url": "/v2/image-horey/tags/list?last=b"}}),
        response({"tags": ["c"]})])
    assert jfrog_api.get_docker_tags("repo-horey", "image-horey") == ["a", "b", "c"]
    assert registry.calls[0]["url"] == f"{DOCKER_V2}/image-horey/tags/list"
    assert registry.calls[1]["params"] == {"n": 1000, "last": "b"}


@pytest.mark.unit
def test_docker_token_challenge(jfrog_api, registry):
    challenge = 'Bearer realm="https://artifactory.horey.com/v2/token",service="artifactory.horey.com",' \
                'scope="repository:image-horey:pull"'
    registry.add("/image-horey/tags/list", [
        response(status_code=401, headers={"WWW-Authenticate": challenge}, text="unauthorized"),
        response({"tags": ["a"]})])
    registry.add("/v2/token", response({"token": "docker-token-horey"}))
    assert jfrog_api.get_docker_tags("repo-horey", "image-horey") == ["a"]
    assert registry.calls[1]["params"] == {"service": "artifactory.horey.com", "scope": "repository:image-horey:pull"}
    assert registry.calls[2]["headers"]["Authorization"] == "Bearer docker-token-horey"


@pytest.mark.unit
def test_get_docker_manifest_resolves_platform(jfrog_api, registry):
    add_image(registry, [{"/etc/horey": b"horey"}])
    manifest = jfrog_api.get_docker_manifest("repo-horey", "image-horey", "tag-horey")
    assert manifest["index_digest"] == "sha256:index"
    assert manifest["platforms"] == ["linux/arm64/v8", "linux/amd64"]
    assert manifest["platform"] == "linux/amd64"
    assert manifest["digest"] == "sha256:amd"
    assert manifest["config_digest"] == "sha256:config"
    assert [layer_src["digest"] for layer_src in manifest["layers"]] == ["sha256:layer0"]
    assert "application/vnd.oci.image.index.v1+json" in registry.calls[0]["headers"]["Accept"]
    assert jfrog_api.get_docker_manifest("repo-horey", "image-horey", "tag-horey", platform="linux/arm64")[
        "platform"] == "linux/arm64/v8"
    with pytest.raises(ValueError, match="linux/s390x"):
        jfrog_api.get_docker_manifest("repo-horey", "image-horey", "tag-horey", platform="linux/s390x")


@pytest.mark.unit
def test_list_and_read_layer(jfrog_api, registry):
    add_image(registry, [{"/etc/apt/sources.list.d/horey.list": b"deb https://apt.horey.com jammy main\n",
                          "/etc/apt/trusted.gpg.d/horey.gpg": ("symlink", "/usr/share/keyrings/horey.gpg"),
                          "/usr/bin/horey": b"\x7fELF"}])
    listing = jfrog_api.list_layer_entries("repo-horey", "image-horey", "sha256:layer0", path_filters=["/etc/apt"])
    assert [entry["path"] for entry in listing["entries"]] == ["/etc/apt/sources.list.d/horey.list",
                                                               "/etc/apt/trusted.gpg.d/horey.gpg"]
    assert listing["entries"][1]["type"] == "symlink"
    assert listing["scanned_entries"] == 3

    files = jfrog_api.read_layer_files("repo-horey", "image-horey", "sha256:layer0", ["/etc/apt/sources.list.d/*"])
    assert files[0]["content"] == b"deb https://apt.horey.com jammy main\n"


@pytest.mark.unit
def test_find_image_files_applies_whiteouts(jfrog_api, registry):
    add_image(registry, [
        {"/etc/apt/sources.list.d/old.list": b"old", "/etc/apt/sources.list.d/kept.list": b"kept-0",
         "/etc/apt/keyrings/a.gpg": b"a"},
        {"/etc/apt/sources.list.d/.wh.old.list": b"", "/etc/apt/sources.list.d/kept.list": b"kept-1",
         "/etc/apt/keyrings/.wh..wh..opq": b"", "/etc/apt/keyrings/b.gpg": b"b"},
    ])
    _, files = jfrog_api.find_image_files("repo-horey", "image-horey", "tag-horey", ["/etc/apt/*"])
    assert {path: entry["content"] for path, entry in files.items()} == {
        "/etc/apt/keyrings/b.gpg": b"b", "/etc/apt/sources.list.d/kept.list": b"kept-1"}
    assert files["/etc/apt/sources.list.d/kept.list"]["layer_index"] == 1


@pytest.mark.unit
def test_get_image_apt_keys(jfrog_api, registry):
    expired_key, expired_id, _ = build_key(365, 365)
    renewed_key, renewed_id, renewed_subkey_id = build_key(365, 36500, renewed_primary_expiration_days=36500,
                                                           material=b"material-horey-renewed")
    inline = "\n".join(" " + line if line else " ." for line in armor(renewed_key).splitlines())
    add_image(registry, [
        {"/usr/share/keyrings/horey-old.gpg": expired_key,
         "/etc/apt/sources.list.d/horey.sources": f"Types: deb\nSigned-By:\n{inline}\n".encode(),
         "/usr/share/keyrings/README": b"not a key"}])

    result = jfrog_api.get_image_apt_keys("repo-horey", "image-horey", "tag-horey",
                                          key_ids=[f"0x{expired_id.lower()}", renewed_subkey_id])
    assert result["key_matches"][expired_id][0]["path"] == "/usr/share/keyrings/horey-old.gpg"
    assert result["key_matches"][expired_id][0]["expired"] is True
    renewed_match = result["key_matches"][renewed_subkey_id][0]
    assert renewed_match["path"] == "/etc/apt/sources.list.d/horey.sources"
    assert renewed_match["is_subkey"] is True
    assert renewed_match["primary_key_id"] == renewed_id
    assert renewed_match["expired"] is False
    readme = [keyring for keyring in result["keyrings"] if keyring["path"].endswith("README")][0]
    assert readme["error"] == "not an OpenPGP key"


@pytest.mark.unit
def test_parse_keys_latest_self_signature_wins():
    data, primary_id, subkey_id = build_key(365, 30, renewed_primary_expiration_days=3650)
    now = KEY_CREATED + 400 * DAY
    for keys in (pgp_keys.parse_keys(data, now=now), pgp_keys.parse_keys(armor(data).encode(), now=now)):
        assert len(keys) == 1
        key = keys[0]
        assert key["key_id"] == primary_id
        assert key["user_ids"] == ["User Horey <user-horey@horey.com>"]
        assert key["expired"] is False
        assert key["expires"].startswith("2030")
        assert key["subkeys"][0]["key_id"] == subkey_id
        assert key["subkeys"][0]["expired"] is True
        assert pgp_keys.find_key(keys, subkey_id[-8:])["is_subkey"] is True


@pytest.mark.unit
def test_storage_tag_info_falls_back_to_list_manifest(jfrog_api, registry):
    registry.add("/api/storage/repo-horey/image-horey/tag-horey/list.manifest.json",
                 response({"created": "2026-01-01T00:00:00.000Z", "lastModified": "2026-02-01T00:00:00.000Z"}))
    jfrog_api.session.get.side_effect = None

    def get(url, params=None, **kwargs):
        if params == "stats":
            return response({"downloadCount": 3, "lastDownloaded": 1767225600000})
        return registry.get(url, params=params, **kwargs)

    jfrog_api.session.get.side_effect = get
    info = jfrog_api.get_docker_tag_storage_info("repo-horey", "image-horey", "tag-horey")
    assert info["manifest_file"] == "list.manifest.json"
    assert info["stats"]["downloadCount"] == 3


@pytest.mark.unit
def test_item_properties(jfrog_api, registry):
    registry.add("/api/storage/repo-horey/image-horey/tag-horey", response({"properties": {"horey": ["1"]}}))
    assert jfrog_api.get_item_properties("repo-horey", "image-horey/tag-horey") == {"horey": ["1"]}
    registry.add("/api/storage/repo-horey/image-horey/tag-none",
                 response(status_code=404, text='{"errors":[{"message":"No properties could be found."}]}'))
    assert jfrog_api.get_item_properties("repo-horey", "image-horey/tag-none") == {}
    with pytest.raises(requests.HTTPError):
        jfrog_api.get_item_properties("repo-horey", "image-horey/missing")


@pytest.mark.unit
def test_get_docker_tags_by_modified(jfrog_api):
    jfrog_api.session.post.return_value = response({"results": [
        {"path": "image-horey/2.0", "name": "manifest.json", "modified": "2026-02-01"},
        {"path": "image-horey/sha256__abc", "name": "manifest.json", "modified": "2026-01-15"},
        {"path": "image-horey/sub/1.0", "name": "manifest.json", "modified": "2026-01-10"},
        {"path": "image-horey/1.0", "name": "list.manifest.json", "modified": "2026-01-01"}]})
    tags = jfrog_api.get_docker_tags_by_modified("repo-horey", "image-horey", limit=5)
    assert [tag["tag"] for tag in tags] == ["2.0", "1.0"]
    args, kwargs = jfrog_api.session.post.call_args
    assert args[0] == f"{URL}/artifactory/api/search/aql"
    assert kwargs["headers"] == {"Content-Type": "text/plain"}
    assert kwargs["data"].startswith('items.find({"repo": "repo-horey", "path": {"$match": "image-horey/*"}')
    assert kwargs["data"].endswith(".sort({\"$desc\":[\"modified\"]}).limit(5)")
