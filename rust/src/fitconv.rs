//! Pure-Rust in-memory FIT coordinate converter (GCJ-02 -> WGS-84) + CRC-16.

use std::collections::HashMap;
use std::f64::consts::PI;

const GCJ_A: f64 = 6378245.0;
const GCJ_EE: f64 = 0.00669342162296594323;

const FIT_HEADER_NO_CRC: usize = 12;
const FIT_HEADER_CRC: usize = 14;
const FIT_CRC_SIZE: usize = 2;

const COMPRESSED_HEADER_MASK: u8 = 0x80;
const COMPRESSED_LOCAL_MSG_MASK: u8 = 0x60;
const DEFINITION_MASK: u8 = 0x40;
const DEV_DATA_MASK: u8 = 0x20;
const LOCAL_MSG_MASK: u8 = 0x0F;

const BASE_SINT32: u8 = 0x85;
const BASE_SINT32_INDEX: u8 = 0x05;
const SINT32_INVALID: i32 = 0x7FFF_FFFF;

const MSG_SESSION: u16 = 18;
const MSG_LAP: u16 = 19;
const MSG_RECORD: u16 = 20;

const FIT_CRC_TABLE: [u16; 16] = [
    0x0000, 0xCC01, 0xD801, 0x1400, 0xF001, 0x3C00, 0x2800, 0xE401,
    0xA001, 0x6C00, 0x7800, 0xB401, 0x5000, 0x9C01, 0x8801, 0x4400,
];

pub fn fit_crc16(data: &[u8]) -> u16 {
    let mut crc: u16 = 0;
    for &byte in data {
        let tmp = FIT_CRC_TABLE[(crc & 0x0F) as usize];
        crc = (crc >> 4) & 0x0FFF;
        crc = crc ^ tmp ^ FIT_CRC_TABLE[(byte & 0x0F) as usize];

        let tmp = FIT_CRC_TABLE[(crc & 0x0F) as usize];
        crc = (crc >> 4) & 0x0FFF;
        crc = crc ^ tmp ^ FIT_CRC_TABLE[((byte >> 4) & 0x0F) as usize];
    }
    crc
}

pub fn is_valid_fit_bytes(data: &[u8]) -> bool {
    if data.len() < FIT_HEADER_NO_CRC + FIT_CRC_SIZE {
        return false;
    }
    let header_size = data[0] as usize;
    if header_size != FIT_HEADER_NO_CRC && header_size != FIT_HEADER_CRC {
        return false;
    }
    &data[8..12] == b".FIT"
}

fn out_of_china(lat: f64, lon: f64) -> bool {
    !(72.004..=137.8347).contains(&lon) || !(0.8293..=55.8271).contains(&lat)
}

fn transform_lat(x: f64, y: f64) -> f64 {
    let mut ret = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * x.abs().sqrt();
    ret += (20.0 * (6.0 * x * PI).sin() + 20.0 * (2.0 * x * PI).sin()) * 2.0 / 3.0;
    ret += (20.0 * (y * PI).sin() + 40.0 * (y / 3.0 * PI).sin()) * 2.0 / 3.0;
    ret += (160.0 * (y / 12.0 * PI).sin() + 320.0 * (y * PI / 30.0).sin()) * 2.0 / 3.0;
    ret
}

fn transform_lon(x: f64, y: f64) -> f64 {
    let mut ret = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * x.abs().sqrt();
    ret += (20.0 * (6.0 * x * PI).sin() + 20.0 * (2.0 * x * PI).sin()) * 2.0 / 3.0;
    ret += (20.0 * (x * PI).sin() + 40.0 * (x / 3.0 * PI).sin()) * 2.0 / 3.0;
    ret += (150.0 * (x / 12.0 * PI).sin() + 300.0 * (x / 30.0 * PI).sin()) * 2.0 / 3.0;
    ret
}

fn gcj_delta(lat: f64, lon: f64) -> (f64, f64) {
    let d_lat = transform_lat(lon - 105.0, lat - 35.0);
    let d_lon = transform_lon(lon - 105.0, lat - 35.0);
    let rad_lat = lat / 180.0 * PI;
    let mut magic = rad_lat.sin();
    magic = 1.0 - GCJ_EE * magic * magic;
    let sqrt_magic = magic.sqrt();
    let d_lat = (d_lat * 180.0) / ((GCJ_A * (1.0 - GCJ_EE)) / (magic * sqrt_magic) * PI);
    let d_lon = (d_lon * 180.0) / (GCJ_A / sqrt_magic * rad_lat.cos() * PI);
    (d_lat, d_lon)
}

pub fn gcj02_to_wgs84(gcj_lat: f64, gcj_lon: f64) -> (f64, f64) {
    if out_of_china(gcj_lat, gcj_lon) {
        return (gcj_lat, gcj_lon);
    }
    let (mut wgs_lat, mut wgs_lon) = (gcj_lat, gcj_lon);
    for _ in 0..6 {
        let (d_lat, d_lon) = gcj_delta(wgs_lat, wgs_lon);
        wgs_lat = gcj_lat - d_lat;
        wgs_lon = gcj_lon - d_lon;
    }
    (wgs_lat, wgs_lon)
}

fn semicircles_to_deg(semi: i32) -> f64 {
    (semi as f64) * 180.0 / ((1_u64 << 31) as f64)
}

fn deg_to_semicircles(deg: f64, limit: f64) -> Option<i32> {
    if deg >= limit || deg <= -limit {
        return None;
    }
    Some((deg * ((1_u64 << 31) as f64) / 180.0) as i32)
}

#[derive(Clone, Copy)]
struct FieldDef {
    size: u8,
    base_type: u8,
    offset: usize,
}

impl FieldDef {
    fn is_sint32(self) -> bool {
        self.size == 4 && (self.base_type == BASE_SINT32 || (self.base_type & 0x1F) == BASE_SINT32_INDEX)
    }
}

struct MessageDef {
    global_msg_num: u16,
    big_endian: bool,
    fields: HashMap<u8, FieldDef>,
    data_size: usize,
}

fn coord_pairs(msg_num: u16) -> &'static [(u8, u8)] {
    match msg_num {
        MSG_RECORD => &[(0, 1)],
        MSG_LAP => &[(3, 4), (5, 6)],
        MSG_SESSION => &[(3, 4), (29, 30), (31, 32), (38, 39)],
        _ => &[],
    }
}

pub fn convert_fit_gcj02_to_wgs84(raw: &[u8]) -> Result<(Vec<u8>, bool), String> {
    if raw.len() < FIT_HEADER_NO_CRC + FIT_CRC_SIZE {
        return Err("FIT 文件过短，格式无效".into());
    }
    let header_size = raw[0] as usize;
    if header_size != FIT_HEADER_NO_CRC && header_size != FIT_HEADER_CRC {
        return Err(format!("不支持的 FIT 文件头长度: {header_size}"));
    }
    if &raw[8..12] != b".FIT" {
        return Err("文件头标识不是 .FIT".into());
    }

    let data_size = u32::from_le_bytes([raw[4], raw[5], raw[6], raw[7]]) as usize;
    let data_start = header_size;
    let data_end = data_start + data_size;
    let crc_offset = data_end;
    if crc_offset + FIT_CRC_SIZE > raw.len() {
        return Err("FIT 文件数据区长度超出文件实际大小".into());
    }

    let mut buf = raw.to_vec();
    let mut defs: Vec<Option<MessageDef>> = (0..16).map(|_| None).collect();
    let mut changed = false;
    let mut pos = data_start;

    while pos < data_end {
        let header = buf[pos];
        pos += 1;

        if (header & COMPRESSED_HEADER_MASK) != 0 {
            let local = ((header & COMPRESSED_LOCAL_MSG_MASK) >> 5) as usize;
            let def = defs[local]
                .as_ref()
                .ok_or_else(|| format!("FIT 解码错误：缺少局部消息定义 {local}"))?;
            if pos + def.data_size > data_end {
                return Err("FIT 解码错误：压缩数据消息越界".into());
            }
            if patch_message(&mut buf, pos, def) {
                changed = true;
            }
            pos += def.data_size;
        } else if (header & DEFINITION_MASK) != 0 {
            let local = (header & LOCAL_MSG_MASK) as usize;
            let has_dev = (header & DEV_DATA_MASK) != 0;
            if pos + 5 > data_end {
                return Err("FIT 解码错误：定义消息头越界".into());
            }
            let big_endian = buf[pos + 1] == 1;
            let global_msg_num = if big_endian {
                u16::from_be_bytes([buf[pos + 2], buf[pos + 3]])
            } else {
                u16::from_le_bytes([buf[pos + 2], buf[pos + 3]])
            };
            let num_fields = buf[pos + 4] as usize;
            pos += 5;

            if pos + num_fields * 3 > data_end {
                return Err("FIT 解码错误：字段定义越界".into());
            }
            let mut fields = HashMap::with_capacity(num_fields);
            let mut offset = 0usize;
            for _ in 0..num_fields {
                let f_num = buf[pos];
                let f_size = buf[pos + 1];
                let f_base = buf[pos + 2];
                fields.insert(
                    f_num,
                    FieldDef {
                        size: f_size,
                        base_type: f_base,
                        offset,
                    },
                );
                offset += f_size as usize;
                pos += 3;
            }

            if has_dev {
                if pos >= data_end {
                    return Err("FIT 解码错误：开发者字段计数越界".into());
                }
                let num_dev = buf[pos] as usize;
                pos += 1;
                if pos + num_dev * 3 > data_end {
                    return Err("FIT 解码错误：开发者字段定义越界".into());
                }
                for _ in 0..num_dev {
                    offset += buf[pos + 1] as usize;
                    pos += 3;
                }
            }

            defs[local] = Some(MessageDef {
                global_msg_num,
                big_endian,
                fields,
                data_size: offset,
            });
        } else {
            let local = (header & LOCAL_MSG_MASK) as usize;
            let def = defs[local]
                .as_ref()
                .ok_or_else(|| format!("FIT 解码错误：缺少局部消息定义 {local}"))?;
            if pos + def.data_size > data_end {
                return Err("FIT 解码错误：数据消息越界".into());
            }
            if patch_message(&mut buf, pos, def) {
                changed = true;
            }
            pos += def.data_size;
        }
    }

    if !changed {
        return Ok((raw.to_vec(), false));
    }

    let new_crc = fit_crc16(&buf[0..crc_offset]);
    let crc_bytes = new_crc.to_le_bytes();
    buf[crc_offset] = crc_bytes[0];
    buf[crc_offset + 1] = crc_bytes[1];
    Ok((buf, true))
}

fn read_i32(buf: &[u8], offset: usize, big_endian: bool) -> i32 {
    let b = [buf[offset], buf[offset + 1], buf[offset + 2], buf[offset + 3]];
    if big_endian {
        i32::from_be_bytes(b)
    } else {
        i32::from_le_bytes(b)
    }
}

fn write_i32(buf: &mut [u8], offset: usize, val: i32, big_endian: bool) {
    let b = if big_endian {
        val.to_be_bytes()
    } else {
        val.to_le_bytes()
    };
    buf[offset..offset + 4].copy_from_slice(&b);
}

fn patch_message(buf: &mut [u8], msg_start: usize, def: &MessageDef) -> bool {
    let pairs = coord_pairs(def.global_msg_num);
    if pairs.is_empty() {
        return false;
    }
    let mut changed = false;
    for &(lat_num, lon_num) in pairs {
        let (Some(&lat_f), Some(&lon_f)) = (def.fields.get(&lat_num), def.fields.get(&lon_num)) else {
            continue;
        };
        if !lat_f.is_sint32() || !lon_f.is_sint32() {
            continue;
        }
        let lat_pos = msg_start + lat_f.offset;
        let lon_pos = msg_start + lon_f.offset;
        let lat_semi = read_i32(buf, lat_pos, def.big_endian);
        let lon_semi = read_i32(buf, lon_pos, def.big_endian);
        if lat_semi == SINT32_INVALID || lon_semi == SINT32_INVALID {
            continue;
        }

        let (new_lat, new_lon) = gcj02_to_wgs84(semicircles_to_deg(lat_semi), semicircles_to_deg(lon_semi));
        let (Some(nlat), Some(nlon)) = (deg_to_semicircles(new_lat, 90.0), deg_to_semicircles(new_lon, 180.0)) else {
            continue;
        };
        if nlat == lat_semi && nlon == lon_semi {
            continue;
        }
        write_i32(buf, lat_pos, nlat, def.big_endian);
        write_i32(buf, lon_pos, nlon, def.big_endian);
        changed = true;
    }
    changed
}

#[cfg(test)]
mod tests {
    use super::*;

    fn build_minimal_fit(lat_deg: f64, lon_deg: f64) -> Vec<u8> {
        let lat_semi = (lat_deg * ((1_u64 << 31) as f64) / 180.0) as i32;
        let lon_semi = (lon_deg * ((1_u64 << 31) as f64) / 180.0) as i32;
        let mut records = vec![0x40, 0x00, 0x00];
        records.extend_from_slice(&20u16.to_le_bytes());
        records.push(2);
        records.extend_from_slice(&[0, 4, 0x85, 1, 4, 0x85]);
        records.push(0x00);
        records.extend_from_slice(&lat_semi.to_le_bytes());
        records.extend_from_slice(&lon_semi.to_le_bytes());

        let mut header = vec![0u8; 14];
        header[0] = 14;
        header[1] = 0x20;
        header[2..4].copy_from_slice(&2100u16.to_le_bytes());
        header[4..8].copy_from_slice(&(records.len() as u32).to_le_bytes());
        header[8..12].copy_from_slice(b".FIT");
        let hcrc = fit_crc16(&header[..12]);
        header[12..14].copy_from_slice(&hcrc.to_le_bytes());

        let mut body = header;
        body.extend_from_slice(&records);
        let fcrc = fit_crc16(&body);
        body.extend_from_slice(&fcrc.to_le_bytes());
        body
    }

    #[test]
    fn converts_china_coords_and_recomputes_crc() {
        let raw = build_minimal_fit(39.9087, 116.3975);
        assert!(is_valid_fit_bytes(&raw));
        let (conv, changed) = convert_fit_gcj02_to_wgs84(&raw).unwrap();
        assert!(changed);
        assert_eq!(conv.len(), raw.len());
        let expected_crc = fit_crc16(&conv[..conv.len() - 2]);
        let actual_crc = u16::from_le_bytes([conv[conv.len() - 2], conv[conv.len() - 1]]);
        assert_eq!(actual_crc, expected_crc);

        let us = build_minimal_fit(37.7749, -122.4194);
        let (same, changed_us) = convert_fit_gcj02_to_wgs84(&us).unwrap();
        assert!(!changed_us);
        assert_eq!(same, us);
    }
}
