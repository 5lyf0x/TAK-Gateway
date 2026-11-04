# Configure Security — client certificate requirements

Open `https://<gateway-ip>:9443/setup`, log in as an authorized non-root Linux user, and expand **Configure Security**.

| Connection | Certificate required by default | If disabled |
|---|---|---|
| Web Portal | No | Linux/PAM login and session still required on HTTPS port 9443. |
| Gateway Data API | No | Read-only API accessible to trusted LAN/VPN clients without client certificates. |
| Replay API | Yes | Read-only Replay API accessible to trusted LAN/VPN clients without client certificates. |
| Controller API | Yes | Controller endpoints require a valid authenticated Web Portal admin session or an authorized controller client certificate. |

Certificate requirements are saved atomically with existing auth state in `/var/lib/tak-gateway/webgui-auth-state.json`. The original certificate enrollments remain valid. Other services, including TAK Server/OTS certificate connections, are not altered. Direct EUD Feed TCP 4242 remains unchanged.

**Trusted networks:** 127/8 and ::1; RFC1918 IPv4, IPv4 link local, RFC4193 IPv6, IPv6 link local, and 100.64/10 VPN/CGNAT ranges. This is a coarse private-network boundary, not device identity; do not expose cert-free Replay/Data endpoints to untrusted clients on the same network.

**Server HTTPS certificate:** The browser and REST consumers must still negotiate HTTPS using the Gateway's server certificate (and trust its CA or explicitly provision trust). Disabling a *client* certificate does not disable HTTPS or server certificates. Read-only Gateway Data can also use 8090 HTTP from trusted LAN/VPN clients when enabled.

**Controls:** Switching controller certificate enforcement off does **not** provide anonymous recording/replay controls; it permits a valid Linux-admin web session instead. Protect HTTPS connections and the portal password.

**Portal recoverability:** Enabling portal certificate enforcement requires that the setting be saved from a browser already supplying an authorized certificate. Do not revoke the last working browser certificate before disabling enforcement via an authenticated session.
