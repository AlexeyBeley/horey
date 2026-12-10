SHELL := /bin/bash

CUR_DIR := $(shell dirname $(realpath $(firstword $(MAKEFILE_LIST))))

OPEN_BAO_IMAGE := horey-open-bao
OPEN_BAO_CONTAINER_NAME := horey-open-bao
OPEN_BAO_HOST_DATA_DIR := /opt/horey/open_bao
OPEN_BAO_PORT := 8200
OPEN_BAO_ADDRESS := http://127.0.0.1:8200
OPEN_BAO_KV_MOUNT := secret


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

check_secret_args:
	@test -n "$${BAO_TOKEN}" || { echo "BAO_TOKEN is not set: export BAO_TOKEN=<token>"; exit 1; }
	@test -n "${SECRET_PATH}" || { echo "SECRET_PATH is not set: make <target> SECRET_PATH=project_horey SECRET_KEY=token"; exit 1; }

# Usage: make put_secret SECRET_PATH=project_horey SECRET_KEY=token
# The value is read from a hidden prompt, so it does not end up in shell history or the process list.
# Uses "kv patch" to keep the other keys of an existing secret, falls back to "kv put" for a new secret.
put_secret: check_secret_args
	@test -n "${SECRET_KEY}" || { echo "SECRET_KEY is not set"; exit 1; }
	@read -rsp "Value for ${SECRET_PATH}/${SECRET_KEY}: " value && echo &&\
	{ printf '%s' "$${value}" | docker exec -i -e BAO_TOKEN ${OPEN_BAO_CONTAINER_NAME} \
		bao kv patch -address=${OPEN_BAO_ADDRESS} -mount=${OPEN_BAO_KV_MOUNT} ${SECRET_PATH} ${SECRET_KEY}=- 2>/dev/null ||\
	printf '%s' "$${value}" | docker exec -i -e BAO_TOKEN ${OPEN_BAO_CONTAINER_NAME} \
		bao kv put -address=${OPEN_BAO_ADDRESS} -mount=${OPEN_BAO_KV_MOUNT} ${SECRET_PATH} ${SECRET_KEY}=- ; }

# Usage: make put_secret_json SECRET_PATH=project_horey SECRET_FILE=/path/to/secret_horey.json
# The JSON file must contain an object, e.g. {"token": "token_horey", "user": "user_horey"}.
# Replaces the whole secret (all existing keys) with the file content, as a new version.
put_secret_json: check_secret_args
	@test -n "${SECRET_FILE}" || { echo "SECRET_FILE is not set"; exit 1; }
	@test -f "${SECRET_FILE}" || { echo "SECRET_FILE not found: ${SECRET_FILE}"; exit 1; }
	@docker exec -i -e BAO_TOKEN ${OPEN_BAO_CONTAINER_NAME} \
		bao kv put -address=${OPEN_BAO_ADDRESS} -mount=${OPEN_BAO_KV_MOUNT} ${SECRET_PATH} - < "${SECRET_FILE}"

# Usage: make put_secret_file SECRET_PATH=project_horey SECRET_FILE=/path/to/config_horey.py [SECRET_KEY=config_horey.py]
# Stores the raw file content (e.g. a .py file) as the value of a single key; SECRET_KEY defaults to the file name.
# Uses "kv patch" to keep the other keys of an existing secret, falls back to "kv put" for a new secret.
# Read it back with: make get_secret SECRET_PATH=project_horey SECRET_KEY=config_horey.py > config_horey.py
put_secret_file: check_secret_args
	@test -n "${SECRET_FILE}" || { echo "SECRET_FILE is not set"; exit 1; }
	@test -f "${SECRET_FILE}" || { echo "SECRET_FILE not found: ${SECRET_FILE}"; exit 1; }
	@key="$(or ${SECRET_KEY},$(notdir ${SECRET_FILE}))" &&\
	{ docker exec -i -e BAO_TOKEN ${OPEN_BAO_CONTAINER_NAME} \
		bao kv patch -address=${OPEN_BAO_ADDRESS} -mount=${OPEN_BAO_KV_MOUNT} ${SECRET_PATH} "$${key}=-" < "${SECRET_FILE}" 2>/dev/null ||\
	docker exec -i -e BAO_TOKEN ${OPEN_BAO_CONTAINER_NAME} \
		bao kv put -address=${OPEN_BAO_ADDRESS} -mount=${OPEN_BAO_KV_MOUNT} ${SECRET_PATH} "$${key}=-" < "${SECRET_FILE}" ; }

# Usage: make get_secret SECRET_PATH=project_horey [SECRET_KEY=token]
# With SECRET_KEY prints only that value, otherwise prints the whole secret.
get_secret: check_secret_args
	@docker exec -e BAO_TOKEN ${OPEN_BAO_CONTAINER_NAME} \
		bao kv get -address=${OPEN_BAO_ADDRESS} -mount=${OPEN_BAO_KV_MOUNT} \
		$(if ${SECRET_KEY},-field=${SECRET_KEY}) ${SECRET_PATH}

# Usage: make create_ro_token SECRET_PATH=project_horey [POLICY_NAME=project_horey-ro] [TOKEN_PERIOD=720h]
# Writes a policy allowing only reading SECRET_PATH, then creates a periodic token with that policy only,
# e.g. for the horey MCP server (HOREY_MCP_OPEN_BAO_TOKEN). Renew it within TOKEN_PERIOD: bao token renew.
create_ro_token: check_secret_args
	@policy="$(or ${POLICY_NAME},${SECRET_PATH}-ro)" &&\
	printf 'path "%s/data/%s" {\n  capabilities = ["read"]\n}\n' "${OPEN_BAO_KV_MOUNT}" "${SECRET_PATH}" |\
		docker exec -i -e BAO_TOKEN ${OPEN_BAO_CONTAINER_NAME} \
		bao policy write -address=${OPEN_BAO_ADDRESS} "$${policy}" - &&\
	docker exec -e BAO_TOKEN ${OPEN_BAO_CONTAINER_NAME} \
		bao token create -address=${OPEN_BAO_ADDRESS} -policy="$${policy}" -no-default-policy \
		-period=$(or ${TOKEN_PERIOD},720h) -display-name="$${policy}"

.PHONY: build_image run_container stop_container check_secret_args put_secret put_secret_json put_secret_file get_secret \
	create_ro_token

