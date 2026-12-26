"""Where the land is: Earth's continents on a 1-degree grid, from Natural Earth's 1:110m land outline (public domain,
naturalearthdata.com), rasterized once. Standard library only.

LAND[i][k]: True on land at latitude -90 + i + 0.5 and longitude -180 + k + 0.5 (degrees east).
"""
import base64
import zlib

N_LAT, N_LON = 180, 360
_DATA = (
    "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"
)


def _decode():
    raw = zlib.decompress(base64.b64decode(_DATA))
    bits = int.from_bytes(raw, "big")
    n = N_LAT * N_LON
    return [[bool((bits >> (n - 1 - (i * N_LON + k))) & 1) for k in range(N_LON)] for i in range(N_LAT)]


LAND = _decode()
