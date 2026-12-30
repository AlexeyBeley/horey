#!/bin/bash
# Container entry point. All the configuration comes from GITHUB_UI_* environment variables.
set -euo pipefail
exec python -m horey.github_ui.server
