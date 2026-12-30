# Horey MCP server image. Same layout as github_ui/docker/Dockerfile: the required horey packages are resolved
# recursively from the pyproject.toml files and installed with h_packager.
#
# HOREY_MCP_PACKAGES - the horey packages whose tools the server exposes (installed together with horey.mcp).
# Only installed packages having horey/<package_name>/mcp_tools.py are loaded.
#
# External MCP plugins are installed by scripts: every *.sh file at the top of the plugin_scripts build context
# runs in name order, with uv in PATH and HOREY_MCP_PYTHON set to the server interpreter, e.g.
#   uv pip install --python "${HOREY_MCP_PYTHON}" "git+https://horey.com/org-horey/repo-horey.git"
# The whole directory is copied, a script can install a plugin source next to it:
#   uv pip install --python "${HOREY_MCP_PYTHON}" "$(dirname "$0")/plugin-horey"
# Without --build-context plugin_scripts=... the empty mcp/docker/plugin_scripts directory is used.
#
# Build from the horey repository root:
#   docker build -f mcp/docker/Dockerfile -t horey-mcp --build-arg HOREY_MCP_PACKAGES="jenkins_api github_api" \
#       --build-context plugin_scripts=/path/to/plugin_scripts .

FROM python:3.14-slim-trixie AS horey_base

# Horey base, see BuildAPI.add_horey_base_to_dockerfile
USER root
RUN apt update
RUN apt install -yqq python3 python3-pip git make wget which findutils
RUN ln -s /usr/bin/python3 /usr/bin/python
RUN apt-get update && apt-get remove -y python3-packaging && rm -rf /var/lib/apt/lists/*
RUN apt-get update && apt-get install -yqq --upgrade python3-packaging python3-pip  && rm -rf /var/lib/apt/lists/*
RUN pip3 install --break-system-packages twine


# Default plugin_scripts context, replaced by: docker build --build-context plugin_scripts=<directory>
FROM scratch AS plugin_scripts
COPY mcp/docker/plugin_scripts/ /


FROM horey_base AS horey_dependencies

ARG HOREY_MCP_PACKAGES=""

COPY . /horey
RUN test -f /horey/h_packager/horey/h_packager/h_packager.py \
    || { echo "ERROR: build context must be the horey repository root: docker build -f mcp/docker/Dockerfile -t horey-mcp <horey repo root>"; exit 1; }
RUN mkdir -p /horey_required \
    && for package_name in mcp ${HOREY_MCP_PACKAGES}; do \
        python /horey/h_packager/horey/h_packager/h_packager.py copy_horey_dependencies \
            --package_name ${package_name} \
            --dst_dir_path /horey_required \
            --pip_api_configuration /horey/pip_api_docker_configuration.py || exit 1; \
    done


FROM horey_base

ARG HOREY_MCP_PACKAGES=""

COPY --from=horey_dependencies /horey_required/horey /horey
#HOREY_REPOS_END

RUN for package_name in mcp ${HOREY_MCP_PACKAGES}; do \
        python /horey/h_packager/horey/h_packager/h_packager.py install horey.${package_name} \
            --pip_api_configuration /horey/pip_api_docker_configuration.py || exit 1; \
    done

# External MCP plugins, installed by the plugin_scripts build context scripts.
RUN pip3 install --break-system-packages uv
COPY --from=plugin_scripts / /opt/horey/mcp/plugin_scripts/
RUN export HOREY_MCP_PYTHON="$(command -v python)" \
    && for script_path in /opt/horey/mcp/plugin_scripts/*.sh; do \
        [ -e "${script_path}" ] || continue; \
        echo "Running MCP plugin script ${script_path}"; \
        bash -euo pipefail "${script_path}" || { echo "ERROR: MCP plugin script ${script_path} failed"; exit 1; }; \
    done

# Packages' configuration files (<package_name>_configuration.py|json), mounted at run time.
# Writable: mcp_download_config_from_aws_secrets downloads configuration files from AWS Secrets Manager.
ENV HOREY_MCP_CONFIGURATIONS_DIR_PATH=/opt/horey/mcp/configurations
ENV HOREY_MCP_HOST=0.0.0.0
ENV HOREY_MCP_PORT=8080

# Not / : the horey repository has an "mcp" directory, it must not shadow the mcp SDK.
WORKDIR /opt/horey/mcp

EXPOSE 8080

ENTRYPOINT ["python", "-m", "horey.mcp.mcp_server"]
