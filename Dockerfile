FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt && useradd --uid 10001 --create-home clubshare
COPY --chown=clubshare:clubshare . /app
RUN mkdir -p /app/media /app/staticfiles && chown -R clubshare:clubshare /app/media /app/staticfiles
USER clubshare
EXPOSE 8000
CMD ["sh", "/app/docker/entrypoint.sh"]
