# Build only via the reviewed project-image provisioning tool.
ARG VERIFY_BASE_IMAGE
FROM ${VERIFY_BASE_IMAGE}

USER root
WORKDIR /opt/comelit-browser-tests
COPY package.json package-lock.json ./
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/comelit-playwright
# Network and package installation are allowed ONLY at image build time.
# npm ci uses the committed integrity hashes; package lifecycle scripts are not run.
RUN npm ci --include=dev --ignore-scripts --no-audit --no-fund \
    && node node_modules/playwright/cli.js install --with-deps chromium \
    && chmod -R a+rX /opt/comelit-browser-tests /opt/comelit-playwright \
    && rm -rf /var/lib/apt/lists/* /root/.npm/_cacache

ENV PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 \
    NODE_PATH=/opt/comelit-browser-tests/node_modules \
    COMELIT_VERIFY_BROWSER_LOCK=/opt/comelit-browser-tests/package-lock.json

# Native VERIFY mounts a disposable candidate at /workspace and overrides UID/GID.
WORKDIR /workspace
USER 65534:65534
