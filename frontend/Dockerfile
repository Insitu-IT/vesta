ARG VESTA_ARTIFACT_EDITION=community
# Build stage
FROM node:24.22.3-alpine AS builder
ARG VESTA_ARTIFACT_EDITION
ENV VESTA_ARTIFACT_EDITION=$VESTA_ARTIFACT_EDITION

WORKDIR /app

# Copy package files
COPY package*.json ./

# Install dependencies
RUN node --version && npm --version && npm ci

# Copy source
COPY . .

# Build application
RUN npm run build

# Production stage
FROM nginx:alpine@sha256:7fc0fb4af7bf006aeb31aea88069976060f8f0a0a86b667126742cc17f4e31ae
# Pull the Alpine 3.24 fixes from the base image's signed vendor repositories.
RUN apk --no-logfile add --no-cache \
    'busybox>=1.37.0-r32' \
    'busybox-binsh>=1.37.0-r32' \
    'ssl_client>=1.37.0-r32' \
    'libcrypto3>=3.5.10-r0' \
    'libssl3>=3.5.10-r0' \
    'libxml2>=2.13.9-r5'
ARG VESTA_ARTIFACT_EDITION
COPY LICENSE /usr/share/licenses/vesta/LICENSE
COPY NOTICE /usr/share/licenses/vesta/NOTICE
LABEL org.opencontainers.image.licenses="LicenseRef-Vesta-MMIT-1.1"

# Copy built dist
COPY --from=builder /app/dist /usr/share/nginx/html

# Validate the shipped filesystem, not only the Vite setting. Public assets can
# otherwise reintroduce maps even when compilation disables their generation.
RUN customer_maps="$(find /usr/share/nginx/html -type f -iname '*.map' -print -quit)" && test -z "$customer_maps"
RUN if [ "$VESTA_ARTIFACT_EDITION" = community ]; then \
      customer_chunks="$(find /usr/share/nginx/html -type f \( -name 'organizations-*.js' \
        -o -name 'billing-*.js' -o -name 'branding-*.js' -o -name 'org-selector-*.js' \) -print -quit)" && \
        test -z "$customer_chunks" || exit 1; \
      grep -R -l -E '/api/v1/(organizations|billing/usage|branding)' /usr/share/nginx/html; \
      customer_scan_status=$?; test "$customer_scan_status" -eq 1; \
    fi

# Copy nginx configuration (full config, not just server block)
COPY nginx.conf /etc/nginx/nginx.conf

# OpenShift root-group access. nginx.conf places the PID in /tmp.
RUN chown -R nginx:0 /usr/share/nginx/html /var/cache/nginx /var/log/nginx /etc/nginx/conf.d && \
    chmod -R g+rwX /usr/share/nginx/html /var/cache/nginx /var/log/nginx /etc/nginx/conf.d

EXPOSE 8080

USER nginx

CMD ["nginx", "-g", "daemon off;"]
