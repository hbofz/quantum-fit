# The whole site in one image: the web app, Pasqal's emulators, Chromium for screenshots, and the docker client it
# starts workspace containers with. Build it from the top of the repository:
#   docker build -f docker/app/Dockerfile -t ghcr.io/hbofz/quantum-fit-app:1 .
FROM node:24-slim@sha256:57701ab7c5e907b8a28c043c4ae5dad66156fc2016bc05602f07d688cf2c0202 AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

FROM python:3.12.16-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b
ENV PYTHONUNBUFFERED=1 UV_NO_CACHE=1 UV_PYTHON_DOWNLOADS=never PLAYWRIGHT_BROWSERS_PATH=/opt/browsers \
    PATH=/app/.venv/bin:$PATH
RUN apt-get update && apt-get install -y --no-install-recommends socat && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 1000 --create-home qfit
COPY --from=ghcr.io/astral-sh/uv:0.12.17@sha256:10787c682e4184e4f290de1171fd4703dc63de99221f10fe1c99002ce7fa9acc \
    /uv /usr/local/bin/uv
COPY --from=docker:29.10.2-cli@sha256:cc8dfc3346c62e18fef4a763004e6a4a09edbe23c2796b5a531bc416fea27439 \
    /usr/local/bin/docker /usr/local/bin/docker
WORKDIR /app

# the emulators come first: they are the largest layer and change least
COPY deploy/make-emu-venv.sh deploy/
COPY qfit/quantum/emu_runner.py qfit/quantum/
RUN deploy/make-emu-venv.sh /opt/emu-venv

COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project --compile-bytecode
RUN playwright install --with-deps chromium && rm -rf /var/lib/apt/lists/*

# by name, so nothing else lying in the checkout ends up in a public image
COPY README.md LICENSE ./
COPY qfit qfit
COPY samples samples
COPY docs/reference docs/reference
COPY docker/workspace docker/workspace
COPY docker/app/entrypoint.sh docker/app/settings.py docker/app/
COPY --from=web /web/dist web/dist
RUN uv sync --frozen --no-dev --compile-bytecode
EXPOSE 8480
ENTRYPOINT ["/app/docker/app/entrypoint.sh"]
