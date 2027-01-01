# Only for measuring the image size (docs/RESULTS.md). Build from the repo root: docker build -f django/Dockerfile .
FROM python:3.13-slim
WORKDIR /app
COPY django/requirements.txt django/
RUN pip install --no-cache-dir -r django/requirements.txt
COPY shared shared
COPY django django
USER nobody
CMD ["python", "-m", "gunicorn", "-c", "django/gunicorn.conf.py"]
