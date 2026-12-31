FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 HOST=0.0.0.0 SUPPORTPILOT_DB=/data/supportpilot.db
COPY requirements.lock .
RUN pip install --no-cache-dir -r requirements.lock
COPY supportpilot supportpilot
COPY policies policies
RUN useradd --create-home app && mkdir /data && chown app /data
USER app
VOLUME /data
EXPOSE 8000
HEALTHCHECK --start-period=20s CMD python -c "import urllib.request as u; u.urlopen('http://localhost:8000/api/health', timeout=5)"
CMD ["python", "-m", "supportpilot"]
