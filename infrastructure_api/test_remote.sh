#!/usr/bin/env bash
{ set +xvueET +o pipefail; trap - ERR DEBUG RETURN; } 2>/dev/null
# Copy a local file to a remote host over SSH, into /tmp/sec.
#
# Usage: ./scp_to_remote.sh <local_file_path>
#
# The remote host is resolved from the SSH profile (Host entry) in ~/.ssh/config.
# The script is silent regardless of caller shell flags (-x, -v, -e, ...) and
# prints only "success" or "fail" at the end.

# Keep the original stdout on fd 3 for the final status; silence everything else.
exec 3>&1 >/dev/null 2>&1

SSH_PROFILE="host-horey"   # placeholder: Host entry name from ~/.ssh/config
REMOTE_DIR="/tmp/sec"
SSH_OPTS=(-q -F ~/.ssh/config -o BatchMode=yes)

fail() {
    echo "fail" >&3
    exit 1
}

[[ $# -eq 1 ]] || fail
LOCAL_FILE="$1"
[[ -f "${LOCAL_FILE}" ]] || fail

ssh "${SSH_OPTS[@]}" "${SSH_PROFILE}" "mkdir -p '${REMOTE_DIR}'" </dev/null || fail
scp "${SSH_OPTS[@]}" "${LOCAL_FILE}" "${SSH_PROFILE}:${REMOTE_DIR}/" </dev/null || fail

echo "success" >&3
