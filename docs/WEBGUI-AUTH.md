# Web GUI Secure Authentication

TAK Gateway Web GUI requires an authorized Linux/PAM login. By default, no browser/client certificate is required. **Configure Security** lets administrators make client certificates mandatory for each supported downstream connection. HTTPS still requires a server certificate.

Access requires:

1. A valid Linux username/password on the TAK Gateway server.
2. Membership in the `tak-gateway-admins` Linux group.
3. A trusted TAK Gateway Web GUI browser/client certificate, only if enabled in **Configure Security**.

## Secure Web GUI URL

The secure Web GUI uses nginx as the HTTPS frontend:

```text
https://<server-ip>:9443/setup
```

TAK Gateway intentionally uses port `9443` instead of `443` so it does not conflict with systems that already use port `443` for SSH or another service. nginx accepts HTTPS connections with or without a browser/client certificate, and the backend enforces the configured certificate requirement for each endpoint. Portal administration always requires an authorized Linux/PAM session.

## Add authorized Linux users

The installer creates the `tak-gateway-admins` group if it is missing, but it does not silently add users. Add authorized users manually:

```bash
sudo usermod -aG tak-gateway-admins <linux-user>
```

The user may need to log out and back in, or reboot, before group membership applies.

## Create a browser/client certificate

Run this from SSH or the server console using an account allowed to administer TAK Gateway:

```bash
sudo tak-gateway-auth create-client-cert admin-laptop
```

The command creates a `.p12` bundle under:

```text
/etc/tak-gateway/webgui-auth/exports/
```

Import the `.p12` into the browser/device that will access the Web GUI. Do not make this file available from the normal login screen.

## Configure the secure HTTPS frontend

TAK Gateway normally configures nginx automatically when auth prerequisites are complete. You can also run it manually:

```bash
sudo tak-gateway-auth configure-nginx
sudo tak-gateway setup-web restart
```

Then open:

```text
https://<server-ip>:9443/setup
```

## Server HTTPS certificate and SANs

The browser/client `.p12` certificate is different from the nginx/Web GUI server HTTPS certificate.

- The browser/client certificate proves the device is allowed to reach the Web GUI.
- The server HTTPS certificate proves the Web GUI server identity to the browser.

If Chrome shows this warning:

```text
net::ERR_CERT_COMMON_NAME_INVALID
```

then the server HTTPS certificate is missing the IP or DNS name you used in the URL. You do not need to regenerate the browser/client `.p12` certificate. Regenerate only the Web GUI server HTTPS certificate:

```bash
sudo tak-gateway-auth regenerate-server-cert --ip <server-ip>
sudo systemctl reload nginx
```

Example:

```bash
sudo tak-gateway-auth regenerate-server-cert --ip 192.0.2.101
sudo systemctl reload nginx
```

v102 automatically checks the current LAN IPs during `configure-nginx` and regenerates the server HTTPS certificate when the SAN list is incomplete.

## Check status

```bash
sudo tak-gateway-auth status
```

Important fields:

```text
Auth prerequisites complete: yes/no
nginx installed: yes/no
Secure frontend ready: yes/no
Server cert IP SANs: ...
Server cert DNS SANs: ...
Server cert covers current IPs: yes/no
Setup complete: yes/no
```

Setup requires a Linux administrator group/user, client CA (for optional client enrollment), acknowledged recovery process, and a working HTTPS frontend. A browser/client certificate is required for setup completion only when that requirement is enabled in Configure Security.

## List certificates

```bash
sudo tak-gateway-auth list-client-certs
```

## Revoke a browser/client certificate

```bash
sudo tak-gateway-auth revoke-client-cert admin-laptop
sudo tak-gateway-auth configure-nginx
sudo systemctl restart nginx
```

## Reset Web GUI auth setup state

If you lose access or need to restart the setup assistant:

```bash
sudo tak-gateway-auth reset-webgui-auth
sudo tak-gateway setup-web restart
```

This causes the Web GUI auth setup dialog to reappear until setup is completed again.

## Version notes

### v102 server certificate SAN fix

v102 fixes the browser warning where the Web GUI server certificate did not match the IP address used in the browser URL. It preserves existing browser/client `.p12` certificates and regenerates only the nginx/Web GUI server HTTPS certificate.

### v101 secure frontend fix

v101 added the missing nginx HTTPS client-certificate frontend on port `9443`. If port `443` is already used by SSH, this is expected and safe; use port `9443` for the Web GUI.

### v100 secure Web GUI POST hotfix

v100 fixed the v99 setup-web handler bug that could crash POST actions such as Save after secure client-certificate + Linux-user authentication was completed.

## v103 secure session hotfix

v103 fixes a secure Web GUI backend crash that could appear as `502 Bad Gateway` from nginx after client-certificate validation succeeded. The cause was a missing setup-web session helper used after Linux/PAM login. Existing browser/client `.p12` certificates and the Web GUI client CA remain valid.

If the browser shows `502 Bad Gateway` after v102, install v103 and restart setup-web/nginx:

```bash
sudo systemctl restart tak-gateway-setup-web nginx
```



## v104 secure redirect hotfix

If v103 is installed and nginx is reachable on `https://<server-ip>:9443/setup` but the browser still shows `502 Bad Gateway`, check setup-web logs for:

```text
AttributeError: 'Handler' object has no attribute 'send_redirect'
```

v104 fixes that secure Web GUI redirect crash. It does not require regenerating or reinstalling browser/client `.p12` certificates. Install v104 and restart services:

```bash
sudo systemctl restart tak-gateway-setup-web nginx
```

Then access:

```text
https://<server-ip>:9443/setup
```
