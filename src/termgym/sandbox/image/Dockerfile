FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
RUN apt-get update \
 && apt-get install -y --no-install-recommends file jq unzip zip \
 && rm -rf /var/lib/apt/lists/*
RUN useradd --uid 1000 --create-home agent && mkdir /workspace && chown agent /workspace
ENV TZ=UTC LANG=C.UTF-8 LC_ALL=C.UTF-8 HOME=/tmp PYTHONDONTWRITEBYTECODE=1
USER agent
WORKDIR /workspace
