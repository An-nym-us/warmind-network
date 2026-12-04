#!/usr/bin/with-contenv bashio
# Starts llama-server from the add-on's options. Read top to bottom:
# 1. find the model file, 2. build the GPU machine list, 3. start the server.
set -e

MODEL_DIR=/share/warmind/models

# ---- 1. the model file --------------------------------------------------------
MODEL="$(bashio::config 'model')"
if [ -n "${MODEL}" ]; then
    MODEL_PATH="${MODEL_DIR}/${MODEL}"
    if [ ! -f "${MODEL_PATH}" ]; then
        bashio::exit.nok "Model file not found: ${MODEL_PATH}"
    fi
else
    # No name given: if there is exactly one .gguf file, use it.
    mapfile -t FOUND < <(find "${MODEL_DIR}" -maxdepth 1 -name '*.gguf' 2>/dev/null | sort)
    if [ "${#FOUND[@]}" -eq 0 ]; then
        bashio::exit.nok "No model yet. Copy a .gguf file into the 'share/warmind/models' folder, then start again."
    elif [ "${#FOUND[@]}" -gt 1 ]; then
        bashio::exit.nok "Several models found. Put the file name of the one to use in the 'model' option."
    fi
    MODEL_PATH="${FOUND[0]}"
fi

# ---- 2. the GPU machines ------------------------------------------------------
RPC=""
for SERVER in $(bashio::config 'rpc_servers'); do
    case "${SERVER}" in
        *:*) ;;                          # already has a port
        *) SERVER="${SERVER}:50052" ;;   # ggml-rpc-server's default port
    esac
    RPC="${RPC:+${RPC},}${SERVER}"
done
if [ -z "${RPC}" ]; then
    bashio::exit.nok "Add the address of at least one GPU machine under 'rpc_servers'."
fi

# ---- 3. start -----------------------------------------------------------------
ARGS=(
    --model "${MODEL_PATH}"
    --rpc "${RPC}"
    --n-gpu-layers all          # put every layer on the GPU machines
    --ctx-size "$(bashio::config 'context_size')"
    --jinja                     # needed for tool calling
    --host 0.0.0.0
    --port 8080
    --no-ui                     # API only, no web page
)
# llama-server likes to keep copies of earlier conversations in this machine's
# memory (up to 8 GB by default). A small Home Assistant box does not have
# that to spare and Linux kills the server ("Killed" in the log). So it is
# off unless you give it a budget in the 'cache_ram_mb' option.
CACHE_MB="$(bashio::config 'cache_ram_mb' '0')"
case "${CACHE_MB}" in ''|null|*[!0-9]*) CACHE_MB=0 ;; esac
ARGS+=(--cache-ram "${CACHE_MB}")
if [ "${CACHE_MB}" -eq 0 ]; then
    ARGS+=(--ctx-checkpoints 0)
fi
# The key goes in through the environment, not the command line, so it does
# not show up in process listings or logs.
if bashio::config.has_value 'api_key'; then
    LLAMA_API_KEY="$(bashio::config 'api_key')"
    export LLAMA_API_KEY
fi

# Run as the unprivileged "llama" account, not as root.
AS_LLAMA=(setpriv --reuid=llama --regid=llama --init-groups)
if ! "${AS_LLAMA[@]}" test -r "${MODEL_PATH}"; then
    bashio::exit.nok "The model file exists but cannot be read. Make it readable by everyone (chmod a+r)."
fi

bashio::log.info "Model: ${MODEL_PATH}"
bashio::log.info "GPU machines: ${RPC}"
exec "${AS_LLAMA[@]}" llama-server "${ARGS[@]}"
