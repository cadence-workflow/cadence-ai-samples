FROM python:3.13-slim
WORKDIR /app
ENV OPENAI_AGENTS_DISABLE_TRACING=1
COPY requirements-sandbox.txt ./
RUN --mount=type=secret,id=pip_cert \
    if [ -s /run/secrets/pip_cert ]; then \
        cat /etc/ssl/certs/ca-certificates.crt /run/secrets/pip_cert > /tmp/pip-ca.pem \
        && export PIP_CERT=/tmp/pip-ca.pem; \
    fi \
    && pip install --no-cache-dir -r requirements-sandbox.txt \
    && rm -f /tmp/pip-ca.pem
COPY actor.py ./
USER 65532:65532
ENTRYPOINT ["python", "-B", "actor.py"]
