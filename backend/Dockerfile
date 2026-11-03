# TickLock backend image: API, Engine, dead-man watchdog and research jobs.
# Base pinned by digest (Docker official image, served from the AWS ECR Public mirror).
FROM public.ecr.aws/docker/library/python:3.12-slim-bookworm@sha256:e697c81897302a4c4333bade000d98038fbb21eb064f8ee1fd42d02ebcd9d337

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

# libgomp1: LightGBM runtime. curl: container health checks. postgresql-client: backups.
RUN apt-get update \
 && apt-get install -y --no-install-recommends libgomp1 curl ca-certificates postgresql-client \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt requirements-research.txt ./
# An extra CA bundle can be passed as a build secret for TLS-inspecting networks (local sandboxes);
# production builds don't pass one.
RUN --mount=type=secret,id=extra_ca,required=false \
    if [ -s /run/secrets/extra_ca ]; then export PIP_CERT=/run/secrets/extra_ca; fi \
 && pip install --require-hashes -r requirements.txt \
 && pip install --require-hashes --no-deps -r requirements-research.txt

COPY alembic.ini pyproject.toml ./
COPY migrations ./migrations
COPY ticklock ./ticklock

# Source must be readable by the service user whatever umask the build host used.
RUN chmod -R a+rX /app \
 && useradd --system --uid 10001 --home-dir /app --shell /usr/sbin/nologin ticklock \
 && mkdir -p /var/lib/ticklock/uploads /var/lib/ticklock/data \
 && chown -R 10001:10001 /var/lib/ticklock

ARG GIT_COMMIT=unknown
ENV TICKLOCK_GIT_COMMIT=${GIT_COMMIT}
USER 10001
EXPOSE 8080
CMD ["uvicorn", "ticklock.api.app:app", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers", "--forwarded-allow-ips", "*"]
