# Horey MCP

MCP server (streamable HTTP) exposing the tools of the installed horey packages to Claude Code
or any other MCP client.

The server has no tools of its own, except `mcp_list_packages` and
[`mcp_download_config_from_aws_secrets`](#configuration-files-from-aws-secrets-manager). On start it scans the installed `horey.*`
packages and loads the tools of every package having a `horey/<package_name>/mcp_tools.py` module,
then the tools of every installed [external plugin](#external-plugins).

A package can serve several configurations (environments) at once, e.g. dev, staging and production Jenkins
servers, or AWS environments in different regions. See [Multiple configurations](#multiple-configurations).

## Exposing tools from a horey package

Add `horey/<package_name>/mcp_tools.py` to the package, e.g. [jenkins_api](../jenkins_api/horey/jenkins_api/mcp_tools.py):

```python
"""
MCP tools of horey.jenkins_api
"""

from typing import TYPE_CHECKING, Any

from horey.jenkins_api.jenkins_api import JenkinsAPI
from horey.jenkins_api.jenkins_api_configuration_policy import JenkinsAPIConfigurationPolicy

if TYPE_CHECKING:
    from horey.mcp.mcp_tools_registry import MCPToolsRegistry


def register_mcp_tools(registry: "MCPToolsRegistry") -> None:
    """
    :param registry: passed in by horey.mcp
    """

    @registry.cached_per_configuration
    def jenkins_api(configuration_name: str | None) -> JenkinsAPI:
        return JenkinsAPI(registry.get_configuration(JenkinsAPIConfigurationPolicy, configuration_name))

    @registry.tool(read_only=True)
    def get_build(job_name: str, build_number: int, configuration_name: str | None = None) -> dict[str, Any]:
        """Get a Jenkins build: result (None while building), building, duration, url."""
        info = jenkins_api(configuration_name).server.get_build_info(job_name, build_number)
        return {"result": info["result"], "building": info["building"]}

    @registry.tool()
    def trigger_job(job_name: str, parameters: dict[str, str] | None = None,
                    configuration_name: str | None = None) -> int:
        """Trigger a Jenkins job. Returns the queue item id."""
        return jenkins_api(configuration_name).server.build_job(job_name, parameters or {})
```

Rules:

* The tool name is `<package_name>_<function name>`, e.g. `jenkins_api_get_build`.
* Every tool using the configuration takes `configuration_name: str | None = None` as its last parameter and passes
  it to the API factory. The registry then adds `<package_name>_list_configurations` and appends a
  `configuration_name` note to the tool description.
* The docstring is the tool description and the type hints are the input schema. Claude sees only these.
* `read_only=True` for tools which do not change anything. `destructive=True` for tools which delete,
  overwrite or run commands.
* The package does not import `horey.mcp` at run time (only under `TYPE_CHECKING`, for the type hint).
  `mcp_tools.py` is imported only by the MCP server, so it adds no dependencies to the package.
* Create the API object lazily (`@registry.cached_per_configuration`, one object per configuration):
  the configuration is read on the first tool call, a missing configuration fails that call, not the server start.
* Sync tools run in a worker thread, they do not block the server. Still, return fast:
  trigger and return an id, let Claude poll a status tool. Don't wait for builds inside a tool.
* Return small results: a few fields, the last N log lines. Not raw API responses.
* Exceptions are returned to Claude as the tool error text (`<ExceptionType>: <message>`):
  the MCP SDK hides the text of other exceptions, the registry re-raises them as `ToolError`.
* A package failing to load is logged and skipped, the others are served.

A package with many tools can use a `horey/<package_name>/mcp_tools/` package instead: its `__init__.py`
defines `register_mcp_tools(registry)`, e.g. [infrastructure_api](../infrastructure_api/horey/infrastructure_api/mcp_tools/__init__.py)
registers one tools class per API class (`EC2APIMCPTools`, `CloudwatchAPIMCPTools`, ...), imported statically.

Registry helpers:

| Helper | Use |
|--------|-----|
| `registry.get_configuration(PolicyClass, configuration_name=None)` | The package configuration policy, initialized from the configuration file. Default: the only one |
| `@registry.cached_per_configuration` | Decorator for the API factory: one API object per configuration. The factory gets the resolved file name, `None` if the package has no configurations |
| `registry.list_configurations()` | The package configuration file names |
| `registry.resolve_configuration_name(configuration_name)` | The name if it exists, the only one if `None`. Raises when it is unknown, or `None` while there are several |
| `registry.get_configuration_file_path(file_name=None)` | Path of another file (e.g. an SSH key) in the configurations directory, a file name, not a path. Default: the only package configuration |
| `registry.to_jsonable(obj)` | horey objects to JSON: `dict_src` if the object has it, otherwise the public attributes |

## External plugins

Any Python package outside horey can add tools to the server. It declares an entry point in the
`horey.mcp.plugins` group of its `pyproject.toml`, pointing at a `register_mcp_tools(registry)` function
with the same contract as a horey package's `mcp_tools.py`:

```toml
[project]
name = "plugin-horey"
version = "1.0.0"
dependencies = ["requests>=2"]

[project.entry-points."horey.mcp.plugins"]
plugin_horey = "plugin_horey.mcp_tools:register_mcp_tools"

[build-system]
requires = ["uv_build>=0.13.0,<0.14.0"]
build-backend = "uv_build"
```

* The entry point name (`plugin_horey`) is the plugin name: the tools are `plugin_horey_<function name>`, the
  configuration files `plugin_horey_configuration[_<suffix>].py|json`, as for horey packages.
* The name must be snake_case, must not be a horey package name and must be declared by a single installed
  distribution. Otherwise the plugin fails to load (logged and skipped, like a failing package).
* Every installed plugin is loaded, `HOREY_MCP_PACKAGES` filters horey packages only.
* The plugin does not depend on `horey.mcp`: import `MCPToolsRegistry` under `TYPE_CHECKING` only.
* Plugins run in the server process, with access to every configured credential, and share its environment:
  a plugin dependency can replace the version a horey package needs. Install trusted plugins only.

Installing plugins:

* Locally: `plugin_sources` (`HOREY_MCP_PLUGIN_SOURCES`) - anything `uv pip install` accepts: a directory with
  `pyproject.toml`, a git URL, a requirement. Installed with `uv pip install --python <server interpreter>` on
  server start, a failing source is logged and skipped. `uv` must be in `PATH`.

  ```bash
  make run_local HOREY_MCP_PLUGIN_SOURCES="/path/to/plugin-horey git+https://horey.com/org-horey/repo-horey.git"
  ```

* Docker: scripts, run during the image build. Pass a directory of `*.sh` scripts as the `plugin_scripts`
  build context. Every `*.sh` at its top runs in name order (`bash -euo pipefail`, a failure fails the build),
  with `uv` in `PATH` and `HOREY_MCP_PYTHON` set to the server interpreter. The whole directory is copied
  into the image, so a script can install plugin sources kept next to it:

  ```bash
  # /path/to/plugin_scripts/10_plugin_horey.sh
  uv pip install --python "${HOREY_MCP_PYTHON}" "$(dirname "$0")/plugin-horey"
  uv pip install --python "${HOREY_MCP_PYTHON}" "git+https://horey.com/org-horey/repo-horey.git"
  ```

  ```bash
  make run MCP_PLUGIN_SCRIPTS_DIR_PATH=/path/to/plugin_scripts
  # or: docker build -f mcp/docker/Dockerfile --build-context plugin_scripts=/path/to/plugin_scripts ...
  ```

  Without it, the empty [docker/plugin_scripts](docker/plugin_scripts) directory is used and no plugin is installed.

## Packages exposing tools

`github_api`, `jenkins_api`, `infrastructure_api`, `provision_constructor`, `azure_api`, `chronograf_api`, `deployer`,
`docker_api`, `git_api`, `grafana_api`, `influxdb_api`, `kubernetes_api`, `opensearch_api`, `pip_api`, `postgres_api`,
`redis_api`, `replacement_engine`, `selenium_api`, `slack_api`, `zabbix_api`, `snyk_api`, `azure_devops_api`, `confluence_api`, `jfrog_api`.
Call `mcp_list_packages` for the loaded packages and their tools.

What some of them need where the server runs:

| Package | Needs |
|---------|-------|
| `infrastructure_api` | AWS credentials in the container environment (`-e AWS_ACCESS_KEY_ID ...` or a role), `region` and `vpc_name` in its configuration. Secrets are read in `secrets_manager_region` (default: `region`): `infrastructure_api_get_secret` returns the value into the conversation, `infrastructure_api_download_secret_file` writes it to a 0600 file on the server host (in the container when run in docker) and does not return it. CloudWatch Logs: list log groups and streams, filter events by pattern and time range, tail a stream, run Logs Insights queries. Times are durations (`15m`, `2h`, `7d`) or ISO 8601. EC2 (`ec2_*`, in the environment VPC): list/get instances and security groups, start/stop/terminate instances, create security groups, rules, SSH keys and Ubuntu 24.04 instances. VPC flow logs (`ec2_*flow_log*`) of the VPC, its subnets and network interfaces: list/get, create (CloudWatch Logs needs `deliver_logs_permission_arn`, S3 and Firehose take an ARN), delete, generate the Athena integration CloudFormation template. Managed prefix lists (`ec2_*prefix_list*`) of the environment region: list/get (entries and the referencing security groups/route tables), create or update the entries (add only, or `declarative` to also remove), delete unreferenced customer managed lists. `infrastructure_api_cicd_run_remote_provision_constructor` runs a provision_constructor system function on an instance (by Name tag) over SSH, optionally via bastions; the SSH keys are read from secrets named as the key pairs, `bucket_name` (+ `bucket_path_prefix`) is the S3 directory the system function downloads its files from. Read-only AWS inspection tools (`elb_*`, `ecs_*`, `route53_*`, ...: find a service address, debug health, networking, IAM; `opensearch_*`: OpenSearch domain status and how long its updates took) never change anything or read data; the role needs `infrastructure_api/docs/aws_read_only_inspection_policy.json`, see `infrastructure_api/docs/aws_read_only_inspection_tools.md` |
| `github_api` | `owner` and `pat` in its configuration. Reading the GitHub Actions logs needs the Actions (read) permission of a fine-grained token, or the `repo` scope of a classic one. `github_api_analyze_workflow_run_failures`, `github_api_search_workflow_run_logs` and `github_api_get_job_log` return parts of the logs, `github_api_download_job_log` (text) and `github_api_download_workflow_run_logs` (zip) write them to a 0600 file on the server host (in the container when run in docker). `github_api_get_workflow_run_parameters` returns the step inputs (`with:`) a workflow run used, parsed from the step logs. Jenkins job parameters: `jenkins_api_get_job_info` (definitions) and `jenkins_api_get_build_parameters` (a build's values). Pick the GitHub/Jenkins server with `configuration_name` |
| `docker_api` | The Docker socket: `-v /var/run/docker.sock:/var/run/docker.sock`. No configuration file |
| `deployer`, `provision_constructor` | SSH private keys as files in the configurations directory, passed by file name. `provision_constructor` also needs `deployer` in `HOREY_MCP_PACKAGES` |
| `git_api` | Works on the single repository of its configuration, cloned inside the container |
| `selenium_api` | Chrome, which the image does not include |
| `pip_api` | Nothing: without a configuration it lists the server's own packages |
| `azure_devops_api` | `server_address`, `org_name`, `project_name`, `team_name`, `user` and `password` - a personal access token with the Work Items (Read) scope. The tools are read-only: search (filters or WIQL), read a work item with its description, links and comments, list the iterations |
| `confluence_api` | `url` (the site, e.g. `https://org-horey.atlassian.net`, used to fetch the cloudId), `user` (account email) and `token` - an API token. Pages are passed by id or url. `confluence_api_read_page` returns the body (storage XHTML by default, cut at `max_body_chars`), `confluence_api_download_attachment` writes the attachment to a 0600 file on the server host (in the container when run in docker) and does not return it |
| `jfrog_api` | `url` (e.g. `https://artifactory.horey.com`) and `token` - an access token, read-only is enough; one configuration per Artifactory instance. Optional `docker_v2_url_template` (default `{url}/artifactory/api/docker/{repo_key}/v2`, the repository path method), `user` (Docker token exchange) and `no_check_certificate` (`true` skips TLS certificate validation, e.g. a certificate issued for another host name). `jfrog_api_ping(repo_key=...)` checks the Docker url scheme. All tools are read-only and need no Docker daemon: tags (`find_newer_docker_tags`, `list_docker_tags_by_modified` via AQL), manifests, blobs, tag storage info and properties. `jfrog_api_find_image_files` and `jfrog_api_get_image_apt_keys` stream every layer of an image (as much traffic as a pull) and parse OpenPGP keys in Python (no `gpg` needed): apt sources, key ids, expiry |
| `slack_api` | `bearer_token` - the bot token of an INTERNAL (customer built) Slack app: Slack limits commercially distributed apps to 1 history request per minute. Scopes: `chat:write` and `chat:write.customize` to send, `channels:read` and `groups:read` to list and resolve channels, `channels:history` and `groups:history` to read; reinstall the app after adding scopes. Invite the app to every channel it reads (`/invite @<app>`). `readable_channels` enables reading: channel names or ids, `["*"]` for every channel the app is a member of; without it the read tools fail. Direct messages are never read. The read tools are read-only: `slack_api_check_connection` (the token and `readable_channels`, works when reading is disabled), `slack_api_list_channels`, `slack_api_get_channel_messages` (a time window newest first, `text_contains` filter), `slack_api_get_message` (one message by ts) and `slack_api_get_thread_replies`. `slack_api_send_message` returns the channel id and message ts: `slack_api_get_message` with them proves the message reached the channel. Without `bearer_token`, `webhook_url` sends only. See [slack_api](../slack_api/README.md) |

Tools which change data or run commands are marked destructive, e.g. `postgres_api_execute`, `redis_api_consume_stream`,
`git_api_checkout_remote`, `deployer_run_remote_command`. Claude Code asks before each call unless you allow them.

## Configuration

`MCPServerConfigurationPolicy`, from `--configuration_file_path` and/or `HOREY_MCP_*` environment variables
(the environment variables override the file). `make run` and `make run_local` pass
`<configurations_dir_path>/mcp_server_configuration.json` when it exists (`MCP_SERVER_CONFIGURATION_FILE_NAME`),
keep the non-secret settings there, e.g.:

```json
{
    "google_oauth_allowed_emails": ["user-horey@horey.com"]
}
```


| Attribute                 | Environment variable                | Default                          |
|---------------------------|-------------------------------------|----------------------------------|
| `host`                    | `HOREY_MCP_HOST`                    | `127.0.0.1` (`0.0.0.0` in docker) |
| `port`                    | `HOREY_MCP_PORT`                    | `8080`                           |
| `streamable_http_path`    | `HOREY_MCP_STREAMABLE_HTTP_PATH`    | `/mcp`                           |
| `configurations_dir_path` | `HOREY_MCP_CONFIGURATIONS_DIR_PATH` | `/opt/horey/mcp/configurations`  |
| `packages`                | `HOREY_MCP_PACKAGES`                | all, e.g. `jenkins_api,github_api` |
| `plugin_sources`          | `HOREY_MCP_PLUGIN_SOURCES`          | none, e.g. `/path/to/plugin-horey,git+https://...` |
| `allowed_hosts`           | `HOREY_MCP_ALLOWED_HOSTS`           | `127.0.0.1:*,localhost:*,[::1]:*` |
| `public_url`              | `HOREY_MCP_PUBLIC_URL`              | none, e.g. `https://mcp.horey.com` or `https://mcp.horey.com:1443` (the port when not 443). Required with Google or Okta OAuth |
| `auth_provider`           | `HOREY_MCP_AUTH_PROVIDER`           | derived: `google` when a Google client is configured, `okta` when `okta_client_id` is set, none otherwise. Both configured - the server does not start |
| `google_oauth_client_id`  | `HOREY_MCP_GOOGLE_OAUTH_CLIENT_ID`  | none - no authentication. See [Google OAuth](#google-oauth) |
| `google_oauth_client_secret` | `HOREY_MCP_GOOGLE_OAUTH_CLIENT_SECRET` | none |
| `google_oauth_allowed_emails` | `HOREY_MCP_GOOGLE_OAUTH_ALLOWED_EMAILS` | none, e.g. `user-horey@horey.com` |
| `google_oauth_allowed_domains` | `HOREY_MCP_GOOGLE_OAUTH_ALLOWED_DOMAINS` | none, e.g. `horey.com` |
| `google_oauth_open_bao_secret_path` | `HOREY_MCP_GOOGLE_OAUTH_OPEN_BAO_SECRET_PATH` | none, e.g. `project_horey`. See [Google OAuth client in OpenBao](#google-oauth-client-in-openbao) |
| `open_bao_address` | `HOREY_MCP_OPEN_BAO_ADDRESS` | `http://127.0.0.1:8200` (`make run`: `http://host.docker.internal:8200`) |
| `open_bao_token` | `HOREY_MCP_OPEN_BAO_TOKEN` | none |
| `open_bao_kv_mount` | `HOREY_MCP_OPEN_BAO_KV_MOUNT` | `secret` |
| `okta_issuer` | `HOREY_MCP_OKTA_ISSUER` | none, e.g. `https://org-horey.okta.com`. See [Okta OAuth](#okta-oauth) |
| `okta_client_id` | `HOREY_MCP_OKTA_CLIENT_ID` | none - no Okta login |
| `okta_client_secret` | `HOREY_MCP_OKTA_CLIENT_SECRET` | none |
| `okta_allowed_groups` | `HOREY_MCP_OKTA_ALLOWED_GROUPS` | none, e.g. `group-horey,group-horey-admins`. Required with Okta |
| `okta_scopes` | `HOREY_MCP_OKTA_SCOPES` | `openid,email,profile,groups,offline_access` |
| `okta_required_amr` | `HOREY_MCP_OKTA_REQUIRED_AMR` | none, e.g. `mfa` |
| `access_token_ttl_seconds` | `HOREY_MCP_ACCESS_TOKEN_TTL_SECONDS` | `3600` |
| `refresh_token_ttl_seconds` | `HOREY_MCP_REFRESH_TOKEN_TTL_SECONDS` | `2592000` (30 days) |

Package configurations are files in `configurations_dir_path` named `<package_name>_configuration.py`
or `<package_name>_configuration.json`, e.g. `jenkins_api_configuration.py`.

## Google OAuth

With `google_oauth_client_id` set, every MCP request needs a token: the clients log in with Google.
Without it the server has no authentication.

The server is the OAuth authorization server of its MCP clients (dynamic client registration, PKCE, its own
tokens), Google only logs the user in:

```
MCP client -> /authorize -> Google login -> /oauth/google/callback -> MCP client redirect_uri?code=<horey code>
MCP client -> /token -> horey access token -> /mcp
```

* After the login the server checks the Google ID token: issuer, audience, expiration, verified email.
  The email must be in `google_oauth_allowed_emails`, or the Google Workspace domain of the account (`hd` claim)
  in `google_oauth_allowed_domains`. At least one of them must be set, the server does not start otherwise.
  A gmail.com account never passes a domain check.
* `/health` and `/oauth/google/callback` do not need a token.
* The tokens are kept in memory: after a restart the clients log in again (Claude Code asks).
  A single server process only - several replicas need sticky sessions.
* The tools still run with the configured credentials, every allowed user can call every tool.

Google Cloud console, APIs & Services > Credentials > Create OAuth client ID:

* Application type: Web application.
* Authorized redirect URI: `<public_url>/oauth/google/callback`, e.g. `https://mcp.horey.com/oauth/google/callback`,
  or `http://localhost:8090/oauth/google/callback` locally. Google accepts public top level domains and localhost only:
  a private hosted zone works when its domain is a real one, `.internal` or `.local` do not.
* OAuth consent screen: Internal (Google Workspace) limits the login to your domain.

```bash
make run_local HOREY_MCP_PUBLIC_URL=http://localhost:8090 \
    HOREY_MCP_GOOGLE_OAUTH_CLIENT_ID=client-horey.apps.googleusercontent.com \
    HOREY_MCP_GOOGLE_OAUTH_CLIENT_SECRET=... \
    HOREY_MCP_GOOGLE_OAUTH_ALLOWED_DOMAINS=horey.com
claude mcp add --scope user --transport http horey http://localhost:8090/mcp
```

Then `/mcp` in Claude Code > horey > Authenticate opens the Google login in the browser.

### Google OAuth client in OpenBao

Instead of passing the client ID and secret, the server can read the client JSON downloaded from the Google Cloud console
from the local [OpenBao](../open_bao_api/README.md) on start. `google_oauth_open_bao_secret_path` set - the server reads
`<open_bao_kv_mount>/<path>` and sets `google_oauth_client_id` and `google_oauth_client_secret` from its `web`
(Web application client) or `installed` (Desktop app client) key, or from flat `client_id`/`client_secret` keys.
OpenBao must be unsealed, a failed read fails the server start.

Store the client JSON as is (its top level `web` key becomes the secret key) and create a read only token for the server:

```bash
cd open_bao_api
export BAO_TOKEN=<root token>
make put_secret_json SECRET_PATH=project_horey SECRET_FILE=/path/to/client_secret_horey.json
make create_ro_token SECRET_PATH=project_horey   # prints the token, policy project_horey-ro
```

The token is periodic: renew it within the period (`bao token renew`), or create a new one.

```bash
cd mcp
export HOREY_MCP_OPEN_BAO_TOKEN=<project_horey-ro token>
echo '{"google_oauth_allowed_emails": ["user-horey@horey.com"]}' > /opt/horey/mcp/configurations/mcp_server_configuration.json
make run_local HOREY_MCP_PUBLIC_URL=http://localhost:8090 \
    HOREY_MCP_GOOGLE_OAUTH_OPEN_BAO_SECRET_PATH=project_horey
```

`make run` (docker) passes the same variables and configuration file to the container, with OpenBao at
`http://host.docker.internal:8200`.

## Okta OAuth

With `okta_client_id` set (or `auth_provider` `okta`), every MCP request needs a token: the clients log in with
Okta, and only members of `okta_allowed_groups` get tokens. Configure Google or Okta, not both.

As with Google, the server is the OAuth authorization server of its MCP clients and Okta only logs the user in
(OIDC Authorization Code + PKCE, `horey.okta_api.okta_oidc.OktaOIDC`). Every horey token refresh refreshes the Okta
session too:

```
MCP client -> /authorize -> Okta login -> /oauth/okta/callback -> MCP client redirect_uri?code=<horey code>
MCP client -> /token -> horey access + refresh token -> /mcp
MCP client -> /token (refresh) -> Okta refresh, groups checked again -> new horey access + refresh token
```

The server checks the Okta ID token at the login and at every refresh:

* the signature against the Okta JWKS (RS256), `iss` (= `okta_issuer`), `aud` (= `okta_client_id`), `exp`, `iat`,
  and at the login the `nonce` of the authorization request;
* the login (`preferred_username`, or `email`) and the `groups` claim: at least one of `okta_allowed_groups`
  (exact, case-sensitive names). No groups claim - denied;
* optionally `amr`: at least one of `okta_required_amr`, e.g. `mfa`. MFA itself is enforced by the Okta sign-on
  policy.

The access tokens carry the user (`subject` = the login) and the claims `{"groups": [<matched allowed groups>],
"okta_sub": <Okta user id>}`. The Okta tokens never leave the server: they are kept in memory with the horey refresh
token and dropped with it. Revoking a horey token (`/revoke`) revokes the Okta refresh token too.

| Attribute | Environment variable | Value |
|-----------|----------------------|-------|
| `public_url` | `HOREY_MCP_PUBLIC_URL` | The URL the clients and the browser use, port included, e.g. `https://mcp.horey.com:1443`. The OAuth issuer, and the base of the Okta redirect URI |
| `auth_provider` | `HOREY_MCP_AUTH_PROVIDER` | `okta`, optional: derived from `okta_client_id` |
| `okta_issuer` | `HOREY_MCP_OKTA_ISSUER` | The org authorization server: the org URL, e.g. `https://org-horey.okta.com` |
| `okta_client_id` | `HOREY_MCP_OKTA_CLIENT_ID` | The Okta app client ID, e.g. `client-horey` |
| `okta_client_secret` | `HOREY_MCP_OKTA_CLIENT_SECRET` | The Okta app client secret. Never logged |
| `okta_allowed_groups` | `HOREY_MCP_OKTA_ALLOWED_GROUPS` | Required: comma separated Okta group names, e.g. `group-horey,group-horey-admins`. A name can't contain `,` |
| `okta_scopes` | `HOREY_MCP_OKTA_SCOPES` | Default `openid,email,profile,groups,offline_access`. `openid` and `groups` are required; without `offline_access` Okta returns no refresh token and the clients get no horey refresh token: they log in again when the access token expires |
| `okta_required_amr` | `HOREY_MCP_OKTA_REQUIRED_AMR` | Optional, e.g. `mfa` |

Okta Admin console, Applications > Create App Integration:

* OIDC - OpenID Connect, Web Application. Client authentication: client secret (`client_secret_basic`).
* Grant types: Authorization Code and Refresh Token. Require PKCE as additional verification.
* Sign-in redirect URI: `<public_url>/oauth/okta/callback`, e.g. `https://mcp.horey.com:1443/oauth/okta/callback`,
  or `http://localhost:8090/oauth/okta/callback` locally.
* Assignments: the allowed group(s) only. Okta then refuses the other users itself (the server answers the client
  `access_denied`); the group check of the server is a second, independent layer.
* Sign On > OpenID Connect ID Token > Groups claim filter, e.g. `groups` Equals `group-horey`. With the org
  authorization server the groups claim is in the ID token only.
* Refresh token: rotate the token after every use.

```bash
make run_local HOREY_MCP_PUBLIC_URL=http://localhost:8090 HOREY_MCP_AUTH_PROVIDER=okta \
    HOREY_MCP_OKTA_ISSUER=https://org-horey.okta.com HOREY_MCP_OKTA_CLIENT_ID=client-horey \
    HOREY_MCP_OKTA_CLIENT_SECRET=... HOREY_MCP_OKTA_ALLOWED_GROUPS=group-horey
claude mcp add --scope user --transport http horey http://localhost:8090/mcp
claude mcp login horey
```

Or `/mcp` in Claude Code > horey > sign in: the Okta login opens in the browser.

Limits:

* The tokens are kept in memory: a single server process (one replica); after a restart the clients sign in again.
* A refresh fails closed: when Okta is unreachable or answers an error, the client gets `invalid_grant` and signs in
  again.
* A user removed from the allowed groups, or deactivated in Okta, loses access at the next refresh: at most
  `access_token_ttl_seconds` later.

## Audit log

Every tool call writes one line: `MCP tool call: user=<login, or anonymous without a token> tool=<tool name>
result=ok|error duration_ms=<duration>`. Never the arguments nor the result.

## Multiple configurations

A package can have several configuration files: `<package_name>_configuration[_<suffix>].py|json`.
Put everything needed to tell the environments apart into the suffix, Claude chooses by the file name:

```
/opt/horey/mcp/configurations/
    jenkins_api_configuration_dev_horey.py
    jenkins_api_configuration_staging_horey.py
    jenkins_api_configuration_production_horey.json
    infrastructure_api_configuration_dev_horey_us_east_1.py
    infrastructure_api_configuration_production_horey_eu_west_1.py
```

* `<package_name>_list_configurations` returns the file names. The directory is read on each call,
  files added later are served without a restart.
* The tools take `configuration_name`, one of these file names.
* A single configuration is used when `configuration_name` is not passed, so single setups work as before.
* With several configurations, a call without `configuration_name` fails with the list of the names.
  The server never picks one by itself, and its instructions tell Claude to ask the user when the environment
  is not clear.
* Each configuration gets its own API object. `infrastructure_api` creates an `AWSAccount` per configuration,
  with the configuration region, so environments in different regions are served by the same server.

## Configuration files from AWS Secrets Manager

`mcp_download_config_from_aws_secrets` downloads a secret string into the configurations directory as a package
configuration file (0600), without returning the value into the conversation:

```
mcp_download_config_from_aws_secrets(secret_name="jenkins_api_configuration_dev.json", region="us-east-1")
mcp_download_config_from_aws_secrets(secret_name="org-horey/jenkins", region="us-east-1",
                                     file_name="jenkins_api_configuration_dev.json", overwrite=True)
```

* Exists when `horey.infrastructure_api` is installed: add `infrastructure_api` to `HOREY_MCP_PACKAGES`.
  It does not need an `infrastructure_api` configuration file.
* `file_name` default: the last segment of `secret_name` without the prefix before `<package_name>_configuration`
  of a loaded package, e.g. secret `project_horey_jenkins_api_configuration.json` is saved as
  `jenkins_api_configuration.json`. A file name only, not a path.
* An existing file is replaced only with `overwrite`. The package tools which already used a replaced
  configuration keep its old values until the server restarts. A new file is served without a restart.
* AWS credentials: the server environment (`make run` passes the `AWS_*` variables of the calling shell, ECS - the task
  role, which needs `secretsmanager:GetSecretValue`).

## Run in docker

```bash
cd mcp
make run HOREY_MCP_PACKAGES="jenkins_api github_api"
make claude_add
```

* Only the packages in `HOREY_MCP_PACKAGES` (and their dependencies) are installed in the image.
* `/opt/horey/mcp/configurations` on the host is mounted into the container, writable for
  [`mcp_download_config_from_aws_secrets`](#configuration-files-from-aws-secrets-manager).
* The server is published on `127.0.0.1:8090` only. Without [Google OAuth](#google-oauth) or [Okta OAuth](#okta-oauth) it has no authentication:
  anything able to reach the port can call every tool with the configured credentials.

`make claude_add` runs:

```bash
claude mcp add --scope user --transport http horey http://localhost:8090/mcp
```

Check with `claude mcp list`, or `/mcp` inside Claude Code.

## Run in AWS ECS

`horey.infrastructure_api.ai_api.AIAPI.provision_ecs_mcp` provisions the server as a Fargate service, the way
`CICDAPI.provision_jenkins_master` provisions Jenkins, in the same cluster:

```python
configuration = AIAPIConfigurationPolicy()
configuration.mcp_packages = ["infrastructure_api", "github_api"]
configuration.mcp_plugin_scripts_dir_path = "/path/to/plugin_scripts"  # optional, see External plugins
ai_api = InfrastructureAPI.get_ai_api(configuration, environment_api)
ai_api.provision_ecs_mcp("mcp", task_role_policies=[...])
```

* The image is built from the horey repository (`branch_name`), with `horey.mcp`, `mcp_packages` and the plugins
  of the plugin scripts.
* Private only: behind the environment private load balancer, `https://mcp.<private hosted zone>/mcp`.
  Without Google or Okta OAuth the server has no authentication, anything reaching the address can call every tool.
* [Google OAuth](#google-oauth): set `mcp_google_oauth_client_id`, `mcp_google_oauth_client_secret_name`
  (a Secrets Manager secret in the environment region holding the client secret as a plain string, injected by ECS,
  the execution role may read it) and `mcp_google_oauth_allowed_emails` and/or `mcp_google_oauth_allowed_domains`.
  `public_url` is `mcp_public_url`, default `https://mcp.<private hosted zone>`, the Google redirect URI
  `<public_url>/oauth/google/callback`.
* [Okta OAuth](#okta-oauth): set `mcp_okta_issuer` (e.g. `https://org-horey.okta.com`), `mcp_okta_client_id`,
  `mcp_okta_client_secret_name` (a Secrets Manager secret in the environment region holding the Okta client secret as
  a plain string, injected by ECS as `HOREY_MCP_OKTA_CLIENT_SECRET`, the execution role may read it) and
  `mcp_okta_allowed_groups`, optionally `mcp_okta_required_amr`. The Okta redirect URI is
  `<public_url>/oauth/okta/callback`. Google and Okta together are refused.
* `mcp_public_url`: the URL the clients and the browser reach the server by, port included when not 443, e.g.
  `https://mcp.horey.com:1443` when the clients go through a forwarder. OAuth works only when it is exactly that URL:
  it is the issuer, the resource metadata and the redirect URI base. Its host and port are added to the allowed
  hosts. Default `https://mcp.<private hosted zone>`.
* One replica: the OAuth tokens live in the server process.
* `/opt/horey/mcp/configurations` is the `/configurations` directory of an EFS volume (`fs_<level>-<name>-mcp`),
  through the access point `acp_<level>-<name>-mcp`: put the package configuration files
  there, e.g. with `aws ecs execute-command`. Files added later are served without a restart.
* The tools access AWS with the task role `role_<level>_mcp`: `task_role_policies` and
  `task_role_managed_policies_arns`. Default - ECS exec only, AWS tools get AccessDenied.
* The load balancer health check is `GET /health`.

## Run without docker

```bash
cd mcp
make run_local HOREY_MCP_PACKAGES="jenkins_api"
```
