# Local OpenBao (open source fork of HashiCorp Vault) for personal secrets storage.
FROM openbao/openbao:2.4.1

COPY config.hcl /openbao/config/config.hcl

# Docker Desktop on macOS does not allow chown on bind mounts, and the image entrypoint fails on it
# (set -e). Docker Desktop maps the container's writes to the host user, OpenBao can write without it.
ENV SKIP_CHOWN=1

# Data lives in /openbao/file, mount the host data dir there.
VOLUME /openbao/file

EXPOSE 8200

# The image entrypoint turns "server" into "bao server -config=/openbao/config".
CMD ["server"]
