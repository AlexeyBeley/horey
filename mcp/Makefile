SHELL := /bin/bash

CUR_DIR := $(shell dirname $(realpath $(firstword $(MAKEFILE_LIST))))
HOREY_DIR_PATH := $(realpath ${CUR_DIR}/..)
BUILD_DIR := ${HOREY_DIR_PATH}/build
BUILD_TMP_DIR := ${BUILD_DIR}/_build
VENV_DIR := $(realpath ${BUILD_TMP_DIR}/_venv)

PROJECT_BUILD_DIR := ${BUILD_TMP_DIR}/mcp

# Horey packages whose MCP tools are exposed, e.g. make run HOREY_MCP_PACKAGES="jenkins_api github_api"
HOREY_MCP_PACKAGES ?=
MCP_IMAGE := horey-mcp
MCP_CONTAINER_NAME := horey-mcp
MCP_PORT ?= 8090
# Packages' configuration files: <package_name>_configuration.py|json
MCP_CONFIGURATIONS_DIR_PATH ?= /opt/horey/mcp/configurations/
# Directory of *.sh scripts installing external MCP plugins into the image, see docker/Dockerfile
MCP_PLUGIN_SCRIPTS_DIR_PATH ?=
# External MCP plugins installed with uv on local server start, e.g. "/path/to/plugin-horey git+https://..."
HOREY_MCP_PLUGIN_SOURCES ?=


prepare_build_dir:
	rm -rf ${PROJECT_BUILD_DIR} &&\
	mkdir -p ${PROJECT_BUILD_DIR}
	python ${HOREY_DIR_PATH}/h_packager/horey/h_packager/h_packager.py copy_horey_dependencies --pip_api_configuration ${HOREY_DIR_PATH}/pip_api_configuration.py --dst_dir_path ${PROJECT_BUILD_DIR} --package_name mcp

build:
	cd .. &&\
	docker build -f mcp/docker/Dockerfile -t ${MCP_IMAGE} --build-arg HOREY_MCP_PACKAGES="${HOREY_MCP_PACKAGES}" \
		$(if ${MCP_PLUGIN_SCRIPTS_DIR_PATH},--build-context plugin_scripts=$(realpath ${MCP_PLUGIN_SCRIPTS_DIR_PATH})) .

# AWS credentials passed through from the calling shell; the ones not set there stay unset in the container.
MCP_AWS_ENV_VARS := AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN AWS_REGION AWS_DEFAULT_REGION

# Server configuration file in the configurations directory, loaded when it exists, e.g.
# {"google_oauth_allowed_emails": ["user-horey@horey.com"]}. HOREY_MCP_* environment variables override it.
MCP_SERVER_CONFIGURATION_FILE_NAME ?= mcp_server_configuration.json
MCP_SERVER_CONFIGURATION_ARGS = $(if $(wildcard ${MCP_CONFIGURATIONS_DIR_PATH}/${MCP_SERVER_CONFIGURATION_FILE_NAME}),\
	--configuration_file_path $(1)/${MCP_SERVER_CONFIGURATION_FILE_NAME})

# OAuth settings (Google or Okta) passed through from the calling shell or the make command line,
# see README.md "Google OAuth" and "Okta OAuth", e.g.
# make run HOREY_MCP_PUBLIC_URL=http://localhost:8090 HOREY_MCP_GOOGLE_OAUTH_OPEN_BAO_SECRET_PATH=project_horey \
#     HOREY_MCP_OPEN_BAO_TOKEN=...
# make run HOREY_MCP_PUBLIC_URL=http://localhost:8090 HOREY_MCP_AUTH_PROVIDER=okta \
#     HOREY_MCP_OKTA_ISSUER=https://org-horey.okta.com HOREY_MCP_OKTA_CLIENT_ID=client-horey \
#     HOREY_MCP_OKTA_CLIENT_SECRET=... HOREY_MCP_OKTA_ALLOWED_GROUPS=group-horey
# The allowed emails can come from the server configuration file.
MCP_OAUTH_ENV_VARS := HOREY_MCP_PUBLIC_URL HOREY_MCP_GOOGLE_OAUTH_CLIENT_ID HOREY_MCP_GOOGLE_OAUTH_CLIENT_SECRET \
	HOREY_MCP_GOOGLE_OAUTH_ALLOWED_DOMAINS \
	HOREY_MCP_GOOGLE_OAUTH_OPEN_BAO_SECRET_PATH HOREY_MCP_OPEN_BAO_TOKEN HOREY_MCP_OPEN_BAO_KV_MOUNT \
	HOREY_MCP_AUTH_PROVIDER HOREY_MCP_OKTA_ISSUER HOREY_MCP_OKTA_CLIENT_ID HOREY_MCP_OKTA_CLIENT_SECRET \
	HOREY_MCP_OKTA_ALLOWED_GROUPS HOREY_MCP_OKTA_SCOPES HOREY_MCP_OKTA_REQUIRED_AMR
# OpenBao running on the host (open_bao_api/Makefile), as seen from the container: 127.0.0.1 is the container itself.
MCP_DOCKER_OPEN_BAO_ADDRESS ?= http://host.docker.internal:8200

# Published on 127.0.0.1 only: without OAuth (Google or Okta) the server has no authentication.
# The configurations directory is writable: mcp_download_config_from_aws_secrets writes to it.
run: build
	mkdir -p ${MCP_CONFIGURATIONS_DIR_PATH} &&\
	docker rm -f ${MCP_CONTAINER_NAME} 2>/dev/null || true &&\
	docker run -d --name ${MCP_CONTAINER_NAME} \
		-p 127.0.0.1:${MCP_PORT}:8080 \
		-v ${MCP_CONFIGURATIONS_DIR_PATH}:/opt/horey/mcp/configurations \
		$(foreach var,${MCP_AWS_ENV_VARS},-e ${var}) \
		$(foreach var,${MCP_OAUTH_ENV_VARS},-e ${var}) \
		-e HOREY_MCP_OPEN_BAO_ADDRESS=${MCP_DOCKER_OPEN_BAO_ADDRESS} \
		${MCP_IMAGE} $(call MCP_SERVER_CONFIGURATION_ARGS,/opt/horey/mcp/configurations)

stop:
	docker rm -f ${MCP_CONTAINER_NAME}

logs:
	docker logs -f ${MCP_CONTAINER_NAME}

# Register the server with Claude Code (user scope)
claude_add:
	claude mcp add --scope user --transport http horey http://localhost:${MCP_PORT}/mcp

# Run locally, without docker
run_local:
	source ${VENV_DIR}/bin/activate &&\
	HOREY_MCP_PORT=${MCP_PORT} HOREY_MCP_CONFIGURATIONS_DIR_PATH=${MCP_CONFIGURATIONS_DIR_PATH} HOREY_MCP_PACKAGES="${HOREY_MCP_PACKAGES}" \
	HOREY_MCP_PLUGIN_SOURCES="$(shell echo ${HOREY_MCP_PLUGIN_SOURCES} | tr ' ' ',')" \
	python -m horey.mcp.mcp_server $(call MCP_SERVER_CONFIGURATION_ARGS,$(patsubst %/,%,${MCP_CONFIGURATIONS_DIR_PATH}))
