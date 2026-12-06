FROM ubuntu:noble-20260911@sha256:008173c23f95b170204355c12626cb5a965d779a7e1283b09e9cffbb1bf33ca3
ENV DEBIAN_FRONTEND=noninteractive

# A UTF-8 locale, so that the JVM's default charset and sun.jnu.encoding (file
# names, arguments) are UTF-8 rather than the ASCII of the C locale: without
# it, builds mangle non-ASCII sources, resource file names and Javadoc.
# sun.jnu.encoding follows the locale even on JDK 18 and newer. C.UTF-8 comes
# with glibc. java.awt.Font needs fontconfig.
ENV LANG=C.UTF-8 \
    LC_ALL=C.UTF-8
RUN apt-get update && \
  apt-get install -y --no-install-recommends \
  build-essential \
  ca-certificates \
  curl \
  fontconfig \
  git \
  jq \
  make \
  patch \
  procps \
  tzdata \
  unzip \
  wget \
  xz-utils \
  zip && \
  apt-get clean && \
  rm -rf /var/lib/apt/lists/*

# Java projects span many Java versions, so four Temurin JDKs sit side by side.
# A task that needs another JDK than 21 sets JAVA_HOME and PATH in its scripts
# (see "Java tasks" in docs/guides/add-a-task.md). JDK 17 stays at 17.0.20.1:
# the time-zone data of 17.0.21 changes the daylight-saving short names of some
# zones, which date-formatting tests compare.
COPY --from=eclipse-temurin:8u514-b01-jdk-noble@sha256:72c68800a5871c90d5a79d10cf8f5d1d99a0e376d17a523401b60ed870891ef7 /opt/java/openjdk /opt/java/temurin-8
COPY --from=eclipse-temurin:11.0.33.1_1-jdk-noble@sha256:d0b4047042efa7312042c789534c99ba52c493fc729cb7dc303d8173316f8b75 /opt/java/openjdk /opt/java/temurin-11
COPY --from=eclipse-temurin:17.0.20.1_1-jdk-noble@sha256:53686f59c44e08ac3310d39ef9c3e3d3bb03370366d9c45802229c86fa2d8369 /opt/java/openjdk /opt/java/temurin-17
COPY --from=eclipse-temurin:21.0.13.1_2-jdk-noble@sha256:43151467884a80872f6b3683c08969a8d07188ce3d0c357da52bb7e931c350c1 /opt/java/openjdk /opt/java/temurin-21
COPY --from=maven:3.9.11-eclipse-temurin-21-noble@sha256:6fdc855a6ed81d288ca7ca37ac6ff5e9308b612485c0801d70b25a858c83d237 /usr/share/maven /opt/maven

# JDK 21 is the default. The agent starts through su, which resets PATH, so
# its commands and mvn are also linked into /usr/local/bin.
ENV JAVA_HOME=/opt/java/temurin-21
ENV PATH="$JAVA_HOME/bin:$PATH"
RUN ln -s /opt/java/temurin-21/bin/* /opt/maven/bin/mvn /usr/local/bin/

# The Maven repository lives outside any home directory, so the tool layer can
# let every user read what the case image fetched (share-build-caches.sh). At
# run time it is read-only and there is no network, so the case image must
# fetch every dependency and plugin, the test provider included. MAVEN_ARGS
# applies to every mvn command. toolchains.xml offers all four JDKs, so a
# build that requires a toolchain (maven-toolchains-plugin) finds it offline.
ENV MAVEN_CACHE_DIR=/var/cache/maven
ENV MAVEN_ARGS="-Dmaven.repo.local=/var/cache/maven/repository --toolchains /opt/maven/conf/toolchains.xml"
RUN mkdir -p /var/cache/maven/repository && \
    { echo '<?xml version="1.0" encoding="UTF-8"?>'; \
      echo '<toolchains>'; \
      for v in 8 11 17 21; do \
        echo "  <toolchain><type>jdk</type><provides><version>$v</version></provides><configuration><jdkHome>/opt/java/temurin-$v</jdkHome></configuration></toolchain>"; \
      done; \
      echo '</toolchains>'; } > /opt/maven/conf/toolchains.xml

# Gradle for a project without a wrapper; a project with one gets the Gradle
# version that its wrapper names, which the case image downloads.
COPY --from=gradle:8.14.8-jdk21-noble@sha256:0e135e8bed414358490af1b62ebc251d9608e8824798e40118cbc47f0f3dc016 /opt/gradle /opt/gradle/gradle-8.14.8
RUN ln -s /opt/gradle/gradle-8.14.8/bin/gradle /usr/local/bin/gradle

# The case image's builds fill this Gradle home as root: the distributions that
# wrappers download and the dependency cache. At run time it is read-only and
# there is no network. The runner and the agent each get a Gradle home of their
# own, made from it by the tool layer (gradle-home.sh), with its gradle.properties
# and with this home's dependency cache as their read-only cache
# (GRADLE_RO_DEP_CACHE). Builds run without a daemon, so none outlives a check,
# and find the four JDKs as toolchains instead of downloading one.
ENV GRADLE_USER_HOME=/var/cache/gradle
RUN mkdir -p /var/cache/gradle && \
    { echo 'org.gradle.daemon=false'; \
      echo 'org.gradle.java.installations.auto-download=false'; \
      echo 'org.gradle.java.installations.paths=/opt/java/temurin-8,/opt/java/temurin-11,/opt/java/temurin-17,/opt/java/temurin-21'; \
    } > /var/cache/gradle/gradle.properties

# SSE-Bench Shared Assets (ver 1.0)
ENV PATH="/opt/venv/bin:$PATH"
COPY --from=ghcr.io/astral-sh/uv:0.12.20@sha256:100047e74f30778ab704942321a09750d6158739573ff58bf3924085cc6cd2d8 /uv /uvx /bin/
