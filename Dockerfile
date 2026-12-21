# syntax=docker/dockerfile:1
ARG PYTHON_IMAGE=python:3.15-slim-bookworm@sha256:703fe652e2a2e47adbeaad9e7513221004a80f013c7c2e01a5ddccf2854c43cc

FROM ${PYTHON_IMAGE} AS build
WORKDIR /src
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir build==1.6.1 && python -m build --wheel --outdir /dist

FROM ${PYTHON_IMAGE}
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    HOME=/tmp \
    WA_DATA_DIR=/data \
    WA_HOST=0.0.0.0 \
    WA_PORT=8080 \
    TZ=UTC
WORKDIR /app
COPY requirements.txt ./
COPY --from=build /dist/*.whl /tmp/wheels/
# Chromium and its libraries; Xvfb so it can run headed; Mesa Vulkan for the optional GPU; libatomic1 for
# Playwright's bundled Node; a desktop-sized font set so pages render as on a desktop.
# pip goes afterwards: the runtime doesn't need it and its vendored packages trip the vulnerability scan.
# APT_REFRESH (CI passes the date) re-runs this layer daily so new Debian security fixes are picked up.
ARG APT_REFRESH=
RUN echo "packages as of ${APT_REFRESH:-build time}" \
 && apt-get update \
 && apt-get upgrade -y \
 && apt-get install -y --no-install-recommends xvfb tzdata mesa-vulkan-drivers libvulkan1 libatomic1 \
      fonts-liberation fonts-liberation2 fonts-noto-color-emoji fonts-dejavu-core fonts-dejavu-extra \
      fonts-noto-core fonts-noto-cjk fonts-freefont-ttf fonts-croscore fonts-crosextra-carlito \
      fonts-crosextra-caladea fonts-urw-base35 \
 && pip install -r requirements.txt \
 && pip install --no-deps /tmp/wheels/*.whl \
 && retry() { for i in 1 2 3; do "$@" && return 0; echo "retry $i: $*" >&2; sleep $((i * 10)); done; return 1; } \
 && retry playwright install --with-deps chromium \
 && { pip uninstall -y setuptools wheel || true; } \
 && pip uninstall -y pip \
 && rm -rf /tmp/wheels /usr/local/lib/python3.*/ensurepip /usr/local/bin/pip* /root/.cache /var/lib/apt/lists/* \
 && useradd --uid 1000 --create-home --home-dir /home/app app \
 && mkdir -p /data && chown app /data && chmod 700 /data
ARG APP_VERSION=dev
ARG GIT_SHA=
LABEL org.opencontainers.image.title="Web Autopilot" \
      org.opencontainers.image.version="${APP_VERSION}" \
      org.opencontainers.image.revision="${GIT_SHA}"
# Files owned by root, process runs as non-root: the app can't modify itself
USER app
VOLUME ["/data"]
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=3s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=2).status != 200)"
ENTRYPOINT ["web-autopilot"]
CMD ["serve"]
