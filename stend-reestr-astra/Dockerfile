FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY service_b_business/requirements.txt service_b_business/requirements.txt
COPY service_c_db/requirements.txt service_c_db/requirements.txt
RUN pip install --no-cache-dir -r service_b_business/requirements.txt -r service_c_db/requirements.txt \
    && useradd --system --uid 10001 --create-home app
COPY --chown=app:app service_b_business service_b_business
COPY --chown=app:app service_c_db service_c_db
USER app
