# Build from the repository root, so that models/ is in the context.
# The configuration is generated on the build platform, so a multi-platform
# build runs nothing under emulation.
FROM --platform=$BUILDPLATFORM ghcr.io/berriai/litellm:1.112.1@sha256:2a7674629d3fe9307c7906a2d72488de6a875e27228fbe0332756753ec4d24b2 AS config
COPY models /models
COPY images/litellm/config_gen.py /config_gen.py
# From 1.111 the LiteLLM image runs as a non-root user, who cannot write to /.
RUN python3 /config_gen.py > /tmp/litellm-config.yaml

FROM ghcr.io/berriai/litellm:1.112.1@sha256:2a7674629d3fe9307c7906a2d72488de6a875e27228fbe0332756753ec4d24b2
ENV CONFIG_FILE_PATH=/litellm-config.yaml
COPY --from=config /tmp/litellm-config.yaml /litellm-config.yaml
