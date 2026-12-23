FROM python:3.14-alpine AS build
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /bin/uv
WORKDIR /app
ENV UV_PROJECT_ENVIRONMENT=/venv UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
COPY backend/pyproject.toml backend/uv.lock ./
RUN --mount=type=secret,id=ca,required=false sh -c 'if [ -s /run/secrets/ca ]; then export SSL_CERT_FILE=/run/secrets/ca; fi; uv sync --frozen --no-dev --no-install-project'
COPY backend/hudutools ./hudutools
RUN --mount=type=secret,id=ca,required=false sh -c 'if [ -s /run/secrets/ca ]; then export SSL_CERT_FILE=/run/secrets/ca; fi; uv sync --frozen --no-dev --no-editable'

FROM python:3.14-alpine
# Security updates of the base image, and no package installer in the running container
RUN --mount=type=secret,id=ca,required=false sh -c 'if [ -s /run/secrets/ca ]; then export SSL_CERT_FILE=/run/secrets/ca; fi; apk upgrade --no-cache'
RUN pip uninstall -y pip setuptools 2>/dev/null; rm -rf /usr/local/lib/python3.*/ensurepip; adduser -D -H -u 10001 app && mkdir /data && chown app /data
COPY --from=build /venv /venv
COPY db/*.sql /app/db/
ENV PATH=/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER 10001
CMD ["uvicorn", "hudutools.api.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header", "--no-access-log"]
