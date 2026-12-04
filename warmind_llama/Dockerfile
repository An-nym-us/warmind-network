ARG BUILD_FROM

# ---- stage 1: compile llama-server (CPU build with the RPC backend) ----------
# The flags below were checked against llama.cpp b12030:
#   GGML_RPC=ON              talk to ggml-rpc-server on the GPU machines
#   GGML_NATIVE=ON           use only the instructions this machine's CPU has.
#                            Home Assistant builds this image on the machine that
#                            runs it. With OFF, llama.cpp assumes AVX2 and crashes
#                            with "Illegal instruction" on CPUs that lack it.
#   LLAMA_OPENSSL=OFF        the server needs no HTTPS client
#   LLAMA_*UI=OFF            no web page, and no download of one during the build
FROM debian:bookworm-slim AS build
ARG LLAMA_CPP_REF=b12030
ARG LLAMA_CPP_COMMIT=a91eab67d8389d979d29fdf6633b2edd0718eb4b
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential cmake git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
# A tag can be moved to different code later. The commit id cannot, so check it.
RUN git clone --depth 1 --branch "${LLAMA_CPP_REF}" https://github.com/ggml-org/llama.cpp /src \
    && test "$(git -C /src rev-parse HEAD)" = "${LLAMA_CPP_COMMIT}" \
    || { echo "llama.cpp source does not match the expected commit"; exit 1; }
RUN cmake -S /src -B /src/build \
        -DCMAKE_BUILD_TYPE=Release \
        -DBUILD_SHARED_LIBS=OFF \
        -DGGML_RPC=ON \
        -DGGML_NATIVE=ON \
        -DLLAMA_OPENSSL=OFF \
        -DLLAMA_BUILD_UI=OFF \
        -DLLAMA_USE_PREBUILT_UI=OFF \
        -DLLAMA_BUILD_TESTS=OFF \
        -DLLAMA_BUILD_EXAMPLES=OFF \
    && cmake --build /src/build --target llama-server -j "$(nproc)"

# ---- stage 2: the add-on itself ----------------------------------------------
FROM ${BUILD_FROM}
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 libstdc++6 \
    && rm -rf /var/lib/apt/lists/*
# llama-server reads model files and network traffic. It does not need to be
# root for that, so it gets its own account with no login and no home.
RUN useradd --system --no-create-home --shell /usr/sbin/nologin llama
COPY --from=build /src/build/bin/llama-server /usr/local/bin/llama-server
COPY run.sh /run.sh
RUN chmod a+x /run.sh
CMD ["/run.sh"]
