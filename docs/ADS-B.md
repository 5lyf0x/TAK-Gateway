# ADS-B Sources

TAK Gateway i203 uses **Airplanes.live as the primary public ADS-B provider** and **ADSB.lol as an automatic fallback** for the WebGUI-configured ADS-B source.

## Provider failover

The runtime builds the point URL from the current ADS-B center and configured range. Airplanes.live is attempted first. Transport/TLS/timeout failures, non-2xx HTTP responses, invalid JSON, or an unrecognized response activate ADSB.lol. A recognized response with an empty `ac`/`aircraft` array is a valid success and does not trigger fallback.

After primary failure, Gateway keeps using ADSB.lol and waits 10 minutes before probing Airplanes.live again. A successful recovery probe automatically restores Airplanes.live. Runtime status identifies the active provider, whether fallback is active, and the latest primary failure.

## Center selection

The center is resolved through the single Priority Chain card. Up to five ordered Priority Callsigns are evaluated before the configured fallback center. General Direct Feed inbound CoT remains disabled, while the narrow `DIRECT_FEED_PRIORITY_PLI_ENABLE` path accepts validated PLI only for configured Priority Callsigns. Checked ADS-B source selection follows the dynamic chain; unchecked ADS-B selection uses the fixed fallback.

## Range and refresh

The Web GUI exposes an editable aircraft range in miles, aircraft refresh interval, and aircraft stale time. Priority center freshness is configured in the Priority Chain card. The default range is 10 miles. i206 accepts any numeric manual range from 1 through 288 miles; Auto mode uses the selected ADS-B Profile default. The resulting point radius is used consistently for both Airplanes.live and ADSB.lol.

## Profiles and publishing filters

Profiles remain available and are evaluated first:

- `all`: publishes all matching aircraft before the explicit publishing filters.
- `tactical`: government/public-safety and military emphasis.
- `quiet`: lower-altitude/volume profile behavior.
- `mil`: military profile.
- `heli`: rotorcraft profile.
- `watch`: watchlist-only publication.

The ADS-B card then provides explicit TAK Map-style **Altitude** and **Aircraft Type** publishing filters. Altitude supports All / Above / Below with ft/m entry. Aircraft classes are independently selectable as **CIV**, **GOV**, **MIL**, and **UNK**. All explicit filters default to enabled/All so an upgrade does not hide aircraft unexpectedly.

These explicit filters affect live TAK publication. Aircraft excluded only by these controls remain eligible for Replay recording when ADS-B Replay recording is enabled.

## Watchlist

The watchlist is stored one aircraft identifier per line in `/var/lib/tak-gateway/adsb-watchlist.txt`. The Web GUI normalizes entries to uppercase and removes duplicates.

## Classification and symbols

Classification is automatic. TAK Gateway applies the configured MIL-STD-2525C/ATAK symbol mapping and preserves aircraft metadata such as callsign, registration, type, altitude, speed, heading, emergency state, and ADS-B provider provenance. The new `UNK` publishing class is separate from the existing CoT affiliation/icon classifier, so filtering does not change established aircraft symbols.

## Control policy

TAK Gateway does not accept administrative or status commands through ATAK GeoChat or Meshtastic text channels. Runtime changes are made through the authenticated Web GUI, Linux CLI/configuration, Controller API where applicable, or an authenticated control integration.
