ARG MAVEN_IMAGE=maven:3.9.12-eclipse-temurin-21@sha256:c3c9d3ac4ce8431a3995c0318b8d390f448e693dd4fabc16e9b68d2e1f3d7b46

FROM postgres:17.7-bookworm AS backup-acceptance
RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 python3-venv \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY backend/requirements.lock /app/backend/requirements.lock
COPY backend/a_system /app/backend/a_system
RUN python3 -m venv /opt/a-system-venv \
    && /opt/a-system-venv/bin/pip install --no-cache-dir -r /app/backend/requirements.lock
COPY alembic.ini /app/alembic.ini
COPY migrations /app/migrations
COPY scripts /app/scripts
ENV PATH=/opt/a-system-venv/bin:$PATH \
    PYTHONPATH=/app/backend
CMD ["/app/scripts/verify_backup.sh"]

FROM ${MAVEN_IMAGE} AS java-tools

FROM ${MAVEN_IMAGE} AS java-security-patches
RUN curl --fail --silent --show-error --location \
      https://repo1.maven.org/maven2/com/google/guava/guava/33.7.2-jre/guava-33.7.2-jre.jar \
      --output /guava-33.7.2-jre.jar \
    && echo 'b530942257fb935f8b2cfaa5f8eb5bd59c555fd8e8d01b8ce98912e077ea606c  /guava-33.7.2-jre.jar' \
      | sha256sum --check --strict \
    && curl --fail --silent --show-error --location \
      https://repo1.maven.org/maven2/org/codehaus/plexus/plexus-utils/3.6.1/plexus-utils-3.6.1.jar \
      --output /plexus-utils-3.6.1.jar \
    && echo '05a63effd67e2d6b9d610cc82e2bd7473289d34802e57a529b28110f28af5679  /plexus-utils-3.6.1.jar' \
      | sha256sum --check --strict

FROM python:3.12.12-slim-trixie AS backend-runtime
ARG DEBIAN_MIRROR=deb.debian.org
ARG PIP_INDEX_URL=https://pypi.org/simple
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    JAVA_HOME=/opt/java/openjdk \
    MAVEN_HOME=/usr/share/maven \
    PATH=/opt/java/openjdk/bin:/usr/share/maven/bin:$PATH
WORKDIR /app
COPY --from=java-tools /opt/java/openjdk /opt/java/openjdk
COPY --from=java-tools /usr/share/maven /usr/share/maven
RUN sed -i "s|deb.debian.org|${DEBIAN_MIRROR}|g" /etc/apt/sources.list.d/debian.sources \
    && apt-get update \
    && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
COPY backend/pyproject.toml /app/backend/pyproject.toml
COPY backend/requirements.lock /app/backend/requirements.lock
COPY backend/acceptance-requirements.lock /app/backend/acceptance-requirements.lock
RUN pip install --no-cache-dir -r /app/backend/requirements.lock
COPY backend/a_system /app/backend/a_system
RUN pip install --no-cache-dir --no-deps /app/backend
COPY alembic.ini /app/alembic.ini
COPY migrations /app/migrations
COPY --from=java-security-patches /guava-33.7.2-jre.jar /usr/share/maven/lib/
COPY --from=java-security-patches /plexus-utils-3.6.1.jar /usr/share/maven/lib/
RUN rm /usr/share/maven/lib/guava-33.5.0-jre.jar \
    /usr/share/maven/lib/plexus-utils-3.6.0.jar
ENV PYTHONPATH=/app/backend

FROM backend-runtime AS acceptance
RUN pip install --no-cache-dir -r /app/backend/acceptance-requirements.lock
COPY backend/postgres_tests /app/backend/postgres_tests
COPY fixtures /app/fixtures
COPY scripts /app/scripts
CMD ["/app/scripts/verify_postgres.sh"]

FROM node:20.19.6-bookworm-slim AS frontend-build
WORKDIR /src/frontend
COPY frontend/package*.json ./
RUN if [ ! -f package-lock.json ]; then \
      echo 'not-run: frontend/package-lock.json is missing' >&2; \
      exit 3; \
    fi \
    && test "$(node --version)" = "v20.19.6" \
    && test "$(npm --version)" = "10.8.2"
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM backend-runtime AS runtime
COPY --from=frontend-build /src/frontend/dist /app/frontend/dist
ENV A_SYSTEM_FRONTEND_ROOT=/app/frontend/dist
CMD ["uvicorn", "a_system.main:app", "--host", "0.0.0.0", "--port", "8000"]

FROM runtime AS final

