# Python 3.11 slim on Debian trixie, pinned to the official multi-architecture image.
FROM python:3.11-slim-trixie@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34

# Install the signed Debian security update without expanding the runtime inventory.
RUN sed -i 's|^URIs: http://deb.debian.org/|URIs: https://deb.debian.org/|' /etc/apt/sources.list.d/debian.sources \
    && apt-get update \
    && apt-get install -y --no-install-recommends --only-upgrade libzstd1 \
    && dpkg --compare-versions "$(dpkg-query -W -f='${Version}' libzstd1)" ge '1.5.7+dfsg-1+deb13u1' \
    && apt-get dist-clean

WORKDIR /app
ENV VESTA_ARTIFACT_EDITION=community
COPY LICENSE /usr/share/licenses/vesta/LICENSE
COPY NOTICE /usr/share/licenses/vesta/NOTICE
LABEL org.opencontainers.image.licenses="LicenseRef-Vesta-MMIT-1.1"
COPY registration-trust.json /etc/vesta/license-keys.json

# Install dependencies
COPY requirements.txt .
COPY scripts/prune-reportlab-fonts.py /tmp/prune-reportlab-fonts.py
COPY scripts/retain-pip-provenance.py /tmp/retain-pip-provenance.py
COPY scripts/bind-psycopg2-native-notices.py /tmp/bind-psycopg2-native-notices.py
COPY notices/psycopg2-native/ /usr/share/licenses/vesta/psycopg2-native/
# Dependency wheels can include development guidance. Remove it before this
# layer is committed, retaining runtime code and third-party license notices.
RUN pip install --no-cache-dir --report /tmp/vesta-pip-install.json -r requirements.txt \
    && python /tmp/retain-pip-provenance.py /tmp/vesta-pip-install.json /usr/share/licenses/vesta/python-installation.json \
    && python /tmp/bind-psycopg2-native-notices.py /usr/share/licenses/vesta/python-installation.json /usr/share/licenses/vesta/psycopg2-native \
    && python /tmp/prune-reportlab-fonts.py \
    && rm /tmp/prune-reportlab-fonts.py /tmp/retain-pip-provenance.py /tmp/bind-psycopg2-native-notices.py \
    && find /usr/local/lib/python3.11/site-packages -type d -name .agents -prune -exec rm -rf -- '{}' +

# Explicit interpreted runtime inventory; never copy the development checkout.
COPY app.py api_docs.py config.py database.py deps.py exceptions.py logging_config.py \
    manage_admin.py middleware.py models.py scheduler.py server.py validators.py \
    version.py vesta_password_policy.py operator_contracts.py operator_admission_contracts.py \
    operator_protocol_contracts.py operator_surface_contracts.py \
    operator_resource_contracts.py operator_restore_contracts.py operator_error_contracts.py \
    operator_schema_inventory.py alembic.ini ./
COPY core/ core/
COPY routers/ routers/
COPY schemas/ schemas/
COPY services/ services/
COPY utils/ utils/
COPY demo/ demo/
COPY alembic/ alembic/
COPY static/api-docs/ static/api-docs/
COPY notices/api-docs/ /usr/share/licenses/vesta/api-docs/

# Expose port
EXPOSE 8000

# APM / OpenTelemetry (Stage 1 — #33): off-by-default so local dev and any run
# without the APM server is a clean no-op. The deployment sets
# OTEL_TRACES_EXPORTER=otlp, OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf and
# OTEL_EXPORTER_OTLP_ENDPOINT to enable trace export. Stage 1 does not export
# metrics or logs through OTel.
ENV OTEL_SERVICE_NAME=vesta-backend
ENV OTEL_RESOURCE_ATTRIBUTES=service.namespace=vesta
ENV OTEL_TRACES_EXPORTER=none
ENV OTEL_METRICS_EXPORTER=none
ENV OTEL_LOGS_EXPORTER=none

# Run application under the OTel auto-instrumentation wrapper (zero app-code):
# opentelemetry-instrument reads the OTEL_* env and auto-instruments FastAPI,
# SQLAlchemy and httpx. All exporters are disabled by default.
CMD ["opentelemetry-instrument", "python", "server.py"]
