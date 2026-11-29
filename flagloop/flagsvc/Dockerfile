# Build from the repo root: docker build -f flagloop/flagsvc/Dockerfile -t flagloop/flagsvc .
FROM python:3.14-slim
RUN useradd --uid 1000 --create-home app
WORKDIR /app
COPY flagloop/__init__.py flagloop/__init__.py
COPY flagloop/flagsvc/ flagloop/flagsvc/
USER 1000:1000
EXPOSE 8080
CMD ["python", "-m", "flagloop.flagsvc.server"]
