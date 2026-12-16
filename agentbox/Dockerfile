FROM node:24.21.0-trixie-slim

ARG CODEX_VERSION=0.173.0
ARG OMP_REF=

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates curl dbus git gnome-keyring jq libatomic1 python3 ripgrep unzip \
 && rm -rf /var/lib/apt/lists/* \
 && npm install --global "@openai/codex@${CODEX_VERSION}" \
 && npm cache clean --force \
 && install -d -m 0755 /workspace /opt/agent-tools \
 && chown node:node /opt/agent-tools

# Run upstream bootstrap scripts without root privileges. Both installers
# verify the downloaded binary against a checksum from the publisher.
USER node
ENV HOME=/home/node
RUN set -eu; \
    curl -fsSL https://omp.sh/install -o /tmp/install-omp; \
    set -- --binary; \
    if [ -n "$OMP_REF" ]; then set -- "$@" --ref "$OMP_REF"; fi; \
    PI_INSTALL_DIR=/opt/agent-tools sh /tmp/install-omp "$@"; \
    curl -fsSL https://antigravity.google/cli/install.sh -o /tmp/install-agy; \
    bash /tmp/install-agy --dir /opt/agent-tools; \
    rm /tmp/install-omp /tmp/install-agy

USER root
RUN install -o root -g root -m 0755 /opt/agent-tools/omp /opt/agent-tools/agy /usr/local/bin/ \
 && rm -rf /opt/agent-tools \
 && install -d -m 0755 /home/agent
ARG AGENT_UID=1000
ARG AGENT_GID=1000
RUN set -eu; \
    if ! getent group "$AGENT_GID" >/dev/null; then groupadd -g "$AGENT_GID" agent; fi; \
    usermod -l agent -d /home/agent -u "$AGENT_UID" -g "$AGENT_GID" node; \
    chown "$AGENT_UID:$AGENT_GID" /home/agent
COPY --chmod=755 agy-session /usr/local/bin/agy-session

ENV HOME=/home/agent LANG=C.UTF-8
USER agent
WORKDIR /workspace
RUN set -eu; \
    export HOME=/tmp; \
    codex_version="$(codex --version 2>&1)"; \
    omp_version="$(omp --version 2>&1)"; \
    agy_version="$(agy --version 2>&1)"; \
    test -n "$codex_version"; test -n "$omp_version"; test -n "$agy_version"; \
    printf 'Codex: %s\nOMP: %s\nAntigravity CLI: %s\n' \
        "$codex_version" "$omp_version" "$agy_version" > /tmp/agentbox-versions.txt
USER root
RUN install -o root -g root -m 0444 /tmp/agentbox-versions.txt \
        /usr/local/share/agentbox-versions.txt \
    && rm /tmp/agentbox-versions.txt
USER agent
