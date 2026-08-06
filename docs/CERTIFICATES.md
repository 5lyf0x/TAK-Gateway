# Certificates

TAK servers using TLS usually require a client certificate.

## Import PEM files

```bash
sudo tak-gateway cert import-pem \
  --ca /path/to/ca.pem \
  --cert /path/to/client.pem \
  --key /path/to/client.key
```

Files are copied to:

```text
/etc/tak-gateway/certs/
```

## Import P12/PFX bundle

```bash
sudo tak-gateway cert import-p12 --file /path/to/client.p12
```

This copies the bundle to `/etc/tak-gateway/certs/client.p12`.

If your service requires PEM files, extract the P12/PFX bundle with OpenSSL or import PEM files directly.

## Security

Do not commit certificates, private keys, passwords, tokens, or generated config files to a public repository.
