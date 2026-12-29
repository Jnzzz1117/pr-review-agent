FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv/review
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt && python -m pip check
RUN useradd --create-home --uid 10001 reviewer && chown reviewer:reviewer /srv/review
COPY app/ app/
COPY alembic.ini ./
COPY tests/fixtures/ tests/fixtures/
USER reviewer
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
