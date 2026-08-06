# TAK Gateway ADS-B MIL-STD-2525C Icons v2

TAK Gateway v23 uses custom ATAK icons drawn as MIL-STD-2525C-style affiliation-frame aircraft symbols.

## Import this file into ATAK

Import:

```text
TAKGATE-ADSB-MILSTD2525C-ICONS-v2.zip
```

Iconset UID:

```text
0b44d313-fc48-4d14-91fc-7f6c03f9e48d
```

## Visual scheme

- Civilian: neutral green frame aircraft icon
- Military: friendly blue frame aircraft icon
- Government / public safety: hostile red frame aircraft icon for visual separation only

Government/public-safety red does not mean hostile intent. It is a requested visual category.

## No color overlay tags

v23 removes these CoT color overlay elements from ADS-B events:

```xml
<color .../>
<strokeColor .../>
<fillColor .../>
```

The aircraft symbol appearance comes from the CoT affiliation/type and the imported custom MIL-STD-2525C-style iconset.


v26 note: Emergency aircraft now get a true-red overlay only when `emergency="true"`. Non-emergency ADS-B aircraft continue using the MIL-STD-2525C-style iconset without color overlay tags. Remarks show `Emergency: YES` only when emergency is true.

