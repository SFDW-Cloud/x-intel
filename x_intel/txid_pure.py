"""Pure-Python 2026 `x-client-transaction-id` generator (~0.006-0.04ms/call, zero Node/Chrome dependency).

Reverse-engineered from X's 2026-12 `ca0cb9d7eb5e3.js` bundle and verified byte-for-byte
(SHA-256 animation key & payload match) against the official JS chunk:
- `row_index = key_bytes[1] % 16`
- `frame_time = js_round(((kb[7] % 16) * (kb[0] % 16) * (kb[18] % 16)) / 10) * 10`
- `frame = frames[kb[5] % 4]` (2nd `<path d="...">` inside `#loading-x-anim-0..3`)
- `keyword = "obfiowerehiring"`, `ADDITIONAL_RANDOM_NUMBER = 3`, `EPOCH_OFFSET = 1682924400`
"""

from __future__ import annotations

import base64
import hashlib
import math
from pathlib import Path
import random
import re
import time
from typing import Optional

HERE = Path(__file__).resolve().parent
DEFAULT_SEED_HTML = HERE / "xrev_assets" / "txid_seed.html"

ADDITIONAL_RANDOM_NUMBER = 3
DEFAULT_KEYWORD = "obfiowerehiring"
EPOCH_OFFSET = 1682924400
TOTAL_TIME = 4096

ROW_INDEX_IDX = 1
FRAME_TIME_IDX = (7, 0, 18)


def _js_round(num: float) -> float:
    x = math.floor(num)
    if (num - x) >= 0.5:
        x = math.ceil(num)
    return math.copysign(x, num)


def _solve(value: float, min_val: float, max_val: float, rounding: bool) -> float:
    result = value * (max_val - min_val) / 255.0 + min_val
    return float(math.floor(result)) if rounding else round(result, 2)


def _is_odd(num: int) -> float:
    return -1.0 if (num % 2) else 0.0


def _cubic_calculate(a: float, b: float, m: float) -> float:
    return 3.0 * a * (1.0 - m) * (1.0 - m) * m + 3.0 * b * (1.0 - m) * m * m + m * m * m


def _cubic_get_value(curves: list[float], t: float) -> float:
    start_gradient = end_gradient = start = mid = 0.0
    end = 1.0
    if t <= 0.0:
        if curves[0] > 0.0:
            start_gradient = curves[1] / curves[0]
        elif curves[1] == 0.0 and curves[2] > 0.0:
            start_gradient = curves[3] / curves[2]
        return start_gradient * t
    if t >= 1.0:
        if curves[2] < 1.0:
            end_gradient = (curves[3] - 1.0) / (curves[2] - 1.0)
        elif curves[2] == 1.0 and curves[0] < 1.0:
            end_gradient = (curves[1] - 1.0) / (curves[0] - 1.0)
        return 1.0 + end_gradient * (t - 1.0)
    while start < end:
        mid = (start + end) / 2.0
        x_est = _cubic_calculate(curves[0], curves[2], mid)
        if abs(t - x_est) < 0.00001:
            return _cubic_calculate(curves[1], curves[3], mid)
        if x_est < t:
            start = mid
        else:
            end = mid
    return _cubic_calculate(curves[1], curves[3], mid)


def _interpolate(a: list[float], b: list[float], f: float) -> list[float]:
    return [x * (1.0 - f) + y * f for x, y in zip(a, b)]


def _float_to_hex(x: float) -> str:
    result: list[str] = []
    quotient = int(x)
    fraction = x - quotient
    while quotient > 0:
        quotient = int(x / 16)
        remainder = int(x - (float(quotient) * 16))
        result.insert(0, chr(remainder + 55) if remainder > 9 else str(remainder))
        x = float(quotient)
    if fraction == 0:
        return "".join(result)
    result.append(".")
    while fraction > 0:
        fraction *= 16
        integer = int(fraction)
        fraction -= float(integer)
        result.append(chr(integer + 55) if integer > 9 else str(integer))
    return "".join(result)


def _convert_rotation_to_matrix(rotation: float) -> list[float]:
    rad = math.radians(rotation)
    return [math.cos(rad), -math.sin(rad), math.sin(rad), math.cos(rad)]


def parse_seed_html(html: str) -> tuple[str, dict[int, str]]:
    m = re.search(r'<meta[^>]*name="twitter-site-verification"[^>]*content="([^"]+)"', html)
    if not m:
        m = re.search(r'<meta[^>]*content="([^"]+)"[^>]*name="twitter-site-verification"', html)
    if not m:
        raise ValueError("twitter-site-verification meta tag not found in seed HTML")
    key = m.group(1)
    frames: dict[int, str] = {}
    for idx_str, block in re.findall(r'id="loading-x-anim-(\d)"([\s\S]*?)</svg>', html):
        paths = re.findall(r'<path[^>]*\bd="([^"]+)"', block)
        if paths:
            frames[int(idx_str)] = paths[1] if len(paths) > 1 else paths[0]
    if len(frames) < 4:
        raise ValueError(f"Expected 4 loading-x-anim SVG frames in seed HTML, got {len(frames)}")
    return key, frames


def _get_2d_array(key_bytes: list[int], frames: dict[int, str]) -> list[list[int]]:
    d = frames[key_bytes[5] % 4]
    seg = d[9:].split("C")
    return [[int(x) for x in re.sub(r"[^\d]+", " ", item).strip().split()] for item in seg]


def _animate(frame_row: list[int], target_time: float) -> str:
    from_color = [float(v) for v in [*frame_row[:3], 1]]
    to_color = [float(v) for v in [*frame_row[3:6], 1]]
    from_rotation = [0.0]
    to_rotation = [_solve(float(frame_row[6]), 60.0, 360.0, True)]
    curves = [_solve(float(item), _is_odd(counter), 1.0, False) for counter, item in enumerate(frame_row[7:])]
    val = _cubic_get_value(curves, target_time)
    color = [max(0.0, min(255.0, v)) for v in _interpolate(from_color, to_color, val)]
    rotation = _interpolate(from_rotation, to_rotation, val)
    matrix = _convert_rotation_to_matrix(rotation[0])
    str_arr = [format(round(v), "x") for v in color[:-1]]
    for v in matrix:
        rounded = abs(round(v, 2))
        hv = _float_to_hex(rounded)
        str_arr.append(("0" + hv).lower() if hv.startswith(".") else (hv if hv else "0"))
    str_arr.extend(["0", "0"])
    return re.sub(r"[.-]", "", "".join(str_arr))


def compute_animation_key(
    key_bytes: list[int],
    frames: dict[int, str],
    row_idx: int = ROW_INDEX_IDX,
    ft_idx: tuple[int, int, int] = FRAME_TIME_IDX,
) -> str:
    row_index = key_bytes[row_idx] % 16
    frame_time = 1
    for idx in ft_idx:
        frame_time *= key_bytes[idx] % 16
    frame_time = int(_js_round(frame_time / 10.0) * 10)
    arr = _get_2d_array(key_bytes, frames)
    frame_row = arr[row_index]
    target_time = float(frame_time) / float(TOTAL_TIME)
    return _animate(frame_row, target_time)


class PyTxIdEngine:
    """Zero-dependency pure-Python `x-client-transaction-id` generator with hot-reload on seed HTML change."""

    def __init__(self, seed_html_path: Optional[Path] = None, keyword: str = DEFAULT_KEYWORD) -> None:
        self.seed_html_path = seed_html_path or DEFAULT_SEED_HTML
        self.keyword = keyword
        self._mtime: float = -1.0
        self.key: str = ""
        self.key_bytes: list[int] = []
        self.frames: dict[int, str] = {}
        self.animation_key: str = ""
        self._reload_if_needed()

    def _reload_if_needed(self) -> None:
        st = self.seed_html_path.stat()
        if st.st_mtime == self._mtime and self.animation_key:
            return
        html = self.seed_html_path.read_text(encoding="utf-8")
        key, frames = parse_seed_html(html)
        key_bytes = list(base64.b64decode(key))
        self.key = key
        self.key_bytes = key_bytes
        self.frames = frames
        self.animation_key = compute_animation_key(key_bytes, frames)
        self._mtime = st.st_mtime

    def generate(self, path: str, method: str = "GET", time_now: Optional[int] = None) -> str:
        self._reload_if_needed()
        if time_now is None:
            time_now = math.floor(time.time() - EPOCH_OFFSET)
        time_bytes = [(time_now >> (i * 8)) & 0xFF for i in range(4)]
        digest = hashlib.sha256(f"{method}!{path}!{time_now}{self.keyword}{self.animation_key}".encode("utf-8")).digest()
        rnd = random.randint(0, 255)
        body = [*self.key_bytes, *time_bytes, *list(digest[:16]), ADDITIONAL_RANDOM_NUMBER]
        out = bytes([rnd, *[b ^ rnd for b in body]])
        return base64.b64encode(out).decode("ascii").rstrip("=")
