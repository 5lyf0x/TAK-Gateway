# TAK Rig certificate enrollment and revocation — i209

In **Configure Security**, use **TAK Rig Certificate Enrollment (Android)** to generate a separate client identity for each device.

1. Enter a unique device name, a strong PKCS#12 password (at least 12 characters), and the Gateway HTTPS URL (`https://host:9443`).
2. Download and securely retain the one-time ZIP bundle. It contains `tak-rig-<device>.p12`, `tak-gateway-ca.crt`, and `connection.json`.
3. In TAK Rig, import the `.p12` as the client certificate and import the CA certificate/trust store using the application's supported manual certificate import workflow. Configure the API endpoints independently. TAK Rig does **not** yet support the ZIP/JSON as a one-step import format; verify `.crt` import support on the target build.
4. Provide the PKCS#12 password separately. Do not send an unprotected private key, save passwords in `connection.json`, or expose bundles publicly.

## Authorization

- TAK Rig certificates authenticate to **Gateway Data** and read-only **Replay API** requests only. They do not grant Controller API or Web Portal administrator access.
- A revoked certificate is denied for subsequent certificate-authenticated requests. Revoking a certificate **does not** restrict intentionally certificate-free trusted-network endpoints, and it does not invalidate existing sessions with independent authentication outside the Gateway.
- The Gateway's HTTPS server certificate remains in use even when optional client certificates are disabled. Importing the Gateway CA only establishes trust for server certificates signed by that CA; validate the hostname/IP SAN on the HTTPS endpoint.
- Individual revocation is available in the **Issued Certificates & Individual Revocation** table. Revoked records are retained; create a new device name when replacing a revoked identity.
- Issued client private keys and PKCS#12 exports are stored with restricted server filesystem permissions; protect system backups accordingly.

## Compatibility and persistence

All existing i208 security switches, TAK Map SSH enrollment, Web Portal Linux/PAM login, client identity material and persistent Replay data remain unchanged by the upgrade. The installer performs an in-place update; the i208 source ZIP can serve as the rollback baseline.

## i210 certificate-management security

Issuance and revocation forms now require an authenticated Web Portal administrator's per-session CSRF token. The setup bootstrap PIN is not reused for credential-management operations. If login expires, return to `/setup/` and authenticate again before submitting a new form.
