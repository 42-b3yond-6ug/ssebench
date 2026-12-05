FROM ubuntu:noble-20260911@sha256:008173c23f95b170204355c12626cb5a965d779a7e1283b09e9cffbb1bf33ca3
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && \
  apt-get install -y --no-install-recommends \
  build-essential \
  ca-certificates \
  curl \
  git \
  jq \
  make \
  patch \
  procps \
  unzip \
  wget \
  xz-utils \
  zip && \
  apt-get clean && \
  rm -rf /var/lib/apt/lists/*

# No single JDK is the default toolchain: JVM projects span many Java versions
# (a 2015 library needs JDK 8, a current one JDK 21), so three Temurin JDKs are
# installed side by side, copied from the official images. A task selects one by
# exporting JAVA_HOME in its build/test scripts; the Maven toolchains.xml below
# also advertises all three, so a build that *requires* a specific JDK toolchain
# (common in Apache projects via maven-toolchains-plugin) resolves it offline.
# /opt/java/temurin-21 is the default on PATH.
COPY --from=eclipse-temurin:8-jdk-noble@sha256:8c506669c3cb1b0d47d88954e9d119b6fd8459396dcf2f9926fb42fc2cad8259  /opt/java/openjdk /opt/java/temurin-8
COPY --from=eclipse-temurin:17-jdk-noble@sha256:577fa5d980cb739487b0799a26f1acedcb0eb5b2987db536c14419ada7338521 /opt/java/openjdk /opt/java/temurin-17
COPY --from=eclipse-temurin:21-jdk-noble@sha256:abf9481575ec50158e91bca2e040d1b2084a19d1489a8be3ec5867ecb24dc902 /opt/java/openjdk /opt/java/temurin-21
ENV JAVA_HOME=/opt/java/temurin-21
ENV PATH="$JAVA_HOME/bin:$PATH"

# Maven, copied from the official image and linked onto PATH.
COPY --from=maven:3.9.11-eclipse-temurin-21@sha256:463a1849665463254b2dd56e3a5b316f1596bc93d0571065c06ea05bb48ab8f4 /usr/share/maven /opt/maven
RUN ln -s /opt/maven/bin/mvn /usr/local/bin/mvn

# The dependency cache lives outside any home directory, so the tool layer can
# make what the case image fetched as root readable by the non-root runner
# (share-build-caches.sh). MAVEN_ARGS applies to every `mvn` invocation: it
# points the local repository at the shared cache and makes the three JDK
# toolchains available. At run time the cache is read-only and there is no
# network, so the case image must fetch every dependency (and the Surefire
# provider) at build time.
ENV MAVEN_CACHE_DIR=/var/cache/maven
ENV MAVEN_ARGS="-Dmaven.repo.local=/var/cache/maven/repository --toolchains /opt/maven/conf/toolchains.xml"
RUN mkdir -p /var/cache/maven/repository && \
    printf '%s\n' \
      '<?xml version="1.0" encoding="UTF-8"?>' \
      '<toolchains>' \
      '  <toolchain><type>jdk</type><provides><version>8</version></provides><configuration><jdkHome>/opt/java/temurin-8</jdkHome></configuration></toolchain>' \
      '  <toolchain><type>jdk</type><provides><version>17</version></provides><configuration><jdkHome>/opt/java/temurin-17</jdkHome></configuration></toolchain>' \
      '  <toolchain><type>jdk</type><provides><version>21</version></provides><configuration><jdkHome>/opt/java/temurin-21</jdkHome></configuration></toolchain>' \
      '</toolchains>' > /opt/maven/conf/toolchains.xml

# SSE-Bench Shared Assets (ver 1.0)
ENV PATH="/opt/venv/bin:$PATH"
COPY --from=ghcr.io/astral-sh/uv:0.12.20@sha256:100047e74f30778ab704942321a09750d6158739573ff58bf3924085cc6cd2d8 /uv /uvx /bin/
