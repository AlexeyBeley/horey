SHELL := /bin/bash

CUR_DIR := $(shell dirname $(realpath $(firstword $(MAKEFILE_LIST))))
HOREY_DIR_PATH := $(realpath ${CUR_DIR}/..)
BUILD_DIR := ${HOREY_DIR_PATH}/build
BUILD_TMP_DIR := ${BUILD_DIR}/_build
VENV_DIR := $(realpath ${BUILD_TMP_DIR}/_venv)

PROJECT_BUILD_DIR := ${BUILD_TMP_DIR}/github_ui

CONTAINER_NAME := horey-github-ui
IMAGE_NAME := horey-github-ui
# Host port. The container is always published on 127.0.0.1 only.
GITHUB_UI_HOST_PORT ?= 8080

.PHONY: prepare_build_dir build run stop logs

prepare_build_dir:
	rm -rf ${PROJECT_BUILD_DIR} &&\
	mkdir -p ${PROJECT_BUILD_DIR}
	python ${HOREY_DIR_PATH}/h_packager/horey/h_packager/h_packager.py copy_horey_dependencies --pip_api_configuration ${HOREY_DIR_PATH}/pip_api_configuration.py --dst_dir_path ${PROJECT_BUILD_DIR} --package_name github_ui

build:
	cd .. &&\
	docker build -f github_ui/docker/Dockerfile -t ${IMAGE_NAME} .

# The secrets are passed by name (-e NAME), never by value, so they do not show up
# in the process list or in make's output. The optional settings are passed the same way:
# a variable that is not set in the environment is not passed, and the server default applies.
# GITHUB_UI_HOST and GITHUB_UI_PORT are not passed: inside the container the server always listens
# on 0.0.0.0:8080 (the published port and the HEALTHCHECK rely on it). Use GITHUB_UI_HOST_PORT instead.
run:
	@missing="";\
	for name in GITHUB_UI_GITHUB_OWNER GITHUB_UI_GITHUB_PAT GITHUB_UI_CONTROL_TOKEN; do \
		if [ -z "$${!name}" ]; then missing="$$missing $$name"; fi;\
	done;\
	if [ -n "$$missing" ]; then echo "ERROR: set these environment variables first:$$missing" >&2; exit 1; fi
	docker run --rm -d --name ${CONTAINER_NAME} \
		-p 127.0.0.1:$(GITHUB_UI_HOST_PORT):8080 \
		-e GITHUB_UI_GITHUB_OWNER -e GITHUB_UI_GITHUB_PAT -e GITHUB_UI_CONTROL_TOKEN \
		-e GITHUB_UI_REFRESH_INTERVAL_SECONDS \
		-e GITHUB_UI_ALLOWED_HOSTS \
		-e GITHUB_UI_GITHUB_TIMEOUT_SECONDS \
		-e GITHUB_UI_MAX_PARALLEL_REQUESTS \
		-e GITHUB_UI_PAGE_POLL_SECONDS \
		-e GITHUB_UI_MAX_ITEMS \
		${IMAGE_NAME}

stop:
	docker rm -f ${CONTAINER_NAME}

logs:
	docker logs -f ${CONTAINER_NAME}
