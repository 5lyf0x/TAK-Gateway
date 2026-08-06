# TAK Gateway Controller API v1

Authenticated HTTPS API for ATAK controller plugins. It is available only through nginx on port 9443 and requires a dedicated client certificate with `replay-control` scope.

Create a certificate:

```bash
sudo tak-gateway-auth create-controller-client-cert atak-controller --gateway-url https://<server-ip>:9443
```

Base URL: `https://<server-ip>:9443/api/controller/v1`

GET endpoints: `/health`, `/status`, `/recordings`.

POST JSON endpoints: `/recording/start` (`{"name":"..."}`), `/recording/stop`, `/replay/start` (`{"period_id":"...","speed":"2x"}` or UTC `start`/`end`), `/replay/pause`, `/replay/resume`, `/replay/back` (`{"seconds":30}`), `/replay/stop`.

Controller certificates may also read `/api/replay/v1/*` so one ATAK enrollment can obtain replay events and issue controls. Read-only Replay certificates cannot call Controller API endpoints. The certificate does not grant Web GUI administration.
