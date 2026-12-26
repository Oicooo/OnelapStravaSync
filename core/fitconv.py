"""Pure-Python in-memory FIT coordinate converter (GCJ-02 -> WGS-84).

Patches only latitude/longitude sint32 fields inside Record, Lap, and Session
messages and recomputes the official FIT 16-bit CRC, preserving all other
fields, unknown fields, and developer data. Operates strictly in memory.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

_GCJ_A = 6378245.0
_GCJ_EE = 0.00669342162296594323

_FIT_HEADER_NO_CRC = 12
_FIT_HEADER_CRC = 14
_FIT_CRC_SIZE = 2
_FIT_DATA_TYPE = b".FIT"

_COMPRESSED_HEADER_MASK = 0x80
_COMPRESSED_LOCAL_MSG_MASK = 0x60
_DEFINITION_MASK = 0x40
_DEV_DATA_MASK = 0x20
_LOCAL_MSG_MASK = 0x0F

_BASE_SINT32 = 0x85
_BASE_SINT32_INDEX = 0x05
_SINT32_INVALID = 0x7FFFFFFF

_MSG_SESSION = 18
_MSG_LAP = 19
_MSG_RECORD = 20

_COORDINATE_PAIRS: Dict[int, List[Tuple[int, int]]] = {
    _MSG_RECORD: [(0, 1)],
    _MSG_LAP: [(3, 4), (5, 6)],
    _MSG_SESSION: [(3, 4), (29, 30), (31, 32), (38, 39)],
}

_FIT_CRC_TABLE = (
    0x0000, 0xCC01, 0xD801, 0x1400, 0xF001, 0x3C00, 0x2800, 0xE401,
    0xA001, 0x6C00, 0x7800, 0xB401, 0x5000, 0x9C01, 0x8801, 0x4400,
)


def fit_crc16(data: bytes | bytearray | memoryview) -> int:
    """Compute Garmin FIT 16-bit CRC over bytes."""
    crc = 0
    for byte in data:
        tmp = _FIT_CRC_TABLE[crc & 0x0F]
        crc = (crc >> 4) & 0x0FFF
        crc = crc ^ tmp ^ _FIT_CRC_TABLE[byte & 0x0F]

        tmp = _FIT_CRC_TABLE[crc & 0x0F]
        crc = (crc >> 4) & 0x0FFF
        crc = crc ^ tmp ^ _FIT_CRC_TABLE[(byte >> 4) & 0x0F]
    return crc & 0xFFFF


def _out_of_china(lat: float, lon: float) -> bool:
    return lon < 72.004 or lon > 137.8347 or lat < 0.8293 or lat > 55.8271


def _transform_lat(x: float, y: float) -> float:
    ret = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * math.sqrt(abs(x))
    ret += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(y * math.pi) + 40.0 * math.sin(y / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (160.0 * math.sin(y / 12.0 * math.pi) + 320.0 * math.sin(y * math.pi / 30.0)) * 2.0 / 3.0
    return ret


def _transform_lon(x: float, y: float) -> float:
    ret = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * math.sqrt(abs(x))
    ret += (20.0 * math.sin(6.0 * x * math.pi) + 20.0 * math.sin(2.0 * x * math.pi)) * 2.0 / 3.0
    ret += (20.0 * math.sin(x * math.pi) + 40.0 * math.sin(x / 3.0 * math.pi)) * 2.0 / 3.0
    ret += (150.0 * math.sin(x / 12.0 * math.pi) + 300.0 * math.sin(x / 30.0 * math.pi)) * 2.0 / 3.0
    return ret


def _gcj_delta(lat: float, lon: float) -> Tuple[float, float]:
    d_lat = _transform_lat(lon - 105.0, lat - 35.0)
    d_lon = _transform_lon(lon - 105.0, lat - 35.0)
    rad_lat = lat / 180.0 * math.pi
    magic = math.sin(rad_lat)
    magic = 1.0 - _GCJ_EE * magic * magic
    sqrt_magic = math.sqrt(magic)
    d_lat = (d_lat * 180.0) / ((_GCJ_A * (1.0 - _GCJ_EE)) / (magic * sqrt_magic) * math.pi)
    d_lon = (d_lon * 180.0) / (_GCJ_A / sqrt_magic * math.cos(rad_lat) * math.pi)
    return d_lat, d_lon


def gcj02_to_wgs84(gcj_lat: float, gcj_lon: float) -> Tuple[float, float]:
    """Iteratively invert GCJ-02 to WGS-84 (< 1 cm error)."""
    if _out_of_china(gcj_lat, gcj_lon):
        return gcj_lat, gcj_lon
    wgs_lat, wgs_lon = gcj_lat, gcj_lon
    for _ in range(6):
        d_lat, d_lon = _gcj_delta(wgs_lat, wgs_lon)
        wgs_lat = gcj_lat - d_lat
        wgs_lon = gcj_lon - d_lon
    return wgs_lat, wgs_lon


def _semicircles_to_deg(semicircles: int) -> float:
    return semicircles * 180.0 / (1 << 31)


def _deg_to_semicircles(deg: float, limit: float) -> Optional[int]:
    if deg >= limit or deg <= -limit:
        return None
    return int(deg * (1 << 31) / 180.0)


@dataclass
class _FieldDef:
    num: int
    size: int
    base_type: int
    offset: int

    def is_sint32(self) -> bool:
        return self.size == 4 and (
            self.base_type == _BASE_SINT32 or (self.base_type & 0x1F) == _BASE_SINT32_INDEX
        )


@dataclass
class _MessageDef:
    global_msg_num: int
    endian: str  # "<" or ">"
    fields: Dict[int, _FieldDef]
    data_size: int


def is_valid_fit_bytes(data: bytes) -> bool:
    """Quick header check to confirm raw bytes represent a FIT file."""
    if len(data) < _FIT_HEADER_NO_CRC + _FIT_CRC_SIZE:
        return False
    header_size = data[0]
    if header_size not in (_FIT_HEADER_NO_CRC, _FIT_HEADER_CRC):
        return False
    return data[8:12] == _FIT_DATA_TYPE


def convert_fit_gcj02_to_wgs84(raw: bytes) -> Tuple[bytes, bool]:
    """Convert GCJ-02 GPS coordinates inside FIT bytes to WGS-84 in memory.

    Returns (result_bytes, changed).
    """
    buf = bytearray(raw)
    if len(buf) < _FIT_HEADER_NO_CRC + _FIT_CRC_SIZE:
        raise ValueError("FIT 文件过短，格式无效")

    header_size = buf[0]
    if header_size not in (_FIT_HEADER_NO_CRC, _FIT_HEADER_CRC):
        raise ValueError(f"不支持的 FIT 文件头长度: {header_size}")
    if bytes(buf[8:12]) != _FIT_DATA_TYPE:
        raise ValueError("文件头标识不是 .FIT")

    data_size = struct.unpack_from("<I", buf, 4)[0]
    data_start = header_size
    data_end = data_start + data_size
    crc_offset = data_end
    if crc_offset + _FIT_CRC_SIZE > len(buf):
        raise ValueError("FIT 文件数据区长度超出文件实际大小")

    definitions: List[Optional[_MessageDef]] = [None] * 16
    changed = False
    pos = data_start

    while pos < data_end:
        record_header = buf[pos]
        pos += 1

        if record_header & _COMPRESSED_HEADER_MASK:
            local_msg_num = (record_header & _COMPRESSED_LOCAL_MSG_MASK) >> 5
            defn = definitions[local_msg_num]
            if defn is None:
                raise ValueError(f"FIT 解码错误：缺少局部消息定义 {local_msg_num}")
            if pos + defn.data_size > data_end:
                raise ValueError("FIT 解码错误：压缩数据消息越界")
            if _patch_message(buf, pos, defn):
                changed = True
            pos += defn.data_size

        elif record_header & _DEFINITION_MASK:
            local_msg_num = record_header & _LOCAL_MSG_MASK
            has_dev_data = bool(record_header & _DEV_DATA_MASK)
            if pos + 5 > data_end:
                raise ValueError("FIT 解码错误：定义消息头越界")
            arch = buf[pos + 1]
            endian = ">" if arch == 1 else "<"
            global_msg_num = struct.unpack_from(endian + "H", buf, pos + 2)[0]
            num_fields = buf[pos + 4]
            pos += 5

            if pos + num_fields * 3 > data_end:
                raise ValueError("FIT 解码错误：字段定义越界")
            fields: Dict[int, _FieldDef] = {}
            offset = 0
            for _ in range(num_fields):
                f_num = buf[pos]
                f_size = buf[pos + 1]
                f_base = buf[pos + 2]
                fields[f_num] = _FieldDef(f_num, f_size, f_base, offset)
                offset += f_size
                pos += 3

            if has_dev_data:
                if pos >= data_end:
                    raise ValueError("FIT 解码错误：开发者字段计数越界")
                num_dev = buf[pos]
                pos += 1
                if pos + num_dev * 3 > data_end:
                    raise ValueError("FIT 解码错误：开发者字段定义越界")
                for _ in range(num_dev):
                    dev_size = buf[pos + 1]
                    offset += dev_size
                    pos += 3

            definitions[local_msg_num] = _MessageDef(
                global_msg_num=global_msg_num,
                endian=endian,
                fields=fields,
                data_size=offset,
            )

        else:
            local_msg_num = record_header & _LOCAL_MSG_MASK
            defn = definitions[local_msg_num]
            if defn is None:
                raise ValueError(f"FIT 解码错误：缺少局部消息定义 {local_msg_num}")
            if pos + defn.data_size > data_end:
                raise ValueError("FIT 解码错误：数据消息越界")
            if _patch_message(buf, pos, defn):
                changed = True
            pos += defn.data_size

    if not changed:
        return raw, False

    # Recompute trailing 16-bit CRC (covers bytes 0..data_end for standard FIT files)
    crc_start = 0
    if header_size == _FIT_HEADER_CRC:
        header_crc = struct.unpack_from("<H", buf, 12)[0]
        if header_crc != 0:
            # When header has its own non-zero CRC, file CRC covers only data section or full file.
            # Standard Garmin FIT SDK computes file CRC over bytes 0..data_end when header CRC is 0,
            # and over bytes data_start..data_end when header CRC is non-zero (actually FIT SDK
            # accepts both, and recalculating over bytes 0..data_end after header_crc match works;
            # specifically CRC of (header + header_crc) is 0 so crc(0..data_end) == crc(data_start..data_end)!).
            crc_start = 0
    new_crc = fit_crc16(memoryview(buf)[crc_start:crc_offset])
    struct.pack_into("<H", buf, crc_offset, new_crc)
    return bytes(buf), True


def _patch_message(buf: bytearray, msg_start: int, defn: _MessageDef) -> bool:
    pairs = _COORDINATE_PAIRS.get(defn.global_msg_num)
    if not pairs:
        return False

    fmt = defn.endian + "i"
    changed = False
    for lat_num, lon_num in pairs:
        lat_f = defn.fields.get(lat_num)
        lon_f = defn.fields.get(lon_num)
        if not lat_f or not lon_f:
            continue
        if not lat_f.is_sint32() or not lon_f.is_sint32():
            continue

        lat_pos = msg_start + lat_f.offset
        lon_pos = msg_start + lon_f.offset
        lat_semi = struct.unpack_from(fmt, buf, lat_pos)[0]
        lon_semi = struct.unpack_from(fmt, buf, lon_pos)[0]
        if lat_semi == _SINT32_INVALID or lon_semi == _SINT32_INVALID:
            continue

        new_lat, new_lon = gcj02_to_wgs84(
            _semicircles_to_deg(lat_semi),
            _semicircles_to_deg(lon_semi),
        )
        new_lat_semi = _deg_to_semicircles(new_lat, 90.0)
        new_lon_semi = _deg_to_semicircles(new_lon, 180.0)
        if new_lat_semi is None or new_lon_semi is None:
            continue
        if new_lat_semi == lat_semi and new_lon_semi == lon_semi:
            continue

        struct.pack_into(fmt, buf, lat_pos, new_lat_semi)
        struct.pack_into(fmt, buf, lon_pos, new_lon_semi)
        changed = True

    return changed
