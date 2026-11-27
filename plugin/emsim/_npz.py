"""Minimal .npz reader without numpy (fallback path).  Returns {name: (shape, flat list)}."""
import ast
import struct
import zipfile
from array import array

_TYPES = {"<f4": ("f", 4), "<f8": ("d", 8), "<i4": ("i", 4), "<i8": ("q", 8), "|u1": ("B", 1), "|b1": ("B", 1),
          "<u4": ("I", 4), "<i2": ("h", 2), "|i1": ("b", 1)}


def load(path):
    out = {}
    with zipfile.ZipFile(path) as z:
        for name in z.namelist():
            raw = z.read(name)
            if raw[:6] != b"\x93NUMPY":
                continue
            major = raw[6]
            if major == 1:
                hl = struct.unpack("<H", raw[8:10])[0]; off = 10
            else:
                hl = struct.unpack("<I", raw[8:12])[0]; off = 12
            hdr = ast.literal_eval(raw[off:off + hl].decode("latin1"))
            body = raw[off + hl:]
            descr = hdr["descr"]; shape = tuple(hdr["shape"])
            if hdr.get("fortran_order"):
                raise ValueError("fortran order not supported")
            if descr not in _TYPES:
                raise ValueError(f"dtype {descr} not supported")
            code, size = _TYPES[descr]
            a = array(code)
            a.frombytes(body[:len(body) - (len(body) % size)])
            out[name[:-4] if name.endswith(".npy") else name] = (shape, a.tolist())
    return out
