SHELL := /bin/bash

CURRENT_DIR := $(shell dirname $(realpath $(firstword $(MAKEFILE_LIST))))
HOREY_DIR_PATH := $(realpath ${CURRENT_DIR}/../..)
BUILD_DIR := ${HOREY_DIR_PATH}/build
BUILD_TMP_DIR := ${BUILD_DIR}/_build
VENV_DIR := $(realpath ${BUILD_TMP_DIR}/_venv)

FORCE: ;

build_ng:
	python ${HOREY_DIR_PATH}/h_packager/horey/h_packager/h_packager.py install horey.github_ui --force_reinstall --pip_api_configuration ${HOREY_DIR_PATH}/pip_api_configuration.py


wip: FORCE build_ng
	source ${VENV_DIR}/bin/activate &&\
	python -m pytest -m wip ${CURRENT_DIR}/ -v -s

unit: FORCE build_ng
	source ${VENV_DIR}/bin/activate &&\
	python -m pytest -m unit ${CURRENT_DIR}/ -q

integration: FORCE build_ng
	source ${VENV_DIR}/bin/activate &&\
	python -m pytest -m integration ${CURRENT_DIR}/ -v

test:
	echo ${CURRENT_DIR}
