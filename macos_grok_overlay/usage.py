"""Weekly usage percent from the signed-in grok.com page.

Settings → Usage asks ``GrokBuildBilling/GetGrokCreditsConfig``. The overlay
runs that same call inside the web view, so it uses the account already
signed in there, and parses the reply here.

A missing percent stays missing. A new week often omits the field, and
showing 0% would look like a real reading.
"""

import base64
import json
import math
import struct
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


CREDITS_URL = "https://grok.com/grok_api_v2.GrokBuildBilling/GetGrokCreditsConfig"
USAGE_POLL_SECONDS = 60.0


@dataclass(frozen=True)
class UsageReading:
    """Percent of the weekly pool already used, from 0 to 100."""

    percent: float
    resets_at: float | None = None


def menu_bar_title(percent):
    """Text drawn to the right of the status-item logo."""
    return f" {shown_percent(percent)}%"


def usage_menu_title(reading):
    return f"Usage: {shown_percent(reading.percent)}% this week"


def reset_menu_title(reading, tz=None):
    """Local reset time, or an empty string when the reply has no period end."""
    if reading.resets_at is None:
        return ""
    when = datetime.fromtimestamp(reading.resets_at, tz=timezone.utc)
    if tz is None:
        when = when.astimezone()
    else:
        when = when.astimezone(tz)
    hour = when.strftime("%I").lstrip("0") or "12"
    return f"Resets {when.strftime('%a')} {hour}:{when.strftime('%M')} {when.strftime('%p')}"


def shown_percent(percent):
    shown = math.floor(float(percent) + 0.5)
    if shown < 0:
        return 0
    if shown > 100:
        return 100
    return int(shown)


def cookie_header(cookies):
    """Cookie header for a grok.com request.

    ``cookies`` is an iterable of ``(name, value, domain)``. Other sites are
    left out, and names or values that could break the header are skipped.
    """
    parts = []
    for name, value, domain in cookies:
        if not _domain_is_grok(domain):
            continue
        name = str(name)
        value = str(value)
        if not name or any(char in name or char in value for char in "\r\n;"):
            continue
        parts.append(f"{name}={value}")
    return "; ".join(parts)


def classify_usage_response(status_code, header_status, body):
    """Turn one billing response into a menu-bar update.

    Returns ``("reading", UsageReading)``, ``("signed_out", None)``, or
    ``("keep", None)``. ``keep`` means the last good reading should stay.
    """
    if status_code in (401, 403):
        return ("signed_out", None)
    if status_code != 200:
        return ("keep", None)
    code = grpc_trailer_status(body or b"")
    if code is None and header_status not in (None, ""):
        try:
            code = int(str(header_status).strip())
        except ValueError:
            code = None
    if code in (7, 16):
        return ("signed_out", None)
    if code not in (None, 0):
        return ("keep", None)
    reading = parse_usage_body(body or b"")
    if reading is None:
        return ("keep", None)
    return ("reading", reading)


def load_grok_access_token(path=None, now=None):
    """Bearer token from a Grok CLI ``auth.json``, or None.

    An expired entry is skipped. The token itself is never included in an
    error. This does not refresh or rewrite the file.
    """
    auth_path = Path(path) if path is not None else Path.home() / ".grok" / "auth.json"
    try:
        payload = json.loads(auth_path.read_text())
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    now = now or datetime.now(timezone.utc)
    candidates = []
    for key, entry in payload.items():
        if not isinstance(entry, dict):
            continue
        token = entry.get("key") or entry.get("access_token")
        if not isinstance(token, str) or not token.strip():
            continue
        expires = _iso_to_unix(entry.get("expires_at"))
        if expires is not None and expires <= now.timestamp() + 60:
            continue
        rank = 0 if str(key).startswith("https://auth.x.ai::") else 1
        candidates.append((rank, token.strip()))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]


def parse_usage_body(body):
    """Parse a GetGrokCreditsConfig body, binary or JSON.

    Returns None when the body is empty, malformed, or has no percent.
    """
    if not body:
        return None
    stripped = body.lstrip()
    if stripped.startswith(b"{") or stripped.startswith(b"["):
        try:
            payload = json.loads(stripped.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None
        return parse_credits_json(payload)

    reading = _parse_grpc_web(body)
    if reading is not None:
        return reading

    # application/grpc-web-text is the binary frame encoded as base64 text.
    try:
        decoded = base64.b64decode(stripped, validate=True)
    except Exception:
        return None
    if not decoded or decoded == body:
        return None
    return _parse_grpc_web(decoded)


def parse_credits_json(payload):
    """Parse the CLI-shaped ``{"config": {"creditUsagePercent": ...}}`` object."""
    if not isinstance(payload, dict):
        return None
    config = payload.get("config")
    if not isinstance(config, dict):
        config = payload
    raw = config.get("creditUsagePercent")
    if raw is None:
        return None
    percent = _percent_in_range(raw)
    if percent is None:
        return None
    period = config.get("currentPeriod")
    end = None
    if isinstance(period, dict):
        end = period.get("end")
    if end is None:
        end = config.get("billingPeriodEnd")
    return UsageReading(percent=percent, resets_at=_iso_to_unix(end))


def grpc_trailer_status(body):
    """``grpc-status`` from a gRPC-web trailer frame, or None."""
    if not body:
        return None
    pos = 0
    size = len(body)
    status = None
    while pos + 5 <= size:
        flags = body[pos]
        length = int.from_bytes(body[pos + 1:pos + 5], "big")
        end = pos + 5 + length
        if length < 0 or end > size:
            break
        frame = body[pos + 5:end]
        pos = end
        if not flags & 0x80:
            continue
        text = frame.decode("utf-8", "replace")
        for line in text.splitlines():
            if not line.lower().startswith("grpc-status:"):
                continue
            raw = line.split(":", 1)[1].strip()
            try:
                status = int(raw)
            except ValueError:
                continue
    return status


def _domain_is_grok(domain):
    host = str(domain or "").lstrip(".").lower()
    return host == "grok.com" or host.endswith(".grok.com")


def _percent_in_range(raw):
    try:
        percent = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(percent) or percent < 0 or percent > 100:
        return None
    return percent


def _iso_to_unix(value):
    if not isinstance(value, str) or not value:
        return None
    text = value.replace("Z", "+00:00")
    if "." in text:
        head, rest = text.split(".", 1)
        frac = []
        tz = ""
        for index, char in enumerate(rest):
            if char.isdigit():
                frac.append(char)
            else:
                tz = rest[index:]
                break
        text = head + "." + "".join(frac[:6]) + tz
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def _parse_grpc_web(body):
    for payload in _grpc_payloads(body):
        reading = _reading_from_message(payload)
        if reading is not None:
            return reading
    return None


def _grpc_payloads(body):
    payloads = []
    pos = 0
    saw_frame = False
    size = len(body)
    while pos + 5 <= size:
        flags = body[pos]
        length = int.from_bytes(body[pos + 1:pos + 5], "big")
        end = pos + 5 + length
        if length < 0 or end > size:
            break
        frame = body[pos + 5:end]
        pos = end
        saw_frame = True
        if flags & 0x80:
            continue
        if frame:
            payloads.append(frame)
    if payloads:
        return payloads
    if not saw_frame and body:
        return [body]
    return []


def _reading_from_message(payload):
    try:
        fields = list(_parse_fields(payload))
    except ValueError:
        return None
    config = payload
    for field, wire, value in fields:
        if field == 1 and wire == 2 and value:
            config = value
            break
    if config is not payload:
        try:
            fields = list(_parse_fields(config))
        except ValueError:
            return None
    percent = None
    resets_at = None
    for field, wire, value in fields:
        if field == 1 and percent is None:
            percent = _float_value(wire, value)
        elif field == 5 and wire == 2 and resets_at is None:
            resets_at = _timestamp_seconds(value)
    percent = _percent_in_range(percent)
    if percent is None:
        return None
    return UsageReading(percent=percent, resets_at=resets_at)


def _float_value(wire, value):
    if wire == 5 and len(value) == 4:
        return struct.unpack("<f", value)[0]
    if wire == 1 and len(value) == 8:
        return struct.unpack("<d", value)[0]
    return None


def _timestamp_seconds(chunk):
    seconds = None
    nanos = 0
    try:
        fields = _parse_fields(chunk)
    except ValueError:
        return None
    for field, wire, value in fields:
        if field == 1 and wire == 0:
            seconds = value
        elif field == 2 and wire == 0:
            nanos = value
    if seconds is None:
        return None
    return seconds + nanos / 1_000_000_000


def _parse_fields(buf):
    pos = 0
    size = len(buf)
    while pos < size:
        key, pos = _read_varint(buf, pos)
        field = key >> 3
        wire = key & 7
        if field <= 0:
            raise ValueError("invalid field")
        if wire == 0:
            value, pos = _read_varint(buf, pos)
            yield field, wire, value
        elif wire == 1:
            if pos + 8 > size:
                raise ValueError("truncated 64-bit field")
            yield field, wire, buf[pos:pos + 8]
            pos += 8
        elif wire == 2:
            length, pos = _read_varint(buf, pos)
            end = pos + length
            if length < 0 or end > size:
                raise ValueError("truncated length-delimited field")
            yield field, wire, buf[pos:end]
            pos = end
        elif wire == 5:
            if pos + 4 > size:
                raise ValueError("truncated 32-bit field")
            yield field, wire, buf[pos:pos + 4]
            pos += 4
        else:
            raise ValueError(f"unsupported wire type {wire}")


def _read_varint(buf, pos):
    result = 0
    shift = 0
    size = len(buf)
    while True:
        if pos >= size:
            raise ValueError("truncated varint")
        byte = buf[pos]
        pos += 1
        result |= (byte & 0x7F) << shift
        if not (byte & 0x80):
            return result, pos
        shift += 7
        if shift > 63:
            raise ValueError("varint too long")
