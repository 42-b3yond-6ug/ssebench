# Debian's build-essential, git and the headers that common sdists compile
# against come with this image. Its interpreter is in /usr/local/bin, on the
# PATH that su gives the agent, and so are the commands that pip installs.
FROM python:3.12.16-bookworm@sha256:1881c05f01b230414fa4b1fc23f0ac4890a34d1ebdfddbf8e06324dc0bf02ff3
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && \
  apt-get install -y --no-install-recommends \
  jq && \
  apt-get clean && \
  rm -rf /var/lib/apt/lists/*

# No bytecode is written next to sources: neither the agent's tree nor the
# copies that checks run on collect __pycache__ directories. The upstream image
# ships its standard library without bytecode, which no later run may write
# (site-packages and the library are root's), so it is compiled here once; pip
# compiles what it installs.
ENV PYTHONDONTWRITEBYTECODE=1
RUN python -m compileall -q /usr/local/lib/python3.12

# A case image installs a project's dependencies, but not the project, into
# this interpreter's site-packages, as root; at run time they are read-only and
# there is no network. See "Python tasks" in docs/guides/add-a-task.md.
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_ROOT_USER_ACTION=ignore

# SSE-Bench Shared Assets (ver 1.0)
COPY --from=ghcr.io/astral-sh/uv:0.12.20@sha256:100047e74f30778ab704942321a09750d6158739573ff58bf3924085cc6cd2d8 /uv /uvx /bin/
