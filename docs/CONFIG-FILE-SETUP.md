# Config-File Setup

Use this path when you prefer editing files directly.

## Copy example files

```bash
sudo cp /etc/tak-gateway/examples/tak-gateway.env.example /etc/tak-gateway/tak-gateway.env
sudo cp /etc/tak-gateway/examples/direct-feed.env.example /etc/tak-gateway/direct-feed.env
sudo cp /etc/tak-gateway/examples/adsb.env.example /etc/tak-gateway/adsb.env
sudo cp /etc/tak-gateway/examples/meshtastic.env.example /etc/tak-gateway/meshtastic.env
```

## Edit files

```bash
sudo nano /etc/tak-gateway/tak-gateway.env
sudo nano /etc/tak-gateway/direct-feed.env
sudo nano /etc/tak-gateway/adsb.env
sudo nano /etc/tak-gateway/meshtastic.env
```

Each file includes comments explaining what input is expected.

## Validate

```bash
sudo tak-gateway validate
```

## Test

```bash
sudo tak-gateway test
```

## Restart services

```bash
sudo tak-gateway restart all
```


v32 note: Added a collapsible, expanded-by-default External Sources card to the setup web GUI. This is a config-only milestone and does not publish external-source CoT yet. Sources are USGS Earthquakes, NWS Weather Alerts, NIFC Fire Perimeters, and NASA FIRMS Active Fires, all Off by default. Each source has configurable On/Off, range, update interval days/hours/minutes/seconds, stale days/hours/minutes, and max features/events. USGS includes minimum magnitude and timeframe hours with no maximum magnitude. NWS minimum severity is a text field for threshold behavior. NIFC defaults to 200 miles and 100 max perimeters. NASA FIRMS includes MAP_KEY handling without redisplaying saved raw key.



v33 note: Added `tak-external-sources.service`, a non-publishing External Sources runtime skeleton. It reads `/etc/tak-gateway/external-sources.env`, summarizes/validates configured sources, writes `/var/lib/tak-gateway/external-sources-status.json`, and logs to `/var/log/tak-gateway/external-sources.log`. Setup web GUI status now shows service installed/running state and enabled source count. Live source fetching and CoT publishing are still intentionally deferred.

