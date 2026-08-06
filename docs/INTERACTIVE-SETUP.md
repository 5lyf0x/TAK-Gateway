# Interactive CLI Setup

Use this path when you are connected over SSH or terminal and do not want to edit config files manually.

```bash
sudo tak-gateway setup
```

The setup command explains each input before asking for a value.

## Main inputs

### TAK Server Host

Expected input: IP address or hostname of your TAK / OpenTAKServer instance.

Example:

```text
192.168.1.100
```

### TAK CoT Port

Expected input: the TAK server CoT input port.

Common OpenTAKServer TLS CoT port:

```text
8089
```

### TAK Protocol

Expected input: `tls` or `tcp`.

Use `tls` for certificate-based TAK connections. Use `tcp` only if your TAK server accepts plain TCP CoT.

### Direct EUD Feed

Expected input: yes/no.

This lets ATAK/EUD clients connect directly to TAK Gateway and receive CoT data such as ADS-B.

### ADS-B Source

Expected input: one of:

```text
dump1090_json
readsb_json
beast_tcp
sbs_tcp
airplanes_live
```

Use `airplanes_live` for the Airplanes.live dynamic EUD/Priority Chain source.

### Meshtastic Source

Expected input: serial, tcp, or disabled.

Serial examples:

```text
/dev/ttyUSB0
/dev/ttyACM0
```

## After setup

```bash
sudo tak-gateway validate
sudo tak-gateway test
sudo tak-gateway status
```


v32 note: Added a collapsible, expanded-by-default External Sources card to the setup web GUI. This is a config-only milestone and does not publish external-source CoT yet. Sources are USGS Earthquakes, NWS Weather Alerts, NIFC Fire Perimeters, and NASA FIRMS Active Fires, all Off by default. Each source has configurable On/Off, range, update interval days/hours/minutes/seconds, stale days/hours/minutes, and max features/events. USGS includes minimum magnitude and timeframe hours with no maximum magnitude. NWS minimum severity is a text field for threshold behavior. NIFC defaults to 200 miles and 100 max perimeters. NASA FIRMS includes MAP_KEY handling without redisplaying saved raw key.



v33 note: Added `tak-external-sources.service`, a non-publishing External Sources runtime skeleton. It reads `/etc/tak-gateway/external-sources.env`, summarizes/validates configured sources, writes `/var/lib/tak-gateway/external-sources-status.json`, and logs to `/var/log/tak-gateway/external-sources.log`. Setup web GUI status now shows service installed/running state and enabled source count. Live source fetching and CoT publishing are still intentionally deferred.

