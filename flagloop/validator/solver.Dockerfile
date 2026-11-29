# Solver image (PROJECT.md §7.3): runs generated solve.py, piped in via stdin.
#   docker build -f flagloop/validator/solver.Dockerfile -t flagloop/solver .
FROM python:3.12-slim
RUN pip install --no-cache-dir requests==2.32.3 pycryptodome==3.20.0 \
 && useradd --uid 1000 --create-home solver
USER 1000:1000
WORKDIR /home/solver
ENTRYPOINT []
