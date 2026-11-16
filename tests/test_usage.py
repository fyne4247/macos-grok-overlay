import base64
import json
import os
import struct
import tempfile
import unittest
from datetime import datetime, timezone

from macos_grok_overlay.usage import (
    UsageReading,
    classify_usage_response,
    cookie_header,
    load_grok_access_token,
    menu_bar_title,
    parse_credits_json,
    parse_usage_body,
    reset_menu_title,
    usage_menu_title,
)


def _varint(number):
    out = bytearray()
    while True:
        piece = number & 0x7F
        number >>= 7
        if number:
            out.append(piece | 0x80)
        else:
            out.append(piece)
            return bytes(out)


def _key(field, wire):
    return _varint((field << 3) | wire)


def _message(field, payload):
    return _key(field, 2) + _varint(len(payload)) + payload


def _credits_frame(percent, reset_seconds=None, wrap=True):
    config = _key(1, 5) + struct.pack("<f", percent)
    if reset_seconds is not None:
        timestamp = _key(1, 0) + _varint(reset_seconds)
        config += _message(5, timestamp)
    payload = _message(1, config) if wrap else config
    return b"\x00" + len(payload).to_bytes(4, "big") + payload


class UsageParseTests(unittest.TestCase):
    def test_grpc_web_percent_and_reset(self):
        reading = parse_usage_body(_credits_frame(42.4, 1_800_000_000))
        self.assertAlmostEqual(42.4, reading.percent, places=5)
        self.assertEqual(1_800_000_000, reading.resets_at)

    def test_unwrapped_protobuf_and_trailer_frame(self):
        frame = _credits_frame(8, wrap=False)
        trailer = b"\x80\x00\x00\x00\x00"
        reading = parse_usage_body(frame + trailer)
        self.assertEqual(8, reading.percent)
        self.assertIsNone(reading.resets_at)

    def test_grpc_web_text_is_base64_of_the_frame(self):
        frame = _credits_frame(15)
        reading = parse_usage_body(base64.b64encode(frame))
        self.assertEqual(15, reading.percent)

    def test_missing_percent_is_not_zero(self):
        timestamp = _message(5, _key(1, 0) + _varint(1_800_000_000))
        payload = _message(1, timestamp)
        body = b"\x00" + len(payload).to_bytes(4, "big") + payload
        self.assertIsNone(parse_usage_body(body))

    def test_explicit_zero_is_kept(self):
        reading = parse_usage_body(_credits_frame(0))
        self.assertEqual(0, reading.percent)

    def test_percent_outside_the_scale_is_ignored(self):
        self.assertIsNone(parse_usage_body(_credits_frame(150)))
        self.assertIsNone(parse_usage_body(_credits_frame(-1)))

    def test_json_credits_config(self):
        reading = parse_credits_json({
            "config": {
                "creditUsagePercent": 9,
                "currentPeriod": {
                    "type": "USAGE_PERIOD_TYPE_WEEKLY",
                    "end": "2026-11-01T19:34:33Z",
                },
            }
        })
        self.assertEqual(9, reading.percent)
        self.assertEqual(
            datetime(2026, 11, 1, 19, 34, 33, tzinfo=timezone.utc).timestamp(),
            reading.resets_at,
        )

    def test_json_without_a_percent_is_unknown(self):
        self.assertIsNone(parse_credits_json({
            "config": {"currentPeriod": {"type": "USAGE_PERIOD_TYPE_WEEKLY"}}
        }))

    def test_json_body_and_garbage(self):
        body = b'{"creditUsagePercent": 12.2}'
        self.assertEqual(12.2, parse_usage_body(body).percent)
        self.assertIsNone(parse_usage_body(b""))
        self.assertIsNone(parse_usage_body(b"not a reply"))


class UsageDisplayTests(unittest.TestCase):
    def test_menu_bar_rounds_half_up(self):
        self.assertEqual(" 42%", menu_bar_title(42.4))
        self.assertEqual(" 43%", menu_bar_title(42.5))
        self.assertEqual(" 0%", menu_bar_title(0))
        self.assertEqual(" 100%", menu_bar_title(100))

    def test_menu_lines(self):
        reading = UsageReading(percent=9.2, resets_at=1_800_000_000)
        self.assertEqual("Usage: 9% this week", usage_menu_title(reading))
        when = datetime.fromtimestamp(1_800_000_000, tz=timezone.utc)
        hour = when.strftime("%I").lstrip("0")
        self.assertEqual(
            f"Resets {when.strftime('%a')} {hour}:{when.strftime('%M')} {when.strftime('%p')}",
            reset_menu_title(reading, tz=timezone.utc),
        )
        self.assertEqual("", reset_menu_title(UsageReading(percent=1)))

    def test_response_classification(self):
        frame = _credits_frame(33)
        kind, reading = classify_usage_response(200, None, frame)
        self.assertEqual("reading", kind)
        self.assertEqual(33, reading.percent)
        self.assertEqual(("signed_out", None), classify_usage_response(401, None, b""))
        trailer = frame + b"\x80" + len(b"grpc-status: 16\r\n").to_bytes(4, "big") + b"grpc-status: 16\r\n"
        self.assertEqual(("signed_out", None), classify_usage_response(200, None, trailer))
        self.assertEqual(("keep", None), classify_usage_response(500, None, frame))
        self.assertEqual(("keep", None), classify_usage_response(200, "2", frame))

    def test_cookie_header_is_only_grok(self):
        header = cookie_header([
            ("sso", "yes", ".grok.com"),
            ("other", "no", ".x.com"),
            ("bad", "a\nb", "grok.com"),
        ])
        self.assertEqual("sso=yes", header)
        self.assertNotIn("other", header)

    def test_access_token_skips_expired_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "auth.json")
            with open(path, "w") as handle:
                json.dump({
                    "https://auth.x.ai::client": {
                        "key": "fresh",
                        "expires_at": "2026-12-01T00:00:00Z",
                    },
                    "other": {
                        "access_token": "stale",
                        "expires_at": "2020-01-01T00:00:00Z",
                    },
                }, handle)
            now = datetime(2026, 11, 16, tzinfo=timezone.utc)
            self.assertEqual("fresh", load_grok_access_token(path, now=now))
