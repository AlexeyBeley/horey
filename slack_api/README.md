# horey.slack_api

Sends Slack messages and reads Slack channels:

* `SlackAPI.send_message(SlackMessage)`: with a Slack app bot token (`chat.postMessage`) or an incoming webhook.
  With the bot token it returns `{"channel": <channel id>, "ts": <message ts>}`, the proof the message was posted.
* Read methods, limited to the channels of `readable_channels`: `auth_test`, `list_member_channels`,
  `resolve_channel`, `get_history`, `scan_history`, `get_replies`, `get_message`, `permalink`.
* MCP tools for the horey MCP server (`horey.mcp`): send a message, then check that it reached the channel.

`SlackMessage` builds Block Kit messages: header, section and divider blocks, plus attachments.

## Configuration

`SlackAPIConfigurationPolicy`, from a `.py` or `.json` file. For the MCP server: `slack_api_configuration.json`
(or `slack_api_configuration_<suffix>.json`, one per Slack app) in its configurations directory.

| Key | Value |
|-----|-------|
| `bearer_token` | The bot token of a Slack app (`xoxb-...`). Needed to read and to get the posted message ts |
| `webhook_url` | An incoming webhook URL, used to send when there is no `bearer_token`. Send only, returns no ts. A secret: it is never logged |
| `readable_channels` | The channels that may be read: names (a leading `#` is dropped) or ids, matched by id or by name (case-insensitive). `["*"]`: every public and private channel the app is a member of. Not set (the default): reading is disabled, the read tools fail. A single string is a list of one |

```json
{
    "bearer_token": "xoxb-token-horey",
    "readable_channels": ["channel-horey", "C0HOREY0002"]
}
```

```python
class ConfigValues:
    """
    Main class
    """

    bearer_token = "xoxb-token-horey"
    readable_channels = ["*"]


def main():
    """
    Standard

    :return:
    """
    return ConfigValues()
```

Existing configuration files (`bearer_token`, `webhook_url`) keep working unchanged, with reading disabled.
Configuration files reject unknown keys: install horey.slack_api 1.1.0 or later before adding `readable_channels`.

`readable_channels` is enforced by `SlackAPI` itself (every read method checks it), not only by the MCP tools.
Direct messages (im, mpim) are never listed nor read.

## Slack app

Use an INTERNAL (customer built) Slack app, not a commercially distributed one: see the rate limits below.
A separate reader app for the MCP server keeps the token of the alert lambdas send only.

Bot token scopes:

| Use | Scopes |
|-----|--------|
| Send | `chat:write`, and `chat:write.customize` for the username and icon_emoji `SlackMessage` sets |
| List and resolve channels | `channels:read`, `groups:read` |
| Read messages | `channels:history`, `groups:history` |
| `auth.test` | none |

Do not request `im:*`, `mpim:*` or `search:read`. Adding scopes requires reinstalling the app to the workspace.
Invite the app to every channel it reads: `/invite @<app>`.

## MCP tools

Times are durations before now (`15m`, `2h`, `7d`) or ISO 8601 (UTC when no offset). Channels are ids
(`C0HOREY0001`) or names (`#channel-horey`). Messages come newest first, as `{ts, time, author, is_bot, subtype, text,
thread_ts, reply_count, permalink}`: the text is flattened from the blocks and attachments, email addresses, URL
credentials, secret URL parameters, Slack tokens and webhook URLs are redacted, and it is cut at 1500 characters.
Results are capped at 20000 characters (`"truncated": true`).

| Tool | Example | Returns |
|------|---------|---------|
| `slack_api_send_message` | `slack_api_send_message(channel="#channel-horey", header="Deployed", text="service-horey 1.2.3", links={"Build": "https://horey.com/build-horey"})` | `{"channel": "C0HOREY0001", "ts": "1767225600.000100", "permalink": ...}`. With a webhook: `{"sent": true, "channel": null, "ts": null}` |
| `slack_api_check_connection` | `slack_api_check_connection()` | team, team_id, url, user_id, bot_id and `readable_channels` (or `"disabled"`). Works when reading is disabled |
| `slack_api_list_channels` | `slack_api_list_channels(name_contains="alerts")` | The readable member channels: `{id, name, is_private, is_archived}`, sorted by name |
| `slack_api_get_channel_messages` | `slack_api_get_channel_messages(channel="#channel-horey", start_time="15m", text_contains="SIMULATION")` | `channel`, `start_time`, `end_time`, `messages`, `scanned`, `complete`. `complete: false`: continue with `end_time=next_end_time` |
| `slack_api_get_message` | `slack_api_get_message(channel="C0HOREY0001", ts="1767225600.000100")` | `{"found": true, "channel": ..., "message": ...}`, or `found: false` with a hint (a deleted message, a thread reply or a wrong ts) |
| `slack_api_get_thread_replies` | `slack_api_get_thread_replies(channel="#channel-horey", thread_ts="1767225600.000100")` | The parent first, then the replies oldest first, and `complete` |

The read tools are read-only. "Did the alert reach Slack?": `slack_api_send_message` returns the channel and ts,
`slack_api_get_message` with them confirms the message is in the channel. For a message posted by someone else, e.g. an
alert lambda: `slack_api_get_channel_messages(channel="#channel-horey", start_time="15m", text_contains="FIRING")`.

`get_channel_messages` reads at most 2000 messages per call: with `text_contains` in a busy channel, continue with
`end_time=next_end_time` until `complete` is true.

## Rate limits

* HTTP 429 is retried after its `Retry-After` header, each sleep capped at 30 seconds, 3 attempts in total, then
  `SlackAPIError` `ratelimited`. A 429 is retried for `chat.postMessage` too: Slack did not process the request.
* Reads (`conversations.history`, `conversations.replies`, `users.conversations`) are Tier 3: about 50+ requests per
  minute, up to 999 messages per request (`get_history` and the tools ask for 200).
* Since 2025-05-29, Slack limits `conversations.history` and `conversations.replies` to 1 request per minute and
  15 messages per request for COMMERCIALLY DISTRIBUTED apps not approved for the Slack Marketplace, and since
  2026-03-03 for their existing installs too. INTERNAL, customer built apps are exempt. Use an internal app for the
  MCP server: with a restricted app the tools still work, only very slowly.
  See https://docs.slack.dev/changelog/2025/05/29/rate-limit-changes-for-non-marketplace-apps/,
  https://docs.slack.dev/changelog/2025/06/03/rate-limits-clarity/ and
  https://api.slack.com/methods/conversations.history.

## Errors

Every Web API call raises `SlackAPIError` when Slack does not succeed. Slack answers HTTP 200 to failures too, with
`{"ok": false, "error": "not_in_channel"}`: `"ok"` is always checked, HTTP 200 alone is never a success.

* `error`: Slack's error code (`not_in_channel`, `channel_not_found`, `missing_scope`, `invalid_auth`,
  `ratelimited`, ...), `http_<status>`, `timeout` or `connection_error`. For a webhook: its error body
  (`channel_not_found`, `invalid_token`, ...).
* `method`, `status_code`, `needed` and `provided` (missing_scope), `retry_after` (ratelimited).
* `str()` is one line saying what to do, e.g.
  `Slack conversations.history failed: missing_scope (needed: channels:history, provided: chat:write). Add the scope to the Slack app and reinstall it to the workspace.`
  It never contains the token, the request headers, message bodies nor the webhook URL.
* Reads are retried twice (after 1 then 2 seconds) on connection errors, timeouts and HTTP 5xx. `chat.postMessage`
  and webhooks are not: the message may have been posted already, a retry could post it twice.

Since 1.1.0 send failures raise: before, a failed `chat.postMessage` (HTTP 200 with `"ok": false`) was reported as
sent. Callers relying on silent failures now get the exception.

## horey.alert_system

The alert lambda sends through `SlackAPI.send_message` (`notification_channel_slack.py`, horey.alert_system 2.0.13
or later). A failed send is reported once to the alert system monitoring channel with the Slack error code and the
destination channel, the remaining destination channels are still sent, and the first failure is raised.

The SNS to Lambda invocation is asynchronous: AWS retries a failed invocation up to 2 more times. The channels that
succeeded on the first attempt may then get the message again (duplicates).

## Tests

Offline, from the horey repository root:

```bash
PYTHONPATH=slack_api:mcp:alert_system build/_build/_venv/bin/python -m pytest -m unit \
  slack_api/tests/test_slack_api_transport.py slack_api/tests/test_mcp_formatting.py slack_api/tests/test_mcp_tools.py
```

`test_slack_api_live.py` sends a message to a test channel and reads it back, with the configuration of the ignore
directory (`slack_api_configuration_values.py` and `slack_api_mock_values.py`). Run it only explicitly, with
`-m slack_live`. `test_slack_api.py` needs the ignore directory at import.
