# OpenBao local vault

Runs OpenBao (open source fork of HashiCorp Vault) in Docker. Data is stored on the host in
`/opt/horey/open_bao`, so it survives container removal. The API listens on `http://127.0.0.1:8200`.

## Prerequisites (macOS, Docker Desktop)

Add `/opt/horey` under Docker Desktop -> Settings -> Resources -> File sharing, then "Apply & restart".

The image sets `SKIP_CHOWN=1`: Docker Desktop does not allow chown on bind mounts, the OpenBao entrypoint
would fail on it with `chown: /openbao/file: Operation not permitted`.

## Build and run

```bash
make build_image
make run_container
make stop_container     # removes the container, data stays in /opt/horey/open_bao
```

## First start: initialize

```bash
docker exec -it horey-open-bao bao operator init -address=http://127.0.0.1:8200 -key-shares=1 -key-threshold=1
```

Store the unseal key and the root token somewhere safe, they are shown only once.

## After every container start: unseal

```bash
docker exec -it horey-open-bao bao operator unseal -address=http://127.0.0.1:8200
```

## Usage

```bash
docker exec -it -e BAO_TOKEN=<root token> horey-open-bao \
    bao secrets enable -address=http://127.0.0.1:8200 -path=secret kv-v2

curl -s -H "X-Vault-Token: <token>" \
    -X POST -d '{"data": {"token": "token_horey"}}' \
    http://127.0.0.1:8200/v1/secret/data/project_horey

curl -s -H "X-Vault-Token: <token>" http://127.0.0.1:8200/v1/secret/data/project_horey
```

The UI is available at http://127.0.0.1:8200/ui.

## Python API

`horey.open_bao_api` reads KV v2 secrets:

```python
from horey.open_bao_api.open_bao_api import OpenBaoAPI
from horey.open_bao_api.open_bao_api_configuration_policy import OpenBaoAPIConfigurationPolicy

configuration = OpenBaoAPIConfigurationPolicy()
configuration.token = "token_horey"  # or HOREY_OPEN_BAO_TOKEN with configuration.init_from_environ()
secret = OpenBaoAPI(configuration).get_kv_secret("project_horey")  # {"token": "token_horey"}
```

Errors (`OpenBaoAPIError`) name the likely cause: wrong token or policy (403), wrong path (404), sealed (503).

Tests: `build/_build/_venv/bin/python -m pytest open_bao_api/tests`
