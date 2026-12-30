# Mirrors infrastructure_api BuildAPI.prepare_docker_image_horey_package_build_directory:
# the required horey packages are resolved recursively from the pyproject.toml files
# and installed with h_packager. Nothing is hardcoded except the package name.
#
# Build from the horey repository root:
#   docker build -f github_ui/docker/Dockerfile -t horey-github-ui .
# Run (see github_ui/Makefile "run"): the configuration comes only from GITHUB_UI_* environment variables,
# passed by name, and the port is published on 127.0.0.1 only:
#   docker run --rm -d --name horey-github-ui -p 127.0.0.1:8080:8080 \
#       -e GITHUB_UI_GITHUB_OWNER -e GITHUB_UI_GITHUB_PAT -e GITHUB_UI_CONTROL_TOKEN horey-github-ui

FROM python:3.14-slim-trixie AS horey_base

# Horey base, see BuildAPI.add_horey_base_to_dockerfile
USER root
RUN apt update
RUN apt install -yqq python3 python3-pip git make wget which findutils
RUN ln -s /usr/bin/python3 /usr/bin/python
RUN apt-get update && apt-get remove -y python3-packaging && rm -rf /var/lib/apt/lists/*
RUN apt-get update && apt-get install -yqq --upgrade python3-packaging python3-pip  && rm -rf /var/lib/apt/lists/*
RUN pip3 install --break-system-packages twine


# Resolve the horey packages github_ui depends on (recursively) and copy only them.
# Equivalent to StandaloneMethods.copy_horey_package_required_packages_to_build_dir.
FROM horey_base AS horey_dependencies

ARG HOREY_PACKAGE=github_ui

COPY . /horey
RUN test -f /horey/h_packager/horey/h_packager/h_packager.py \
    || { echo "ERROR: build context must be the horey repository root: docker build -f github_ui/docker/Dockerfile -t horey-github-ui <horey repo root>"; exit 1; }
RUN mkdir -p /horey_required \
    && python /horey/h_packager/horey/h_packager/h_packager.py copy_horey_dependencies \
        --package_name ${HOREY_PACKAGE} \
        --dst_dir_path /horey_required \
        --pip_api_configuration /horey/pip_api_docker_configuration.py


FROM horey_base

ARG HOREY_PACKAGE=github_ui

COPY --from=horey_dependencies /horey_required/horey /horey
#HOREY_REPOS_END

RUN python /horey/h_packager/horey/h_packager/h_packager.py install horey.${HOREY_PACKAGE} --pip_api_configuration /horey/pip_api_docker_configuration.py

COPY github_ui/docker/run.sh /opt/horey/run.sh
RUN chmod 755 /opt/horey/run.sh

RUN useradd --system --create-home --uid 10001 github_ui
USER github_ui

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request, sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/health-check', timeout=4).status == 200 else 1)"]

ENTRYPOINT ["/opt/horey/run.sh"]
