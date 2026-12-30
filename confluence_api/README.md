# horey.confluence_api

Confluence Cloud API client.

## Configuration

| Key     | Description                                              |
|---------|----------------------------------------------------------|
| `url`   | Site url, e.g. `https://org-horey.atlassian.net`         |
| `user`  | Atlassian account email, e.g. `user-horey@horey.com`     |
| `token` | Atlassian API token                                      |

`url` is only used to fetch the site's `cloudId` from `{url}/_edge/tenant_info`.
All other requests go to `https://api.atlassian.com/ex/confluence/{cloudId}` with basic auth (`user`, `token`).

## Usage

```python
from horey.confluence_api.confluence_api import ConfluenceAPI
from horey.confluence_api.confluence_api_configuration_policy import ConfluenceAPIConfigurationPolicy

configuration = ConfluenceAPIConfigurationPolicy()
configuration.url = "https://org-horey.atlassian.net"
configuration.user = "user-horey@horey.com"
configuration.token = "token-horey"

confluence_api = ConfluenceAPI(configuration=configuration)
file_path = confluence_api.download_attachment("123456", "file-horey.pdf", "/tmp/confluence")
```
