# horey.okta_api

Read-only access to Okta, for any Okta org:

* `OktaAPI`: the Okta management API (`https://<org>/api/v1`): users, groups, group membership, applications and
  their assignments, the System Log. GET requests only, with an API token or an OAuth 2.0 API service app.
* `OktaOIDC`: a generic async OpenID Connect client (Authorization Code + PKCE, ID token validation against the
  JWKS, refresh, revocation, userinfo). Needs no Okta admin permission: it is the login side of an Okta app.
* MCP tools for the horey MCP server (`horey.mcp`): read-only Okta lookups.
* `okta_api_actor.py`: the same lookups on the command line, printed as JSON.

## Configuration

`OktaAPIConfigurationPolicy`, from a `.py` or `.json` file, or from `HOREY_OKTA_API_<KEY>` environment variables.
For the MCP server: `okta_api_configuration.json` (or `okta_api_configuration_<suffix>.json`, one per Okta org) in
its configurations directory.

| Key | Value |
|-----|-------|
| `org_url` | Required. The org URL, `https://<host>[:<port>]` without a path, e.g. `https://org-horey.okta.com`. A trailing `/` is stripped |
| `api_token` | An Okta API token, sent as `Authorization: SSWS <token>`. A secret |
| `client_id` | The client ID of an OAuth 2.0 API service app |
| `private_key` | The PEM private key text of the service app. A secret |
| `private_key_file_path` | The path to the PEM private key file of the service app, instead of `private_key`. Read on the first token request |
| `private_key_id` | The `kid` of the service app public key registered in Okta, sent in the client assertion header. Optional |
| `scopes` | The scopes the service app token is requested with. Default `["okta.users.read", "okta.groups.read", "okta.apps.read", "okta.logs.read"]`. A comma or space separated string is accepted |
| `request_timeout_seconds` | The timeout of every HTTP request. Default 60 |

Exactly one auth mode must be configured, `OktaAPI` refuses anything else:

* `api_token` mode: `api_token` only.
* `service_app` mode: `client_id` and exactly one of `private_key` / `private_key_file_path` (`private_key_id`
  optional). Client credentials grant with `private_key_jwt` client authentication against
  `{org_url}/oauth2/v1/token`. The access token is cached until 60 seconds before it expires.

Configuration files reject unknown keys: `ConfigurationPolicy.init_from_dictionary` raises
`ValueError: No attribute found with name _<key>` for a key that is not in the table.

```json
{
    "org_url": "https://org-horey.okta.com",
    "api_token": "token-horey"
}
```

The `.py` form sets the keys as instance attributes: the loader reads `main().__dict__`, class attributes are not
in it.

```python
class ConfigValues:
    """
    Main class
    """

    def __init__(self):
        self.org_url = "https://org-horey.okta.com"
        self.client_id = "0oaHOREY000000000009"
        self.private_key_file_path = "/horey/okta_api_private_key.pem"
        self.private_key_id = "kid-horey"


def main():
    """
    Standard

    :return:
    """
    return ConfigValues()
```

## Okta setup

Use one of:

* **API token.** Created by an admin who has the Read-Only Administrator role (Security > API > Tokens): the token
  has the permissions of its creator. Okta expires tokens after 30 days of non-use.
* **API Services app** (Applications > Create App Integration > API Services):
  * Client authentication: Public key / Private key. Add the public key; its key ID goes to `private_key_id`.
  * Okta API Scopes: grant `okta.users.read`, `okta.groups.read`, `okta.apps.read` and `okta.logs.read`.
  * Admin roles: assign the Read-Only Administrator role to the app.
  * Disable "Require Demonstrating Proof of Possession (DPoP) header in token requests": DPoP is not supported yet.
    With DPoP required, Okta rejects the token request (`invalid_dpop_proof`) and `OktaAPIError` says to disable it.

## OktaAPI

| Method | Request |
|--------|---------|
| `check_connection()` | `GET /api/v1/groups?limit=1`: `{"org_url", "auth_mode", "ok": True, "scopes"}` (scopes in `service_app` mode) |
| `list_users(query, search, filter_expression, max_items)` | `GET /api/v1/users`. `query` (`q`) and `search` can not be combined |
| `get_user(user)` | `GET /api/v1/users/{id or login}` (URL encoded) |
| `list_user_groups(user_id)` | `GET /api/v1/users/{id}/groups` |
| `list_groups(query, search, max_items)`, `get_group(group_id)` | `GET /api/v1/groups[/{id}]` |
| `find_groups_by_name(name)`, `resolve_group(group)` | `search=profile.name eq "<name>"`, exact case-sensitive match. `resolve_group` takes an id or a name and fails on unknown or duplicate names |
| `list_group_users(group_id, max_items, status)` | `GET /api/v1/groups/{id}/users` |
| `is_user_in_group(user, group)` | Scans the user's groups (cheaper than the members of a big group): `(user, group, is_member)` |
| `list_apps(query, include_inactive, max_items)`, `get_app(app_id)`, `resolve_app(app)` | `GET /api/v1/apps[/{id}]`, ACTIVE apps unless `include_inactive`. `resolve_app` takes an id or an exact label / name |
| `list_app_group_assignments(app_id)`, `list_app_user_assignments(app_id, max_items, scope)` | `GET /api/v1/apps/{id}/groups`, `/users` |
| `list_log_events(since, until, filter_expression, query, max_items, sort_order)` | `GET /api/v1/logs`, `until` always sent (bounded, never a poll) |
| `paginate(path, params, max_items)` | Follows `Link: <...>; rel="next"`, at most 10000 items, stops on an empty page |

The objects (`OktaUser`, `OktaGroup`, `OktaApplication`, `OktaLogEvent` in `okta_objects.py`) are thin read-only
models. `OktaApplication` never holds a client secret, a password or a private key: every key whose name contains
`secret`, `password` or `private` is dropped, at any level.

## MCP tools

Every tool is read-only (`readOnlyHint`), takes `configuration_name` and caps its result at 20000 characters
(`"truncated": true`, also set when more items existed than `limit`). Users are summarized as
`{id, login, email, name, status, title, department, last_login}`: no phone numbers, addresses, managers, employee
numbers or custom profile attributes.

| Tool | Purpose | Limit |
|------|---------|-------|
| `okta_api_check_connection` | Test the credentials: org_url, auth_mode, ok, scopes | |
| `okta_api_list_users` | `query` (name / email prefix), or `search` (Okta expression) and `status` | 1-500 |
| `okta_api_get_user` | A user by id or login, with the lifecycle times | |
| `okta_api_list_user_groups` | The groups of a user | 1-1000 |
| `okta_api_list_groups` | `query` (name prefix) or `group_type` (OKTA_GROUP, APP_GROUP, BUILT_IN) | 1-1000 |
| `okta_api_list_group_members` | The members of a group (id or exact name), optional `status` filter | 1-1000 |
| `okta_api_check_user_in_group` | `is_member` of a user in a group | |
| `okta_api_list_apps` | Applications, ACTIVE unless `include_inactive` | 1-500 |
| `okta_api_get_app` | An application by id or exact label / name, with its OAuth client settings, never secrets | |
| `okta_api_list_app_assignments` | The assigned groups and the directly assigned users of an application | 1-500 |
| `okta_api_search_system_log` | System Log events between `since` and `until` (`15m`, `2h`, `7d` or ISO 8601), `filter`, `query` | 1-1000 |

No tool writes to Okta.

## Command line

```bash
python okta_api_actor.py --action list_groups --configuration_file_path okta_api_configuration.json --query group-horey
```

Actions: `check_connection`, `list_users [--query] [--search] [--limit]`, `get_user --user`, `user_groups --user`,
`list_groups [--query] [--search] [--limit]`, `group_members --group`, `check_membership --user --group`,
`list_apps [--query] [--include_inactive true|false]`, `app_assignments --app`,
`logs [--since 24h] [--until ""] [--filter] [--limit]`. Each prints one JSON line, with the MCP tool summaries.

## OktaOIDC

For a web app logging users in with Okta (e.g. the horey MCP server). The issuer is the org URL for the org
authorization server, `<org URL>/oauth2/<id>` for a custom one.

```python
from horey.okta_api.okta_oidc import OktaOIDC, OktaOIDCError, generate_nonce, generate_pkce_pair, generate_state


async def login_example():
    async with OktaOIDC("https://org-horey.okta.com", "0oaHOREY000000000009", "client-secret-horey") as oidc:
        await oidc.discover()

        # 1. Redirect the browser. Keep state, nonce and the PKCE verifier in the server side session.
        pkce, state, nonce = generate_pkce_pair(), generate_state(), generate_nonce()
        url = await oidc.build_authorization_url("https://horey.com/callback",
                                                 ["openid", "profile", "email", "groups", "offline_access"],
                                                 state, nonce, pkce.challenge)

        # 2. On the callback: check state, exchange the code, validate the ID token.
        tokens = await oidc.exchange_code("code-horey", "https://horey.com/callback", pkce.verifier)
        claims = await oidc.validate_id_token(tokens.id_token, nonce=nonce)

        # 3. Refresh. refresh_token is None when Okta did not rotate it: keep the old one.
        try:
            refreshed = await oidc.refresh(tokens.refresh_token)
        except OktaOIDCError as error:
            if error.is_invalid_grant:
                ...  # expired or revoked: log in again
            raise

        # 4. Log out.
        await oidc.revoke(refreshed.refresh_token or tokens.refresh_token)
        return url, claims
```

* `token_endpoint_auth_method`: `client_secret_basic` (default), `client_secret_post`, `private_key_jwt`
  (`private_key_pem`, `private_key_id`) or `none` (public client, PKCE only).
* Discovery is fetched once. Its `issuer` must equal the configured issuer exactly and every endpoint must be https.
* `validate_id_token` verifies the RS256 signature against the JWKS (never `none` nor HS*), `iss`, `aud`, `azp`
  (several audiences), `exp`, `iat`, `nbf`, `nonce` and `auth_time` with `max_age_seconds`, with 60 seconds of
  leeway. An unknown `kid` refetches the JWKS once (key rotation), at most every 60 seconds. The JWKS is cached for
  an hour. Discovery and JWKS fetches run under asyncio locks: concurrent logins fetch once.
* `exchange_code` does not validate the ID token: call `validate_id_token` explicitly.
* Errors raise `OktaOIDCError(error, description, status_code)`: the OAuth error code (`invalid_grant`, ...) or
  `invalid_id_token`, `discovery_failed`, `jwks_failed`, `token_request_failed`, `revocation_not_supported`, ...

## Rate limits, retries, errors

* HTTP 429: sleeps until `X-Rate-Limit-Reset` (between 1 and 60 seconds, 1 without the header), 3 attempts in total.
* Connection errors, timeouts and HTTP 5xx: retried after 1 then 2 seconds. Every management call is a GET, retrying
  is safe.
* HTTP 401 in `service_app` mode: the cached token is dropped and the request retried once with a new token.
* Other errors raise `OktaAPIError`: `method`, `path` (without the query string), `status_code`, `error_code` (Okta
  `errorCode` like `E0000007`, an OAuth error like `invalid_client`, `http_<status>`, `timeout`,
  `connection_error`), `error_summary`, `error_id`, `error_causes`, `retry_after`. `str()` is one line with a hint,
  e.g. `Okta GET /api/v1/groups/00gHOREY000000000001 failed: E0000007 Not found: Resource not found (HTTP 404). Check the id, login or name.`
* A `Link: rel="next"` outside `{org_url}/api/v1` is refused: a forged header can't send the token elsewhere.

Never logged, raised, returned by a tool nor in a `repr()`: the API token, the private key, client secrets, client
assertions, authorization codes, PKCE verifiers, and access, refresh and ID tokens. Query strings (search
expressions can contain user data) are not logged nor put in error messages. Exceptions of `requests` and `httpx`
are not chained (`from None`).

## Tests

Offline, from the horey repository root:

```bash
PYTHONPATH=okta_api:mcp build/_build/_venv/bin/python -m pytest -m unit okta_api/tests -v
```

`test_mcp_tools.py` needs `horey.mcp` (and the `mcp` SDK it brings). `test_okta_api_live.py` calls the real Okta
API, GET requests only, with the configuration of the ignore directory (`../ignore` next to the horey repository):
`okta_api_configuration_values.py`, and optionally `okta_api_mock_values.py` whose `main()` returns
`{"user": <login>, "group": <group name>}` for the membership check. Run it only explicitly:

```bash
build/_build/_venv/bin/python -m pytest -m okta_live okta_api/tests -v -s
```
