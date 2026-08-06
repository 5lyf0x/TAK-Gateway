# Certificate Assistant

The web setup UI includes an OpenTAKServer-specific **Configure for OTS** workflow inside **TAK Server / OTS Connection**.

It can:

- SSH from the Gateway to the OTS server.
- Use the standard OTS CA paths under `/home/<ots-user>/ots/ca`.
- Generate a new matching TAK Gateway client private key, CSR, and client certificate.
- Copy only the client certificate, client private key, and `ca.pem` to the Gateway.
- Update `/etc/tak-gateway/tak-gateway.env` with the copied certificate paths.

It never copies the OTS CA private key to the Gateway.

## Password fields

- **OTS SSH Password**: password for SSH login to the OTS host. Leave blank for SSH keys.
- **OTS sudo password**: password for sudo on the OTS host. Leave blank to reuse the SSH password.
- **OTS CA Key Passphrase**: passphrase for encrypted `ca-do-not-share.key`. This is separate from SSH and sudo.

These values are used only for the current setup run and are not saved to disk.

## If automation fails

The page returns manual fallback commands. Review them before running. The fallback commands do not include password/passphrase values.
