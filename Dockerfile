FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2 AS base
FROM base AS build
COPY deploy/uv.txt /opt/uv.txt
RUN python -m pip install --no-cache-dir --only-binary=:all: --require-hashes -r /opt/uv.txt
WORKDIR /opt/app
COPY pyproject.toml uv.lock ./
ENV UV_PROJECT_ENVIRONMENT=/opt/runtime UV_PYTHON_DOWNLOADS=never
RUN uv sync --locked --no-dev --no-install-project --no-build --no-cache
COPY src/youtube_mcp /opt/runtime/lib/python3.12/site-packages/youtube_mcp
RUN chmod -R u=rwX,go=rX /opt/runtime/lib/python3.12/site-packages/youtube_mcp
RUN printf '%s\n' '#!/opt/runtime/bin/python' 'from youtube_mcp.server import main' 'main()' > /opt/runtime/bin/youtube-studio-mcp && chmod 0555 /opt/runtime/bin/youtube-studio-mcp

# Explicit --target consent only. Runtime keeps its original dependency set.
FROM build AS consent-build
RUN uv sync --locked --no-dev --extra provision --no-install-project --no-build --no-cache

FROM base AS consent
COPY --from=consent-build /opt/runtime /opt/runtime
COPY src/youtube_mcp /opt/runtime/lib/python3.12/site-packages/youtube_mcp
RUN chmod -R u=rwX,go=rX /opt/runtime/lib/python3.12/site-packages/youtube_mcp
COPY --chmod=0644 deploy/consent.py /opt/consent.py
USER 10001:10001
RUN /opt/runtime/bin/python -IB -c 'from pathlib import Path; import youtube_mcp.auth; assert Path("/opt/consent.py").read_bytes()'
ENTRYPOINT ["/opt/runtime/bin/python","-I","-B","-u","/opt/consent.py"]

FROM base AS runtime
LABEL org.opencontainers.image.source="https://github.com/sledgemasterrrr/youtube-mcp-server" \
      org.opencontainers.image.licenses="MIT"
ENV PATH=/opt/runtime/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY --from=build /opt/runtime /opt/runtime
COPY LICENSE /opt/LICENSE
USER 10001:10001
WORKDIR /opt
HEALTHCHECK --interval=45s --timeout=15s --start-period=30s --retries=3 CMD ["youtube-studio-mcp","health"]
ENTRYPOINT ["youtube-studio-mcp"]
CMD ["http","--container"]
