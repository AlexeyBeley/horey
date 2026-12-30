SHELL := /bin/bash

CURRENT_DIR := $(shell dirname $(realpath $(firstword $(MAKEFILE_LIST))))
HOREY_DIR_PATH := $(realpath ${CURRENT_DIR}/../..)
BUILD_DIR := ${HOREY_DIR_PATH}/build
BUILD_TMP_DIR := ${BUILD_DIR}/_build
VENV_DIR := $(realpath ${BUILD_TMP_DIR}/_venv)
PIP_API_CONFIG_FILE:=

# update target: build the x86_64 image and load it into REMOTE_HOST's docker (host alias from ~/.ssh/config)
REMOTE_HOST ?= internal_server
IMAGE ?= free_stuff_api:latest
UPDATE_BUILD_DIR := ${HOREY_DIR_PATH}/build_test/free_stuff_api_update
FRS_DOCKER_CONFIG ?= $(realpath ${HOREY_DIR_PATH}/../ignore)/frs_api_docker_configuration.py
FRS_DB_FILE ?= /opt/hfrs/hfrs.sqlite

FORCE: ;

build_ng:
	python ${HOREY_DIR_PATH}/h_packager/horey/h_packager/h_packager.py install horey.free_stuff_api --force_reinstall --pip_api_configuration ${HOREY_DIR_PATH}/pip_api_configuration.py

build_ng_docker:
	python ${HOREY_DIR_PATH}/h_packager/horey/h_packager/h_packager.py install horey.free_stuff_api --force_reinstall --pip_api_configuration ${HOREY_DIR_PATH}/pip_api_docker_configuration.py

wip_docker_raw: FORCE build_ng_docker
	python -m pytest -m wip ${CURRENT_DIR}/ -v -s

wip: FORCE build_ng
	source ${VENV_DIR}/bin/activate &&\
	python -m pytest -m wip ${CURRENT_DIR}/ -v -s

test:
	echo ${VENV_DIR}

prepare_build_test:
	mkdir -p ${HOREY_DIR_PATH}/build_test

build_docker_arm: prepare_build_test
	python ${HOREY_DIR_PATH}/h_packager/horey/h_packager/h_packager.py copy_horey_dependencies --pip_api_configuration ${HOREY_DIR_PATH}/pip_api_configuration.py --dst_dir_path ${HOREY_DIR_PATH}/build_test --package_name free_stuff_api &&\
	cp -rf ${HOREY_DIR_PATH}/pip_api ${HOREY_DIR_PATH}/build_test/horey &&\
	cp -f ${HOREY_DIR_PATH}/free_stuff_api/build/DockerfileARM ${HOREY_DIR_PATH}/build_test/Dockerfile &&\
	docker build --no-cache -t test -f ${HOREY_DIR_PATH}/build_test/Dockerfile ${HOREY_DIR_PATH}/build_test

build_docker: prepare_build_test
	python ${HOREY_DIR_PATH}/h_packager/horey/h_packager/h_packager.py copy_horey_dependencies --pip_api_configuration ${HOREY_DIR_PATH}/pip_api_configuration.py --dst_dir_path ${HOREY_DIR_PATH}/build_test --package_name free_stuff_api &&\
	cp -rf ${HOREY_DIR_PATH}/pip_api ${HOREY_DIR_PATH}/build_test/horey &&\
	cp -f ${HOREY_DIR_PATH}/free_stuff_api/build/Dockerfile ${HOREY_DIR_PATH}/build_test/Dockerfile &&\
	docker build --no-cache -t test -f ${HOREY_DIR_PATH}/build_test/Dockerfile ${HOREY_DIR_PATH}/build_test


dwip: FORCE build_docker
	docker run -it test

update: FORCE
	rm -rf ${UPDATE_BUILD_DIR} && mkdir -p ${UPDATE_BUILD_DIR} &&\
	${VENV_DIR}/bin/python ${HOREY_DIR_PATH}/h_packager/horey/h_packager/h_packager.py copy_horey_dependencies --pip_api_configuration ${HOREY_DIR_PATH}/pip_api_configuration.py --dst_dir_path ${UPDATE_BUILD_DIR} --package_name free_stuff_api &&\
	cp -f ${HOREY_DIR_PATH}/free_stuff_api/horey/free_stuff_api/build/Dockerfile ${UPDATE_BUILD_DIR}/Dockerfile &&\
	cp -f ${FRS_DB_FILE} ${UPDATE_BUILD_DIR}/hfrs.sqlite &&\
	${VENV_DIR}/bin/python -c "from pathlib import Path; from horey.free_stuff_api.free_stuff_api_configuration_policy import FreeStuffAPIConfigurationPolicy; config = FreeStuffAPIConfigurationPolicy(); config.configuration_file_full_path = Path('${FRS_DOCKER_CONFIG}'); config.init_from_file(); config.generate_configuration_file_ng(Path('${UPDATE_BUILD_DIR}') / 'free_stuff_api_config.json')" &&\
	docker build --platform linux/amd64 -t ${IMAGE} ${UPDATE_BUILD_DIR} &&\
	docker save --platform linux/amd64 ${IMAGE} | ssh ${REMOTE_HOST} docker load &&\
	ssh ${REMOTE_HOST} docker image inspect ${IMAGE} --format '{{.Architecture}}'