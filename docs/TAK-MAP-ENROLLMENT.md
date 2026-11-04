# Advanced: TAK Map Service Enrollment (SSH)

TAK Gateway i158 and later replace the Replay-only enrollment workflow with one durable TAK Map service enrollment.

## i159 no-interruption activation

Enrollment writes and validates the nginx and certificate state without restarting nginx inside the browser request. The setup response is returned first. When activation is required, TAK Gateway performs a delayed graceful reload and then validates the public catalog/XML path; when no relevant file changed, no reload occurs and public validation happens during enrollment. This prevents `ERR_EMPTY_RESPONSE` while preserving the existing enrollment identity and direct-basemap paths, including first-time activation from a pre-i158 nginx configuration.

## What the workflow configures

The advanced TAK Map Service Enrollment section within **Configure Security** connects to the TAK Map server over SSH and performs all of the following in one operation:

- creates or reuses a unique `tak-map-service` client certificate;
- migrates a valid same-label Replay enrollment in place when available;
- installs the client certificate, private key, Gateway CA, and enrollment manifest on TAK Map;
- configures Replay and Gateway Data protected API endpoints;
- records public basemap catalog, XML, and tile endpoints for browser-direct delivery;
- validates protected API access with mTLS;
- validates the basemap catalog and XML using server-authenticated HTTPS without a client certificate, immediately when already active or after the delayed nginx reload when activation is pending;
- restarts TAK Map after protected API validation succeeds and preserves a clear post-reload basemap validation notice in the Gateway Web GUI.

SSH and sudo passwords are process-only and are not written to disk.

## Existing TAK Map servers

After upgrading TAK Gateway and TAK Map, run Advanced TAK Map Service Enrollment (SSH) once for each existing TAK Map instance. Enter the same server label used by the old Replay enrollment. If its certificate and key are present, valid, enabled, and not revoked, i158 preserves them and promotes that identity to `tak-map-service`.

A new certificate is created only when no reusable enrollment exists or the old credential is missing, expired, revoked, disabled, or otherwise unusable.

## Direct browser basemaps

The enrollment manifest points TAK Map to these restricted Gateway HTTPS resources:

- `/basemaps/catalog`
- `/basemaps/catalog.json`
- `/basemaps/xml/`
- `/tiles/`

The end-user browser requests transparent dynamic overlay tiles directly from TAK Gateway while TAK Map requests the base layer directly from its original provider. ATAK may continue using the server-composited Gateway tile URLs. These paths require the Gateway HTTPS server certificate but do not request a browser client certificate. Certificate requirements for other APIs are configured independently in **Configure Security**.

Every browser must trust the CA that issued the Gateway HTTPS server certificate and must use a hostname or IP address included in that certificate's Subject Alternative Name. TAK Map Service Enrollment adds the entered public Gateway hostname/IP to the managed server certificate when required.

## Future services and renewal

The certificate represents the TAK Map service instance rather than a single API. Future protected TAK Map capabilities can be added to the existing identity and capability manifest without repeating enrollment. Re-enrollment is needed only for replacement, lost or compromised keys, CA replacement, revocation, or an otherwise incompatible identity. Routine renewal should retain the same TAK Map instance identity.

## Android Controller compatibility

TAK Map Service Enrollment does not modify Controller certificates or authorization. `/api/controller/v1` requires a controller certificate by default; administrators can optionally permit authenticated Web Portal administrator sessions through **Configure Security**. Anonymous Controller API access remains prohibited.
