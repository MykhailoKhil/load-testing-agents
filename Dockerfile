FROM python:3.13-slim
WORKDIR /srv
# Exact versions with hashes (regenerate with scripts/lock.sh): the image is the same every time it is built.
COPY requirements.lock .
RUN pip install --no-cache-dir --require-hashes -r requirements.lock
COPY app ./app
ARG GIT_SHA=unknown
ENV GIT_SHA=$GIT_SHA
RUN mkdir -p /srv/artifacts && chown nobody /srv/artifacts
USER nobody
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
