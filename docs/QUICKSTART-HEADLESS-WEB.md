# Headless Web GUI Quickstart

TAK Gateway does not require a desktop GUI or monitor on the Linux server.
The setup web UI runs on the Gateway and is opened from another computer or phone.

## Install

```bash
cd ~/Downloads
unzip -o tak-gateway-public-setup-v99.zip
cd tak-gateway-public-setup-v99
sudo bash install.sh
cd ~/Downloads
```

## Start the setup web UI

```bash
sudo tak-gateway setup-web start
```

The command prints a URL and temporary setup token.

Example:

```text
Open from another computer: http://192.168.1.50:8090/setup?token=1234
```

Open that URL from another device on the same network.

## Complete Web GUI secure authentication setup

TAK Gateway Web GUI authentication is standardized on:

```text
Client Certificate + Linux User
```

Access requires:

- a trusted TAK Gateway browser/client certificate
- a valid Linux username/password on the TAK Gateway server
- Linux user membership in `tak-gateway-admins`

The installer creates the `tak-gateway-admins` group if it is missing. It does not silently add users.

Add your Linux account manually:

```bash
sudo usermod -aG tak-gateway-admins <linux-user>
```

The user may need to log out and back in, or reboot, before group membership applies.

Create a browser/client certificate:

```bash
sudo tak-gateway-auth create-client-cert admin-laptop
```

Import the generated `.p12` file into the browser/device that will access the Web GUI.

The Web GUI displays a secure-auth setup dialog on first visit after install and on every visit until setup is complete. After setup is complete, restart setup-web so it switches to HTTPS client-certificate mode: `sudo tak-gateway setup-web restart`.

## Complete TAK Gateway setup in the browser

The setup web UI configures:

- TAK Server / OTS connection
- Direct EUD Feed
- Replay Mode
- TAK Basemaps
- ADS-B source
- External Sources
- Meshtastic

## Validate and test

After saving in the web UI, run:

```bash
sudo tak-gateway validate
sudo tak-gateway test
sudo tak-gateway status
```

## Emergency auth recovery

If you lose Web GUI auth access or need to restart the secure-auth setup flow:

```bash
sudo tak-gateway-auth reset-webgui-auth
```

## Stop setup mode

```bash
sudo tak-gateway setup-web stop
```

Do not leave setup mode running longer than needed.

## v102 secure Web GUI certificate note

After secure auth is complete, use:

```text
https://<server-ip>:9443/setup
```

If the browser reports `ERR_CERT_COMMON_NAME_INVALID`, regenerate only the Web GUI server HTTPS certificate with the IP address you use in the URL:

```bash
sudo tak-gateway-auth regenerate-server-cert --ip <server-ip>
sudo systemctl reload nginx
```

This does not regenerate or invalidate existing browser/client `.p12` certificates.
