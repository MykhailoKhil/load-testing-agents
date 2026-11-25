FROM python:3.12-slim
WORKDIR /srv
COPY pyproject.toml .
RUN pip install --no-cache-dir .
COPY app ./app
ARG GIT_SHA=unknown
ENV GIT_SHA=$GIT_SHA
RUN mkdir -p /srv/artifacts && chown nobody /srv/artifacts
USER nobody
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
