# L1 tools image (V6, PROJECT.md §8): sqlmap + ffuf against a challenge in ctf-internal.
#   docker build -f flagloop/validator/tools.Dockerfile -t flagloop/tools .
# Runs only via docker_run.py (hardened, no volumes). Downloads happen at build time only, pinned + checksummed.
FROM python:3.12-slim
ARG FFUF_VERSION=2.1.0
ARG FFUF_SHA256=fc2c82736c14dcbea4daf3d3cf3878c1c4773008ba45c2bc0fceba7d17b40bb5
RUN python -c "import urllib.request as u; u.urlretrieve('https://github.com/ffuf/ffuf/releases/download/v${FFUF_VERSION}/ffuf_${FFUF_VERSION}_linux_amd64.tar.gz', '/tmp/ffuf.tgz')" \
 && echo "${FFUF_SHA256}  /tmp/ffuf.tgz" | sha256sum -c - \
 && tar -xzf /tmp/ffuf.tgz -C /usr/local/bin ffuf && rm /tmp/ffuf.tgz \
 && pip install --no-cache-dir sqlmap==1.10.11 \
 && useradd --uid 1000 --create-home tools
COPY flagloop/validator/wordlist.txt /opt/wordlist.txt
# read-only root fs: sqlmap and ffuf write only below HOME=/tmp (tmpfs)
ENV HOME=/tmp
USER 1000:1000
WORKDIR /tmp
ENTRYPOINT []
