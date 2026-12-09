# -- Build: install the runtime dependencies into a virtual environment -------

FROM python:3.13-slim-bookworm AS build
COPY --from=docker.io/astral/uv:0.13.13 /uv /bin/

ENV UV_LINK_MODE=copy \
    UV_NO_CACHE=1 \
    UV_PYTHON_DOWNLOADS=never

# ICOremote comes from its git repository (see `[tool.uv.sources]`)
RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Dependencies first: this layer is reused as long as they do not change
# (`uv.lock` is not part of the repository: it is used if it exists)
COPY pyproject.toml uv.loc[k] ./
RUN uv sync --no-default-groups --no-install-project --extra remote

# The API itself, installed into the environment (not linked to the sources)
COPY README.md ./
COPY icoapi icoapi
RUN uv sync --no-default-groups --no-editable --extra remote

# -- Runtime ------------------------------------------------------------------

FROM python:3.13-slim-bookworm

# `python-can` needs the `ip` command to find SocketCAN interfaces
RUN apt-get update \
    && apt-get install -y --no-install-recommends iproute2 \
    && rm -rf /var/lib/apt/lists/*

# The virtual environment has to keep the path it was created in
COPY --from=build /app/.venv /app/.venv

# Measurements, configuration files and logs are stored in `/data`
ENV PATH="/app/.venv/bin:$PATH" \
    ICOAPI_DATA_DIR=/data \
    VITE_API_PORT=33215

VOLUME /data
WORKDIR /app

EXPOSE 33215

# The slim image has neither `curl` nor `wget`
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"VITE_API_PORT\"]}/api/v1/health', timeout=3)"

CMD ["icoapi"]
