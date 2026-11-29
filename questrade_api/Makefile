SHELL := /bin/bash

CURRENT_DIR := $(shell dirname $(realpath $(firstword $(MAKEFILE_LIST))))
HOREY_DIR_PATH := $(realpath ${CURRENT_DIR}/..)
BUILD_DIR := ${HOREY_DIR_PATH}/build
BUILD_TMP_DIR := ${BUILD_DIR}/_build
VENV_BIN_DIR := $(realpath ${BUILD_TMP_DIR}/_venv/bin)
HOREY_LOG_LEVEL := "DEBUG"


echo:
	echo ${VENV_BIN_DIR}/activate

build_ng:
	python ${HOREY_DIR_PATH}/h_packager/horey/h_packager/h_packager.py install horey.questrade_api --force_reinstall --pip_api_configuration ${HOREY_DIR_PATH}/pip_api_configuration.py



wip: FORCE build_ng
	source ${VENV_BIN_DIR}/activate &&\
	HOREY_LOG_LEVEL="${HOREY_LOG_LEVEL}" python3 -m pytest -m wip --full-trace ${CURRENT_DIR}/tests -v -s



FORCE: ;
