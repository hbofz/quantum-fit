# The agent's workspace: a long-lived, network-less container per session with a broad set of data, optimisation,
# geography, domain, chart and document libraries. Python versions are pinned in requirements.txt.
FROM python:3.12.16-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b
ENV DEBIAN_FRONTEND=noninteractive PIP_NO_CACHE_DIR=1 PYTHONDONTWRITEBYTECODE=1 MPLBACKEND=Agg \
    OMP_NUM_THREADS=2 OPENBLAS_NUM_THREADS=2 MKL_NUM_THREADS=2 NUMBA_NUM_THREADS=2 \
    HOME=/workspace/.home PYTHONPATH=/opt/workspace
RUN apt-get update && apt-get install -y --no-install-recommends \
        libreoffice-writer-nogui libreoffice-calc-nogui libreoffice-impress-nogui \
        poppler-utils ripgrep fd-find pandoc fonts-dejavu-core fonts-liberation2 fonts-noto-core \
        libgomp1 procps file less \
    && ln -s /usr/bin/fdfind /usr/local/bin/fd \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt && rm /tmp/requirements.txt
# LibreOffice finds its default profile folder through the user database, which has no entry for the host uid.
RUN sed -i 's|^UserInstallation=.*|UserInstallation=file:///workspace/.home/.libreoffice|' \
        /usr/lib/libreoffice/program/bootstraprc
COPY workspace.py /opt/workspace/workspace.py
WORKDIR /workspace
