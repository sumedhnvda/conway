"""Use libqrencode without writing the invitation to disk."""

import ctypes as c
import threading


class QR(c.Structure):
    _fields_ = [("version", c.c_int), ("width", c.c_int), ("data", c.POINTER(c.c_ubyte))]


_BIT_TO_BYTE = bytes(0x00 if b & 1 else 0xFF for b in range(256))
_LIB = None
_LIB_LOCK = threading.Lock()


def _load_lib():
    global _LIB
    lib = _LIB
    if lib is not None:
        return lib
    with _LIB_LOCK:
        if _LIB is None:
            lib = c.CDLL("libqrencode.so.4")
            lib.QRcode_encodeString8bit.argtypes = [c.c_char_p, c.c_int, c.c_int]
            lib.QRcode_encodeString8bit.restype = c.POINTER(QR)
            lib.QRcode_free.argtypes = [c.POINTER(QR)]
            lib.QRcode_free.restype = None
            _LIB = lib
        return _LIB


def raster(payload):
    if not isinstance(payload, str) or not payload:
        raise OSError("Could not encode invitation")
    try:
        raw_in = payload.encode("ascii")
    except UnicodeEncodeError:
        raise OSError("Could not encode invitation") from None
    if b"\x00" in raw_in:
        raise OSError("Could not encode invitation")

    lib = _load_lib()
    qr = lib.QRcode_encodeString8bit(raw_in, 0, 1)
    if not qr:
        raise OSError("Could not encode invitation")
    try:
        w = qr.contents.width
        raw = c.string_at(qr.contents.data, w * w)
    finally:
        lib.QRcode_free(qr)

    # Four quiet modules, integer scaling, RGB with no interpolation.
    scale = 234 // (w + 8)
    side = scale * (w + 8)
    step = scale * 3
    mono = raw.translate(_BIT_TO_BYTE)
    expanded = bytearray(w * w * step)
    for k in range(step):
        expanded[k::step] = mono

    row_bytes = w * step
    pad = b"\xff" * (4 * step)
    margin = b"\xff" * (4 * scale * side * 3)
    chunks = [margin]
    exp_bytes = bytes(expanded)
    for off in range(0, w * row_bytes, row_bytes):
        chunks.append((pad + exp_bytes[off : off + row_bytes] + pad) * scale)
    chunks.append(margin)
    return side, b"".join(chunks)
