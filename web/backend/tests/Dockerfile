FROM hudutools-backend
USER root
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /bin/uv
RUN --mount=type=secret,id=ca,required=false sh -c 'if [ -s /run/secrets/ca ]; then export SSL_CERT_FILE=/run/secrets/ca; fi; uv pip install -q --python /venv/bin/python python-multipart'
COPY backend/tests/mock_apis.py /app/mock_apis.py
USER 10001
CMD ["python", "/app/mock_apis.py"]
