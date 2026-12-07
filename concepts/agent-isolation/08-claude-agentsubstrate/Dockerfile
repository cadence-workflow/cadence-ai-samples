FROM python:3.13-slim
WORKDIR /app
COPY actor.py fixture.py ./
USER 65532:65532
ENTRYPOINT ["python", "-B", "actor.py"]
