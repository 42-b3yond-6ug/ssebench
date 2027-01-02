# Build from the repository root, so that models/ is in the context.
# The configuration is generated on the build platform, so a multi-platform
# build runs nothing under emulation.
# After a change of the version, run tests/integrity/test_run_key.py against the new
# image: ssebench_proxy.py goes by how LiteLLM reads a request.
FROM --platform=$BUILDPLATFORM ghcr.io/berriai/litellm:1.116.0@sha256:3da50b8ad7c69c7188b1da1bde3c42f0b60d87abdf4d931a374e916dfc041c31 AS config
COPY models /models
COPY images/litellm/config_gen.py /config_gen.py
# From 1.111 the LiteLLM image runs as a non-root user, who cannot write to /.
RUN python3 /config_gen.py > /tmp/litellm-config.yaml

FROM ghcr.io/berriai/litellm:1.116.0@sha256:3da50b8ad7c69c7188b1da1bde3c42f0b60d87abdf4d931a374e916dfc041c31
ENV CONFIG_FILE_PATH=/litellm-config.yaml
# 0 turns off the download of images and documents that a request names by URL:
# a run without internet must not read a page through the proxy.
ENV MAX_IMAGE_URL_DOWNLOAD_SIZE_MB=0
# What the proxy accepts. /app is on the image's PYTHONPATH.
COPY images/litellm/ssebench_proxy.py /app/ssebench_proxy.py
ENV LITELLM_WORKER_STARTUP_HOOKS=ssebench_proxy:install
COPY --from=config /tmp/litellm-config.yaml /litellm-config.yaml
