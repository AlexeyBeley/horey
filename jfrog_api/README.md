# horey.jfrog_api

JFrog Artifactory API client: REST API (storage info, statistics, properties, AQL, repositories) and the
Docker registry v2 API of the Artifactory Docker repositories (tags, manifests, blobs).
Image layers are streamed and inspected over HTTPS - no image pull, no Docker daemon.

## Configuration

One configuration per Artifactory instance.

| Key                      | Description                                                                                 |
|--------------------------|---------------------------------------------------------------------------------------------|
| `url`                    | Instance url, e.g. `https://artifactory.horey.com` (a trailing `/artifactory` is removed)    |
| `token`                  | Access token, sent as `Authorization: Bearer <token>`. Read-only permissions are enough      |
| `user`                   | Optional. Used only for the Docker token exchange when the registry answers with a Bearer challenge |
| `docker_v2_url_template` | Optional. Default `{url}/artifactory/api/docker/{repo_key}/v2` (repository path method). Subdomain method: e.g. `https://{repo_key}.artifactory.horey.com/v2` |
| `timeout`                | Optional. Requests timeout in seconds, default 60                                           |
| `no_check_certificate`   | Optional. `true` - skip TLS certificate validation (like `curl -k`), e.g. when the certificate was issued for another host name. Default `false` |

```json
{
    "url": "https://artifactory.horey.com",
    "token": "token-horey"
}
```

Check the url scheme first: `jfrog_api_ping(repo_key="repo-horey")` returns `docker_v2_ok`.

## Usage

```python
from horey.jfrog_api.jfrog_api import JFrogAPI
from horey.jfrog_api.jfrog_api_configuration_policy import JFrogAPIConfigurationPolicy

configuration = JFrogAPIConfigurationPolicy()
configuration.url = "https://artifactory.horey.com"
configuration.token = "token-horey"
jfrog_api = JFrogAPI(configuration=configuration)

reference = JFrogAPI.parse_image_reference("artifactory.horey.com/repo-horey/image-horey:3.12.12-jammy-horey")
tags = jfrog_api.get_docker_tags(reference["repo_key"], reference["image"])
newer = JFrogAPI.find_newer_tags(tags, reference["tag"])
apt = jfrog_api.get_image_apt_keys(reference["repo_key"], reference["image"], newer[0],
                                   key_ids=["0123456789ABCDEF"])
```

## MCP tools

| Tool | What it answers |
|------|-----------------|
| `list_configurations` | The configured Artifactory instances |
| `ping` | Connection, token, version, and whether the Docker v2 url scheme works for a repository |
| `list_repositories` | Repository keys, types (local, remote, virtual) and package types |
| `parse_image_reference` | `registry/repo_key/image:tag@digest` split into its parts |
| `list_docker_tags` | All tags of an image, optional substring / regex filter |
| `find_newer_docker_tags` | Tags shaped like a reference tag with a higher version, e.g. `3.12.13-jammy-horey` for `3.12.12-jammy-horey` |
| `list_docker_tags_by_modified` | Tags newest-first by push time (AQL), local or remote-cache repositories |
| `get_docker_tag_info` | Created / last modified (re-push) / last downloaded of a tag |
| `get_docker_manifest` | Manifest digest, config digest, layers; multi-arch lists resolved to a platform |
| `get_docker_blob` | A blob by digest, e.g. the config JSON |
| `get_image_config` | Image config of a tag: created, env, labels, build history |
| `list_blob_tar_entries` | Entries of a layer, filtered by path |
| `read_blob_tar_file` | Files of a layer: text, or parsed OpenPGP keys |
| `find_image_files` | Files of the merged image filesystem (whiteouts applied), with their layer |
| `get_image_apt_keys` | apt sources and trusted keys of an image, key expiry, where a given key id is |
| `inspect_pgp_key` | Key ids, fingerprints and expiry of an armored key, like `gpg --show-keys` |
| `get_file_info` | Storage info and download statistics of any item |
| `get_item_properties` | Properties of an item (scan, promotion, pipeline metadata) |
| `search_aql` | Any AQL query |

OpenPGP keys are parsed in Python (`pgp_keys.py`), `gpg` is not needed. Signatures are not verified:
the expiry is read from the newest self-signature of each key and subkey.

`find_image_files` and `get_image_apt_keys` stream every layer of the image (as much traffic as a pull);
`read_blob_tar_file` and `list_blob_tar_entries` stream one layer.

## Tests

Offline, the server is mocked:

```bash
cd jfrog_api/tests
../../build/_build/_venv/bin/python -m pytest -m unit .
```
