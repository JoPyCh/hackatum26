# Fixed per template. Build context: the challenge's src/ (the generator copies
# app.py, requirements.txt and _base/flag_middleware.py there).
#   docker build -f <challenge>/Dockerfile <challenge>/src
FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY flag_middleware.py app.py ./
USER 1000:1000
EXPOSE 5000
CMD ["python", "app.py"]
