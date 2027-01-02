# Cross-compiled on the build platform, as in images/runtime, so building for
# another architecture needs no emulation here.
FROM --platform=$BUILDPLATFORM rust:1.98.1-alpine AS daemon-builder
# zig is the C compiler and linker for the musl targets.
RUN apk add --no-cache cargo-zigbuild musl-dev
ARG TARGETARCH
RUN case "$TARGETARCH" in \
      amd64) echo x86_64-unknown-linux-musl ;; \
      arm64) echo aarch64-unknown-linux-musl ;; \
      *) echo "unsupported architecture: $TARGETARCH" >&2; exit 1 ;; \
    esac > /rust-target && \
    rustup target add "$(cat /rust-target)"
WORKDIR /build
COPY Cargo.toml Cargo.lock ./
COPY sdk/daemon/Cargo.toml sdk/daemon/
# The dependencies in a layer of their own, built for an empty daemon, so a
# change to the daemon's source compiles the daemon alone.
RUN mkdir sdk/daemon/src && \
    touch sdk/daemon/src/lib.rs && \
    echo 'fn main() {}' > sdk/daemon/src/main.rs && \
    cargo zigbuild --release --locked --bin ssebench-daemon --target "$(cat /rust-target)" && \
    cargo clean --release --locked --package ssebench --target "$(cat /rust-target)" && \
    rm -r sdk/daemon/src
COPY sdk/daemon/src/ sdk/daemon/src/
RUN target="$(cat /rust-target)" && \
    cargo zigbuild --release --locked --bin ssebench-daemon --target "$target" && \
    cp "target/$target/release/ssebench-daemon" /ssebench-daemon


# The daemon, laid out like the runtime image (images/runtime). Passing
#   --build-context runtime=docker-image://<registry>/runtime:<version>
# replaces this stage, and skips the build above.
FROM scratch AS runtime
COPY --from=daemon-builder /ssebench-daemon /ssebench/ssebench-daemon


# The agent's tree gets a git history of its own. Dropping the project's here keeps
# it out of the layer that the copy below makes, where deleting it later would not.
FROM case-image AS case-image-builder
ARG SOURCE_DIR
RUN find "${SOURCE_DIR}" -name .git -type d -prune -exec rm -rf {} +

FROM case-image
ARG SOURCE_DIR
# The task's language, from its validated config: setup-source.sh checks Node,
# Java, C# and Python tasks.
ARG LANGUAGE=""

# Stash original source as a root-only snapshot, re-populate owned by model (uid 1000).
# /ssebench holds the reference patch and hidden tests, so it is root-only too.
RUN mv "${SOURCE_DIR}" /ssebench-repo && chmod 700 /ssebench-repo && chmod 700 /ssebench
COPY --from=case-image-builder --chown=1000:1000 ${SOURCE_DIR}/ ${SOURCE_DIR}/

# Create model user, init clean git repo
COPY --chmod=755 images/common/ /tmp/image-setup/
RUN /tmp/image-setup/setup-source.sh "${SOURCE_DIR}" "${LANGUAGE}" && rm -r /tmp/image-setup

COPY --from=runtime /ssebench/ssebench-daemon /ssebench/ssebench-daemon

COPY --chmod=700 images/sidecar-case/entrypoint.sh /usr/local/bin/entrypoint.sh
ENTRYPOINT [ "/usr/local/bin/entrypoint.sh" ]
