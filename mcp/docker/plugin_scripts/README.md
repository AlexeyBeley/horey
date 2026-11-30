# MCP plugin scripts

Default (empty) `plugin_scripts` build context of [the Dockerfile](../Dockerfile).
Keep plugin scripts out of the repository: pass your own directory with
`docker build --build-context plugin_scripts=<directory>` or `make run MCP_PLUGIN_SCRIPTS_DIR_PATH=<directory>`.

Every `*.sh` file at the top of the directory runs in name order during the image build
(`bash -euo pipefail`), with `uv` in `PATH` and `HOREY_MCP_PYTHON` set to the server interpreter:

```bash
# 10_plugin_horey.sh
uv pip install --python "${HOREY_MCP_PYTHON}" "$(dirname "$0")/plugin-horey"
uv pip install --python "${HOREY_MCP_PYTHON}" "git+https://horey.com/org-horey/repo-horey.git"
```
