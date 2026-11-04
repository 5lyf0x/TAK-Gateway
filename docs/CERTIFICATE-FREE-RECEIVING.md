# Certificate-free data reception (TAK Gateway v1.1.0-i208)

TAK Gateway's direct CoT feed has always been available at `tcp://<gateway-ip>:4242`
when `DIRECT_FEED_TLS=off`, with no client certificate. For applications that consume
Gateway Data snapshots, **GET-only** endpoints are now available without a client
certificate from trusted LAN/VPN addresses:

- `http://<gateway-ip>:8090/api/external-sources/v1/health`
- `http://<gateway-ip>:8090/api/external-sources/v1/capabilities`
- `http://<gateway-ip>:8090/api/external-sources/v1/snapshot?since_revision=0`
- The same paths on `https://<gateway-ip>:9443/` do not require a **client**
  certificate for LAN/VPN readers, but the client must still validate/trust the
  HTTPS **server** certificate. For zero certificate provisioning on a trusted
  isolated LAN, use the HTTP read-only URL above.

Trusted address ranges: RFC1918 LAN (10/8, 172.16/12, 192.168/16), link-local
IPv4/IPv6, IPv6 ULA (`fc00::/7`), Tailscale/CGNAT overlay (`100.64.0.0/10`),
and local loopback. These addresses are checked at the Gateway, not via a
client-supplied header. Internet/public addresses remain certificate-protected.
Applications on a public network can use an authenticated VPN to reach the
Gateway over a trusted private address.

No administrative write or Source Extension management is anonymous. Replay
read access is certificate-protected by default but can be enabled for trusted
LAN/VPN sources in Configure Security. Controller operations require an
authorized client certificate or, when enabled, a Linux-authenticated Web Portal
session. The Web Portal always requires Linux username/password login.
Authenticated Gateway Data mTLS clients retain their existing behavior. **This opens live source data to any
client on those trusted networks**: use only on networks you control. Plain
HTTP/CoT TCP are unencrypted; prefer private VPN or HTTPS when possible.

To disable cert-free Gateway Data reads without changing mTLS behavior, create
`/etc/tak-gateway/gateway-data-access.env` with:

```bash
TAKGW_GATEWAY_DATA_LAN_READ_ENABLE="false"
```

Read access configuration is evaluated on every request and needs no new
Gateway Data protocol or credentials. The data JSON includes `access_mode` of
`lan-http`, `lan-https`, or `client-certificate` for diagnostics. Data snapshots,
source revisions, and tombstones retain their existing format.
