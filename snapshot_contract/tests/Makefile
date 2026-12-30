SHELL := /bin/bash

CURRENT_DIR := $(shell dirname $(realpath $(firstword $(MAKEFILE_LIST))))
HOREY_DIR_PATH := $(realpath ${CURRENT_DIR}/../..)
BUILD_DIR := ${HOREY_DIR_PATH}/build
BUILD_TMP_DIR := ${BUILD_DIR}/_build
VENV_BIN_DIR := $(realpath ${BUILD_TMP_DIR}/_venv/bin)


build_ng:
	python ${HOREY_DIR_PATH}/h_packager/horey/h_packager/h_packager.py install horey.snapshot_contract --force_reinstall --pip_api_configuration ${HOREY_DIR_PATH}/pip_api_configuration.py


test: FORCE build_ng
	source ${VENV_BIN_DIR}/activate &&\
	python -m pytest ${CURRENT_DIR}/ -m unit -v

wip: FORCE build_ng
	source ${VENV_BIN_DIR}/activate &&\
	python -m pytest -m wip --full-trace ${CURRENT_DIR}/ -v -s

FORCE: ;
