"""Independent AIS provider transport and stable per-MMSI fusion for TAK Gateway i215.

No external dependencies. A shared connection state is updated under a lock; no API
credentials are written to vessel cache or diagnostics. The fused record is the
latest valid POSITION, enriched with persisted static attributes from either feed.
"""
from __future__ import annotations
import base64
import datetime as dt
import hashlib
import json
import math
import os
import socket
import ssl
import struct
import threading
import time
from typing import Any, Dict, Optional

POSITION_TYPES = frozenset(('PositionReport', 'StandardClassBPositionReport', 'ExtendedClassBPositionReport'))
STATIC_TYPES = frozenset(('ShipStaticData', 'StaticDataReport'))


def valid_mmsi(value: Any) -> str:
    text = str(value or '').strip()
    return text if len(text) == 9 and text.isdecimal() and text != '000000000' else ''


def event_epoch(value: Any, fallback: Optional[float] = None) -> float:
    if isinstance(value, (float, int)) and math.isfinite(float(value)):
        return float(value)
    if isinstance(value, str) and value.strip():
        value = value.strip()
        for candidate in (value.replace('Z', '+00:00'), value.removesuffix(' UTC').strip()):
            try:
                return dt.datetime.fromisoformat(candidate).timestamp()
            except (ValueError, OverflowError):
                pass
    return time.time() if fallback is None else float(fallback)


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds').replace('+00:00','Z')


class AisFusionState:
    """No global last-writer master: per-MMSI position timestamp comparison.

    Static fields are tracked independently and never update a position timestamp.
    Duplicate reports from different providers contribute provenance only.
    """
    def __init__(self, initial: Optional[dict] = None) -> None:
        self.lock = threading.RLock()
        self.entries: Dict[str, dict] = {}
        self.providers: Dict[str, dict] = {
            p: {'state': 'idle', 'connected': False, 'messages': 0, 'positions': 0,
                'static': 0, 'duplicates': 0, 'last_error': '', 'last_received': ''}
            for p in ('aisstream', 'openwaters')
        }
        initial = initial if isinstance(initial, dict) else {}
        previous = initial.get('entries')
        if isinstance(previous, dict):
            for mmsi, entry in previous.items():
                if valid_mmsi(mmsi) and isinstance(entry, dict):
                    self.entries[mmsi] = entry
        # Old i213 cache carried only vessels and one batch timestamp, which
        # cannot prove per-position freshness. Never replay these as live fixes.

    def source_state(self, provider: str, **changes: Any) -> None:
        with self.lock:
            row = self.providers.setdefault(provider, {})
            row.update(changes)

    def absorb(self, provider: str, vessel: Optional[dict], static: Optional[dict],
               reported_at: float, msg_type: str, upstream: str = '') -> bool:
        mmsi = valid_mmsi((vessel or static or {}).get('mmsi'))
        if not mmsi: return False
        now = time.time()
        # Prevent a remote timestamp in the future creating immortal markers.
        when = max(0.0, min(now, float(reported_at)))
        with self.lock:
            p = self.providers[provider]
            p['messages'] = int(p.get('messages') or 0) + 1
            p['last_received'] = utc_now()
            p['upstream'] = upstream[:80]
            entry = self.entries.setdefault(mmsi, {'position': None, 'static': {}, 'provider_seen': {},
                                                     'position_time': 0.0, 'static_time': 0.0})
            entry['provider_seen'][provider] = {'report_time': when, 'received_at': now, 'upstream': upstream[:80]}
            if isinstance(static, dict):
                p['static'] = int(p.get('static') or 0) + 1
                # Keep known nonempty metadata unless a newer static field arrives.
                if when >= float(entry.get('static_time') or 0):
                    for key, value in static.items():
                        if key not in ('lat', 'lon', 'sog', 'cog', 'heading', 'observed') and value not in (None, ''):
                            entry['static'][key] = value
                    entry['static_time'] = when
            if not isinstance(vessel, dict): return True
            try:
                lat, lon = float(vessel['lat']), float(vessel['lon'])
            except (KeyError, TypeError, ValueError): return True
            if not (math.isfinite(lat) and math.isfinite(lon) and -90 <= lat <= 90 and -180 <= lon <= 180):
                return True
            p['positions'] = int(p.get('positions') or 0) + 1
            old = entry.get('position')
            oldtime = float(entry.get('position_time') or 0)
            # Ignore older replayed positions, no matter their arrival order.
            if when < oldtime - 0.001:
                p['duplicates'] = int(p.get('duplicates') or 0) + 1
                return True
            if old is not None and abs(when - oldtime) < 0.001:
                # Same fix from multiple stations/providers is not a new position.
                p['duplicates'] = int(p.get('duplicates') or 0) + 1
                return True
            entry['position'] = dict(vessel)
            entry['position_time'] = when
            entry['received_at'] = now
            entry['position_provider'] = provider
            return True

    def view(self, stale_seconds: int) -> tuple[dict, dict]:
        now = time.time()
        stale_seconds = max(60, int(stale_seconds))
        with self.lock:
            # Bound disk storage: retain static data for 1 day after last reception,
            # but never display an expired position as current.
            for mmsi, entry in list(self.entries.items()):
                last = max((float(p.get('received_at') or 0) for p in entry.get('provider_seen', {}).values()), default=0.0)
                if last and now-last > 86400: self.entries.pop(mmsi, None)
            positions = {}
            for mmsi, entry in self.entries.items():
                if not isinstance(entry.get('position'), dict): continue
                if now - float(entry.get('position_time') or 0) > stale_seconds: continue
                pos = dict(entry['position'])
                static = entry.get('static') or {}
                for key, value in static.items():
                    if value not in (None, '') and (not pos.get(key) or key == 'ais_type_code'):
                        pos[key] = value
                pos['_position_provider'] = entry.get('position_provider')
                pos['_provider_seen'] = dict(entry.get('provider_seen') or {})
                positions[mmsi] = pos
            return positions, {p: dict(stats) for p, stats in self.providers.items()}

    def disk_snapshot(self) -> dict:
        with self.lock:
            return {'schema': 2, 'saved_at': utc_now(), 'entries': self.entries}


class SimpleAisWebSocket:
    """RFC6455 text client (TLS, masked client frames, ping/pong, fragmentation).

    Intentionally doesn't negotiate extensions/compression; frames are bounded to
    prevent unexpected memory growth. Both endpoints serve uncompressed frames.
    """
    MAX_FRAME = 2 * 1024 * 1024
    def __init__(self, host: str, path: str, headers: Optional[dict] = None):
        self.sock = None
        self._pending = bytearray()
        raw = socket.create_connection((host, 443), timeout=12)
        try:
            self.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=host)
            self.sock.settimeout(12)
            key = base64.b64encode(os.urandom(16)).decode('ascii')
            fields = [f'GET {path} HTTP/1.1', f'Host: {host}', 'Upgrade: websocket',
                      'Connection: Upgrade', f'Sec-WebSocket-Key: {key}',
                      'Sec-WebSocket-Version: 13', 'User-Agent: TAK-Gateway-AIS/1.1', '']
            for k, v in (headers or {}).items():
                if k.lower() not in ('authorization',): raise ValueError('unapproved HTTP header')
                fields.insert(-1, f'{k}: {v}')
            self.sock.sendall(('\r\n'.join(fields) + '\r\n').encode('ascii'))
            header = b''
            while b'\r\n\r\n' not in header and len(header) < 16384:
                part = self.sock.recv(2048)
                if not part: raise OSError('WebSocket handshake ended early')
                header += part
            if b'\r\n\r\n' not in header: raise OSError('WebSocket handshake too large')
            response, _, trailing = header.partition(b'\r\n\r\n')
            status = response.split(b'\r\n', 1)[0]
            if b' 101 ' not in status: raise OSError('WebSocket handshake rejected: ' + status.decode('ascii','replace')[:90])
            response_l = response.lower()
            if b'upgrade: websocket' not in response_l: raise OSError('Invalid WebSocket upgrade')
            accept = base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode('ascii')).digest())
            if b'sec-websocket-accept: ' + accept.lower() not in response_l: raise OSError('WebSocket handshake key mismatch')
            self._pending = bytearray(trailing)
            self.sock.settimeout(5)
        except Exception:
            self.close()
            raise

    def _exact(self, n: int) -> bytes:
        while len(self._pending) < n:
            chunk = self.sock.recv(min(65536, n-len(self._pending)))
            if not chunk: raise OSError('WebSocket disconnected')
            self._pending.extend(chunk)
        b = bytes(self._pending[:n]); del self._pending[:n]
        return b

    def send(self, op: int, payload: bytes = b'') -> None:
        if isinstance(payload, str): payload = payload.encode('utf-8')
        if len(payload) > self.MAX_FRAME: raise ValueError('WebSocket send too large')
        first = 0x80 | op
        n = len(payload)
        head = bytes((first, 0x80 | n)) if n < 126 else (bytes((first, 0x80|126))+struct.pack('!H',n) if n < 65536 else bytes((first, 0x80|127))+struct.pack('!Q',n))
        mask = os.urandom(4)
        self.sock.sendall(head + mask + bytes(v ^ mask[i % 4] for i, v in enumerate(payload)))

    def send_json(self, obj: dict) -> None:
        self.send(1, json.dumps(obj, separators=(',', ':')).encode('utf-8'))

    def receive_json(self) -> Optional[dict]:
        chunks = []
        size = 0
        started = False
        while True:
            a,b = self._exact(2)
            fin = bool(a & 0x80); op = a & 15
            if a & 0x70: raise OSError('Unsupported WebSocket extension')
            n = b & 127
            if n == 126: n = struct.unpack('!H', self._exact(2))[0]
            if n == 127: n = struct.unpack('!Q', self._exact(8))[0]
            if n > self.MAX_FRAME or size+n > self.MAX_FRAME: raise OSError('WebSocket message too large')
            mask = self._exact(4) if b & 0x80 else b''
            data = self._exact(n)
            if mask: data = bytes(x ^ mask[i%4] for i,x in enumerate(data))
            if op == 8: raise OSError('WebSocket closed by server')
            if op == 9:
                self.send(10,data)
                continue
            if op == 10: continue
            if op not in (0,1,2): continue
            if op == 0 and not started: raise OSError('Unexpected continuation frame')
            if op in (1,2): started = True
            chunks.append(data); size += n
            if fin:
                try:
                    result = json.loads(b''.join(chunks).decode('utf-8'))
                except (UnicodeError, json.JSONDecodeError): return None
                return result if isinstance(result, dict) else None

    def close(self):
        if self.sock is not None:
            try: self.sock.close()
            except OSError: pass
            self.sock = None
