SHELL := /bin/bash

CUR_DIR := $(shell dirname $(realpath $(firstword $(MAKEFILE_LIST))))

OPEN_BAO_IMAGE := horey-open-bao
OPEN_BAO_CONTAINER_NAME := horey-open-bao
OPEN_BAO_HOST_DATA_DIR := /opt/horey/open_bao
OPEN_BAO_PORT := 8200


build_image:
	docker build -t ${OPEN_BAO_IMAGE} ${CUR_DIR}/docker

run_container:
	mkdir -p ${OPEN_BAO_HOST_DATA_DIR} &&\
	docker run -d \
		--name ${OPEN_BAO_CONTAINER_NAME} \
		--restart unless-stopped \
		-v ${OPEN_BAO_HOST_DATA_DIR}:/openbao/file \
		-p 127.0.0.1:${OPEN_BAO_PORT}:8200 \
		${OPEN_BAO_IMAGE}

stop_container:
	docker rm -f ${OPEN_BAO_CONTAINER_NAME}

.PHONY: build_image run_container stop_container
