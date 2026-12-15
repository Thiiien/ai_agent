from __future__ import annotations

import json
import socket
from typing import Any

from app.core.config import Settings, is_loopback_host

# GF(256) log/antilog tables for QR Reed-Solomon (primitive polynomial 0x11D)
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_val = 1
for _idx in range(255):
    _GF_EXP[_idx] = _val
    _GF_LOG[_val] = _idx
    _val <<= 1
    if _val & 0x100:
        _val ^= 0x11D
for _idx in range(255, 512):
    _GF_EXP[_idx] = _GF_EXP[_idx - 255]

# shortcut: ISO/IEC 18004 Level-L versions 1..15 (<=520 UTF-8 bytes), extend Table 9 to versions 16..40 if larger QR payloads are needed
_LEVEL_L_SPECS: dict[int, tuple[int, int, int, int, int]] = {
    1: (7, 1, 19, 0, 0),
    2: (10, 1, 34, 0, 0),
    3: (15, 1, 55, 0, 0),
    4: (20, 1, 80, 0, 0),
    5: (26, 1, 108, 0, 0),
    6: (18, 2, 68, 0, 0),
    7: (20, 2, 78, 0, 0),
    8: (24, 2, 97, 0, 0),
    9: (30, 2, 116, 0, 0),
    10: (18, 2, 68, 2, 69),
    11: (20, 4, 81, 0, 0),
    12: (24, 2, 92, 2, 93),
    13: (26, 4, 107, 0, 0),
    14: (30, 3, 115, 1, 116),
    15: (22, 5, 87, 1, 88),
}

# ISO/IEC 18004 Annex E alignment pattern center coordinates
_ALIGNMENT_CENTERS: dict[int, tuple[int, ...]] = {
    1: (),
    2: (6, 18),
    3: (6, 22),
    4: (6, 26),
    5: (6, 30),
    6: (6, 34),
    7: (6, 22, 38),
    8: (6, 24, 42),
    9: (6, 26, 46),
    10: (6, 28, 50),
    11: (6, 30, 54),
    12: (6, 32, 58),
    13: (6, 34, 62),
    14: (6, 26, 46, 66),
    15: (6, 26, 48, 70),
}


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator_poly(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        root = _GF_EXP[i]
        nxt = [0] * (len(poly) + 1)
        for j, coeff in enumerate(poly):
            nxt[j] ^= coeff
            nxt[j + 1] ^= _gf_mul(coeff, root)
        poly = nxt
    return poly


def _rs_encode_block(data: list[int], ec_len: int) -> list[int]:
    gen = _rs_generator_poly(ec_len)
    rem = [0] * ec_len
    for byte in data:
        factor = byte ^ rem[0]
        rem = [*rem[1:], 0]
        if factor != 0:
            for j in range(ec_len):
                rem[j] ^= _gf_mul(gen[j + 1], factor)
    return rem


def _select_version_for_bytes(payload_len: int) -> int:
    for ver, (_, g1_b, g1_cw, g2_b, g2_cw) in _LEVEL_L_SPECS.items():
        total_data_cw = g1_b * g1_cw + g2_b * g2_cw
        header_bits = 4 + (8 if ver <= 9 else 16)
        if header_bits + payload_len * 8 <= total_data_cw * 8:
            return ver
    raise ValueError(f"QR payload too large ({payload_len} bytes; max supported is 520 bytes).")


def _encode_codewords(payload: bytes, version: int) -> list[int]:
    ec_cw, g1_b, g1_cw, g2_b, g2_cw = _LEVEL_L_SPECS[version]
    total_data_cw = g1_b * g1_cw + g2_b * g2_cw
    cc_bits = 8 if version <= 9 else 16

    bits: list[int] = [0, 1, 0, 0]  # Byte mode (0100)
    bits.extend(((len(payload) >> shift) & 1) for shift in range(cc_bits - 1, -1, -1))
    for b in payload:
        bits.extend(((b >> shift) & 1) for shift in range(7, -1, -1))

    capacity_bits = total_data_cw * 8
    bits.extend([0] * min(4, capacity_bits - len(bits)))
    while len(bits) % 8 != 0:
        bits.append(0)

    data_cw = [
        int("".join(str(x) for x in bits[i : i + 8]), 2)
        for i in range(0, len(bits), 8)
    ]
    pad_bytes = (0xEC, 0x11)
    pad_idx = 0
    while len(data_cw) < total_data_cw:
        data_cw.append(pad_bytes[pad_idx % 2])
        pad_idx += 1

    block_lengths = [g1_cw] * g1_b + [g2_cw] * g2_b
    data_blocks: list[list[int]] = []
    ec_blocks: list[list[int]] = []
    offset = 0
    for b_len in block_lengths:
        blk = data_cw[offset : offset + b_len]
        offset += b_len
        data_blocks.append(blk)
        ec_blocks.append(_rs_encode_block(blk, ec_cw))

    interleaved: list[int] = []
    max_data_len = max(block_lengths)
    for col in range(max_data_len):
        for blk in data_blocks:
            if col < len(blk):
                interleaved.append(blk[col])
    for col in range(ec_cw):
        for ec_blk in ec_blocks:
            interleaved.append(ec_blk[col])
    return interleaved


def _place_base_patterns(version: int) -> tuple[list[list[bool]], list[list[bool]]]:
    size = 17 + 4 * version
    modules = [[False] * size for _ in range(size)]
    is_func = [[False] * size for _ in range(size)]

    def _set_fn(r: int, c: int, dark: bool) -> None:
        if 0 <= r < size and 0 <= c < size:
            modules[r][c] = dark
            is_func[r][c] = True

    for fr, fc in ((0, 0), (0, size - 7), (size - 7, 0)):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                is_border_sep = dr in (-1, 7) or dc in (-1, 7)
                dark = not is_border_sep and (
                    dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4)
                )
                _set_fn(fr + dr, fc + dc, dark)

    for i in range(8, size - 8):
        _set_fn(6, i, (i % 2) == 0)
        _set_fn(i, 6, (i % 2) == 0)

    centers = _ALIGNMENT_CENTERS[version]
    for ar in centers:
        for ac in centers:
            if (ar < 9 and ac < 9) or (ar < 9 and ac >= size - 8) or (ar >= size - 8 and ac < 9):
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    dist = max(abs(dr), abs(dc))
                    _set_fn(ar + dr, ac + dc, dist != 1)

    # Reserve Format Information slots + fixed dark module
    for i in range(9):
        if i != 6:
            is_func[8][i] = True
            is_func[i][8] = True
    for i in range(8):
        is_func[8][size - 1 - i] = True
        if i < 7:
            is_func[size - 1 - i][8] = True
    _set_fn(4 * version + 9, 8, True)

    # Version Information (18-bit BCH(18,6) with 0x1F25) for Version >= 7
    if version >= 7:
        rem = version << 12
        for bit in range(17, 11, -1):
            if rem & (1 << bit):
                rem ^= 0x1F25 << (bit - 12)
        ver_bits = (version << 12) | rem
        for i in range(18):
            dark = bool((ver_bits >> i) & 1)
            a, b = i // 3, i % 3
            _set_fn(a, size - 11 + b, dark)
            _set_fn(size - 11 + b, a, dark)

    return modules, is_func


def _write_format_bits(grid: list[list[bool]], mask_id: int) -> None:
    size = len(grid)
    data = (0b01 << 3) | mask_id  # Level L (01)
    rem = data << 10
    for bit in range(14, 9, -1):
        if rem & (1 << bit):
            rem ^= 0x537 << (bit - 10)
    fmt = ((data << 10) | rem) ^ 0x5412

    coords_1 = [
        (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
        (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
    ]
    coords_2 = [
        (size - 1, 8), (size - 2, 8), (size - 3, 8), (size - 4, 8),
        (size - 5, 8), (size - 6, 8), (size - 7, 8),
        (8, size - 8), (8, size - 7), (8, size - 6), (8, size - 5),
        (8, size - 4), (8, size - 3), (8, size - 2), (8, size - 1),
    ]
    for idx in range(15):
        dark = bool((fmt >> (14 - idx)) & 1)
        r1, c1 = coords_1[idx]
        r2, c2 = coords_2[idx]
        grid[r1][c1] = dark
        grid[r2][c2] = dark


def _mask_condition(mask_id: int, r: int, c: int) -> bool:
    if mask_id == 0:
        return (r + c) % 2 == 0
    if mask_id == 1:
        return r % 2 == 0
    if mask_id == 2:
        return c % 3 == 0
    if mask_id == 3:
        return (r + c) % 3 == 0
    if mask_id == 4:
        return ((r // 2) + (c // 3)) % 2 == 0
    if mask_id == 5:
        return ((r * c) % 2 + (r * c) % 3) == 0
    if mask_id == 6:
        return (((r * c) % 2 + (r * c) % 3) % 2) == 0
    return (((r + c) % 2 + (r * c) % 3) % 2) == 0


def _penalty_score(grid: list[list[bool]]) -> int:
    size = len(grid)
    score = 0
    for line in (*grid, *zip(*grid, strict=False)):
        run_color = line[0]
        run_len = 1
        for cell in line[1:]:
            if cell == run_color:
                run_len += 1
            else:
                if run_len >= 5:
                    score += 3 + (run_len - 5)
                run_color = cell
                run_len = 1
        if run_len >= 5:
            score += 3 + (run_len - 5)

    for r in range(size - 1):
        row_a, row_b = grid[r], grid[r + 1]
        for c in range(size - 1):
            v = row_a[c]
            if row_a[c + 1] == v and row_b[c] == v and row_b[c + 1] == v:
                score += 3

    dark_count = sum(sum(1 for cell in row if cell) for row in grid)
    total = size * size
    score += (abs(dark_count * 20 - total * 10) // total) * 10
    return score


def build_qr_matrix(text: str) -> list[list[bool]]:
    payload = text.encode("utf-8")
    version = _select_version_for_bytes(len(payload))
    codewords = _encode_codewords(payload, version)
    modules, is_func = _place_base_patterns(version)
    size = len(modules)

    bit_stream = [((cw >> shift) & 1) for cw in codewords for shift in range(7, -1, -1)]
    bit_idx = 0
    upward = True
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for r in rows:
            for dc in (0, -1):
                c = col + dc
                if not is_func[r][c]:
                    modules[r][c] = bool(bit_stream[bit_idx]) if bit_idx < len(bit_stream) else False
                    bit_idx += 1
        upward = not upward
        col -= 2

    best_grid: list[list[bool]] | None = None
    best_penalty = 1 << 30
    for mask_id in range(8):
        cand = [
            [
                cell if is_func[r][c] else (cell ^ _mask_condition(mask_id, r, c))
                for c, cell in enumerate(row)
            ]
            for r, row in enumerate(modules)
        ]
        _write_format_bits(cand, mask_id)
        pen = _penalty_score(cand)
        if pen < best_penalty:
            best_penalty = pen
            best_grid = cand

    assert best_grid is not None
    return best_grid


def render_qr_svg(text: str, *, quiet_zone: int = 4) -> str:
    """Render an ISO/IEC 18004 Level-L QR code as a compact standalone <svg> string."""
    grid = build_qr_matrix(text)
    size = len(grid)
    dim = size + 2 * quiet_zone
    segments: list[str] = []
    for r, row in enumerate(grid):
        c = 0
        y = r + quiet_zone
        while c < size:
            if not row[c]:
                c += 1
                continue
            start = c
            while c < size and row[c]:
                c += 1
            run = c - start
            x = start + quiet_zone
            segments.append(f"M{x} {y}h{run}v1h-{run}z")
    path_d = "".join(segments)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {dim} {dim}" '
        f'shape-rendering="crispEdges" role="img" aria-label="Aegis Pairing QR Code">'
        f'<rect width="{dim}" height="{dim}" fill="#ffffff"/>'
        f'<path fill="#000000" d="{path_d}"/>'
        f"</svg>"
    )


def _detect_local_lan_ipv4() -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("10.255.255.255", 1))
            ip = str(sock.getsockname()[0]).strip()
            if ip and not is_loopback_host(ip):
                return ip
    except OSError:
        return None
    return None


def _extract_host_only(raw_host_header: str) -> str:
    token = raw_host_header.split(",", 1)[0].strip().lower()
    if token.startswith("[") and "]" in token:
        return token[1 : token.index("]")]
    if token.count(":") == 1:
        host_part, port_part = token.rsplit(":", 1)
        if port_part.isdigit():
            return host_part
    return token


def resolve_pairing_base_url(request: Any | None, settings: Settings) -> str:
    if settings.public_base_url.strip():
        return settings.public_base_url.strip().rstrip("/")

    scheme = "http"
    raw_host_hdr = ""
    if request is not None:
        fwd_proto = str(request.headers.get("x-forwarded-proto", "")).split(",", 1)[0].strip().lower()
        if fwd_proto in ("http", "https"):
            scheme = fwd_proto
        elif getattr(getattr(request, "url", None), "scheme", "") in ("http", "https"):
            scheme = request.url.scheme
        raw_host_hdr = (
            str(request.headers.get("x-forwarded-host", "")).strip()
            or str(request.headers.get("host", "")).strip()
        )

    first_host = raw_host_hdr.split(",", 1)[0].strip().rstrip("/") if raw_host_hdr else ""
    host_only = _extract_host_only(first_host) if first_host else ""
    if first_host and host_only not in ("", "testserver") and not is_loopback_host(host_only):
        return f"{scheme}://{first_host}"

    bh = settings.backend_host.strip()
    if bh in ("0.0.0.0", "::", "[::]"):
        lan_ip = _detect_local_lan_ipv4()
        if lan_ip:
            return f"{scheme}://{lan_ip}:{settings.backend_port}"
    elif bh and not is_loopback_host(bh):
        fmt_bh = f"[{bh}]" if ":" in bh and not bh.startswith("[") else bh
        return f"{scheme}://{fmt_bh}:{settings.backend_port}"

    if first_host and host_only not in ("", "testserver"):
        return f"{scheme}://{first_host}"
    return f"http://127.0.0.1:{settings.backend_port}"


def build_pairing_qr_bundle(
    *,
    base_url: str,
    user_id: str,
    token: str,
) -> tuple[dict[str, str], str]:
    payload: dict[str, str] = {
        "type": "aegis.pair.v1",
        "base_url": base_url.rstrip("/"),
        "user_id": user_id,
        "token": token,
    }
    compact_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return payload, render_qr_svg(compact_json)
