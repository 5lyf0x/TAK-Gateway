# ADS-B Sources

TAK Gateway uses Airplanes.live for the web-configured ADS-B source. The runtime builds the point URL from the current ADS-B center and configured range.

## Center selection

The center is resolved through the single Priority Chain card. Up to five ordered Priority Callsigns are evaluated before the configured fallback center. General Direct Feed inbound CoT remains disabled, while the narrow `DIRECT_FEED_PRIORITY_PLI_ENABLE` path accepts validated PLI only for configured Priority Callsigns. Checked ADS-B source selection follows the dynamic chain; unchecked ADS-B selection uses the fixed fallback.

## Range and refresh

The Web GUI exposes the aircraft range, aircraft refresh interval, and aircraft stale time. Priority center freshness is configured in the Priority Chain card. The default range is 10 miles. Supported manual ranges remain 10, 25, 50, 100, 150, 200, and 250 miles.

## Profiles

Supported profiles are:

- `all`: publishes all matching aircraft.
- `tactical`: operationally useful aircraft filtering.
- `quiet`: lower-volume filtering.
- `mil`: military and government emphasis.
- `heli`: rotorcraft emphasis.
- `watch`: watchlist-only publication.

Select profiles in the Web GUI or edit `/etc/tak-gateway/adsb.env`.

## Watchlist

The watchlist is stored one aircraft identifier per line in `/var/lib/tak-gateway/adsb-watchlist.txt`. The Web GUI normalizes entries to uppercase and removes duplicates.

## Classification and symbols

Classification is automatic. TAK Gateway applies the configured MIL-STD-2525C/ATAK symbol mapping and preserves aircraft metadata such as callsign, registration, type, altitude, speed, heading, and source details.

## Control policy in i192

TAK Gateway no longer accepts administrative or status commands through ATAK GeoChat or Meshtastic text channels. Runtime changes are made through the authenticated Web GUI, Linux CLI/configuration, Controller API where applicable, or a future authenticated control plugin.
