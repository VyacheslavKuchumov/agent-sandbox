#!/bin/sh
set -eu

RUN_DIR=/run/sing-box
APP_USER="${AGENTBOX_UID}:${AGENTBOX_GID}"
PROXY_IP=${AGENTBOX_PROXY_IP:-10.89.253.2}
PROXY_PORT=7890

# Bootstrap resolves only the configured VLESS endpoint, before opening a listener.
su-exec "$APP_USER" python3 /opt/vpn/gen-config.py
# Root deliberately has no DAC override; read the private mount as its owner.
SERVER_SETTINGS=$(su-exec "$APP_USER" cat "$RUN_DIR/server.env")
SERVER_IP=$(printf '%s\n' "$SERVER_SETTINGS" | sed -n 's/^SERVER_IP=//p')
SERVER_PORT=$(printf '%s\n' "$SERVER_SETTINGS" | sed -n 's/^SERVER_PORT=//p')
[ -n "$SERVER_IP" ] && [ -n "$SERVER_PORT" ]
EGRESS_IF=$(ip -4 route show default | awk '{print $5; exit}')
AGENT_IF=$(ip -o -4 addr show | awk -v ip="$PROXY_IP" '$4 ~ ("^" ip "/") {print $2; exit}')
[ -n "$EGRESS_IF" ] && [ -n "$AGENT_IF" ] && [ "$EGRESS_IF" != "$AGENT_IF" ] || {
    echo 'agentbox-vpn: separate agent and egress interfaces are required' >&2
    exit 1
}

# One atomic ruleset. No established connections are grandfathered on egress.
# Sing-box is not launched if nftables is unavailable.
nft -f - <<RULES
table inet agentbox_killswitch
delete table inet agentbox_killswitch
table inet agentbox_killswitch {
  chain input {
    type filter hook input priority filter; policy drop;
    iifname "lo" accept
    ct state invalid drop
    iifname "$AGENT_IF" ip daddr $PROXY_IP tcp dport $PROXY_PORT accept
    iifname "$EGRESS_IF" ip saddr $SERVER_IP tcp sport $SERVER_PORT ct state established accept
  }
  chain output {
    type filter hook output priority filter; policy drop;
    oifname "lo" accept
    ct state invalid drop
    oifname "$AGENT_IF" ip saddr $PROXY_IP tcp sport $PROXY_PORT ct state established accept
    oifname "$EGRESS_IF" ip daddr $SERVER_IP tcp dport $SERVER_PORT accept
  }
  chain forward {
    type filter hook forward priority filter; policy drop;
  }
}
RULES

su-exec "$APP_USER" sing-box check -c "$RUN_DIR/config.json"
exec su-exec "$APP_USER" sing-box run -c "$RUN_DIR/config.json" -D "$RUN_DIR"
