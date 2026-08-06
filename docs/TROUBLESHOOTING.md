# Troubleshooting

## Validate config

```bash
sudo tak-gateway validate
```

## Test connections

```bash
sudo tak-gateway test
sudo tak-gateway test tak-server
sudo tak-gateway test direct-feed
sudo tak-gateway test adsb
sudo tak-gateway test meshtastic
```

## Show status

```bash
sudo tak-gateway status
```

## Logs

```bash
sudo tak-gateway logs tak-direct-feed.service
sudo tak-gateway logs tak-gateway-setup-web.service
```

## Create sanitized support bundle

```bash
sudo tak-gateway support-bundle
```

The support bundle redacts obvious key/token/cert values but should still be reviewed before sharing.





v32 note: Added a collapsible, expanded-by-default External Sources card to the setup web GUI. This is a config-only milestone and does not publish external-source CoT yet. Sources are USGS Earthquakes, NWS Weather Alerts, NIFC Fire Perimeters, and NASA FIRMS Active Fires, all Off by default. Each source has configurable On/Off, range, update interval days/hours/minutes/seconds, stale days/hours/minutes, and max features/events. USGS includes minimum magnitude and timeframe hours with no maximum magnitude. NWS minimum severity is a text field for threshold behavior. NIFC defaults to 200 miles and 100 max perimeters. NASA FIRMS includes MAP_KEY handling without redisplaying saved raw key.



v33 note: Added `tak-external-sources.service`, a non-publishing External Sources runtime skeleton. It reads `/etc/tak-gateway/external-sources.env`, summarizes/validates configured sources, writes `/var/lib/tak-gateway/external-sources-status.json`, and logs to `/var/log/tak-gateway/external-sources.log`. Setup web GUI status now shows service installed/running state and enabled source count. Live source fetching and CoT publishing are still intentionally deferred.

