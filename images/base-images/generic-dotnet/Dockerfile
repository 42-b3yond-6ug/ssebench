FROM ubuntu:noble-20260911@sha256:008173c23f95b170204355c12626cb5a965d779a7e1283b09e9cffbb1bf33ca3 AS dotnet
# .NET projects target many versions, so the SDKs of .NET 8, 9 and 10 sit side
# by side in one installation, with their runtimes and ASP.NET Core. The muxer
# and host of .NET 10 come last, and run every SDK and runtime here. The .NET 6
# runtimes run test projects that still target net6.0. A project picks an SDK
# with global.json (see "C# tasks" in docs/guides/add-a-task.md); without one
# it gets SDK 10.
COPY --from=mcr.microsoft.com/dotnet/aspnet:6.0.36-jammy@sha256:fa7ba89943ad8bc2c263eba54bd0e0f7b7fcb7a2793a2194640533b458a758ab /usr/share/dotnet/shared /usr/share/dotnet/shared
COPY --from=mcr.microsoft.com/dotnet/sdk:8.0.428-noble@sha256:3d5cad4bb76fd0130aefd6c629f7267c4aad40cccc86f7fbd1c81e277b58493b /usr/share/dotnet /usr/share/dotnet
COPY --from=mcr.microsoft.com/dotnet/sdk:9.0.321-noble@sha256:eeaa543fc683baaae7389e83786f749add545f68cd2fecff19212f23a3bec58f /usr/share/dotnet /usr/share/dotnet
COPY --from=mcr.microsoft.com/dotnet/sdk:10.0.405-noble@sha256:aff8e56307cc2389d1b07d60a2d9512402361d445be6e24630e1edf89ae50bcd /usr/share/dotnet /usr/share/dotnet
# The SDKs carry many of the same files; one layer stores each of them once.
RUN hardlink --ignore-time /usr/share/dotnet

FROM ubuntu:noble-20260911@sha256:008173c23f95b170204355c12626cb5a965d779a7e1283b09e9cffbb1bf33ca3
ENV DEBIAN_FRONTEND=noninteractive
# libicu74, libssl3t64 and zlib1g are what the .NET runtime loads; ICU stays,
# so cultures and collation behave as on a developer's machine.
RUN apt-get update && \
  apt-get install -y --no-install-recommends \
  build-essential \
  ca-certificates \
  curl \
  git \
  jq \
  libicu74 \
  libssl3t64 \
  make \
  patch \
  procps \
  tzdata \
  unzip \
  wget \
  xz-utils \
  zip \
  zlib1g && \
  apt-get clean && \
  rm -rf /var/lib/apt/lists/*

COPY --from=dotnet /usr/share/dotnet /usr/share/dotnet

# The agent starts through su, which resets PATH, so dotnet is also linked
# into /usr/local/bin. An app's native launcher (bin/.../<App>) finds the
# runtimes through DOTNET_ROOT, or install_location without it.
ENV DOTNET_ROOT=/usr/share/dotnet
ENV PATH="$DOTNET_ROOT:$PATH"
RUN ln -s /usr/share/dotnet/dotnet /usr/local/bin/dotnet && \
    mkdir -p /etc/dotnet && echo /usr/share/dotnet > /etc/dotnet/install_location

# No telemetry, banner, development certificate or workload update check: the
# first two write to the home directory, the last two need a network. Builds
# leave no MSBuild node or compiler server running after they finish, unless
# a project sets UseSharedCompilation itself. NuGetAudit is an MSBuild
# property: auditing fetches vulnerability data that an offline restore cannot
# reach, and its warnings fail projects that treat warnings as errors.
ENV DOTNET_CLI_TELEMETRY_OPTOUT=1 \
    DOTNET_NOLOGO=1 \
    DOTNET_SKIP_FIRST_TIME_EXPERIENCE=1 \
    DOTNET_GENERATE_ASPNET_CERTIFICATE=false \
    DOTNET_CLI_WORKLOAD_UPDATE_NOTIFY_DISABLE=1 \
    DOTNET_RUNNING_IN_CONTAINER=true \
    MSBUILDDISABLENODEREUSE=1 \
    DOTNET_CLI_USE_MSBUILD_SERVER=0 \
    UseSharedCompilation=false \
    NuGetAudit=false

# NuGet's global packages folder lives outside any home directory, so the tool
# layer can let every user read what the case image restored
# (share-build-caches.sh). At run time it is read-only and there is no
# network, so the case image restores every project that a check builds, the
# test projects and the proof of concept's included. A restore then finds
# every package here and writes only the project's obj/ and the home
# directory of whoever runs it.
ENV NUGET_PACKAGES=/var/cache/nuget/packages \
    NUGET_XMLDOC_MODE=skip
RUN mkdir -p /var/cache/nuget/packages

# SSE-Bench Shared Assets (ver 1.0)
ENV PATH="/opt/venv/bin:$PATH"
COPY --from=ghcr.io/astral-sh/uv:0.12.20@sha256:100047e74f30778ab704942321a09750d6158739573ff58bf3924085cc6cd2d8 /uv /uvx /bin/
