//! Minimal `.npz` reader (port of `emsim/_npz.py`): C-order arrays of the dtypes the map data uses.

use anyhow::{bail, Context, Result};
use std::collections::HashMap;
use std::io::Read;
use std::path::Path;

#[derive(Clone, Debug)]
pub enum NpyData {
    F32(Vec<f32>),
    F64(Vec<f64>),
    I32(Vec<i32>),
    I64(Vec<i64>),
    U8(Vec<u8>),
    U32(Vec<u32>),
    I16(Vec<i16>),
    I8(Vec<i8>),
}

#[derive(Clone, Debug)]
pub struct NpyArray {
    pub shape: Vec<usize>,
    pub data: NpyData,
}

impl NpyArray {
    pub fn len(&self) -> usize {
        match &self.data {
            NpyData::F32(v) => v.len(),
            NpyData::F64(v) => v.len(),
            NpyData::I32(v) => v.len(),
            NpyData::I64(v) => v.len(),
            NpyData::U8(v) => v.len(),
            NpyData::U32(v) => v.len(),
            NpyData::I16(v) => v.len(),
            NpyData::I8(v) => v.len(),
        }
    }
    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }
    /// Values widened to f64 (exact for every supported dtype, like numpy `.astype(np.float64)`).
    pub fn to_f64(&self) -> Vec<f64> {
        match &self.data {
            NpyData::F32(v) => v.iter().map(|&x| x as f64).collect(),
            NpyData::F64(v) => v.clone(),
            NpyData::I32(v) => v.iter().map(|&x| x as f64).collect(),
            NpyData::I64(v) => v.iter().map(|&x| x as f64).collect(),
            NpyData::U8(v) => v.iter().map(|&x| x as f64).collect(),
            NpyData::U32(v) => v.iter().map(|&x| x as f64).collect(),
            NpyData::I16(v) => v.iter().map(|&x| x as f64).collect(),
            NpyData::I8(v) => v.iter().map(|&x| x as f64).collect(),
        }
    }
    /// Integer values widened to i64 (floats are truncated; only use on integer arrays).
    pub fn to_i64(&self) -> Vec<i64> {
        match &self.data {
            NpyData::F32(v) => v.iter().map(|&x| x as i64).collect(),
            NpyData::F64(v) => v.iter().map(|&x| x as i64).collect(),
            NpyData::I32(v) => v.iter().map(|&x| x as i64).collect(),
            NpyData::I64(v) => v.clone(),
            NpyData::U8(v) => v.iter().map(|&x| x as i64).collect(),
            NpyData::U32(v) => v.iter().map(|&x| x as i64).collect(),
            NpyData::I16(v) => v.iter().map(|&x| x as i64).collect(),
            NpyData::I8(v) => v.iter().map(|&x| x as i64).collect(),
        }
    }
    pub fn as_u8(&self) -> &[u8] {
        match &self.data {
            NpyData::U8(v) => v,
            _ => panic!("not a u8 array"),
        }
    }
    /// Scalar (0-d array) as f64.
    pub fn scalar_f64(&self) -> f64 {
        self.to_f64()[0]
    }
}

fn parse_header(h: &str) -> Result<(String, bool, Vec<usize>)> {
    // {'descr': '<f4', 'fortran_order': False, 'shape': (45705, 3, 3), }
    let get = |key: &str| -> Result<&str> {
        let k = format!("'{key}':");
        let i = h.find(&k).with_context(|| format!("npy header lacks {key}"))? + k.len();
        Ok(h[i..].trim_start())
    };
    let d = get("descr")?;
    let d = d.strip_prefix('\'').context("descr")?;
    let descr = d[..d.find('\'').context("descr end")?].to_string();
    let fo = get("fortran_order")?.starts_with("True");
    let s = get("shape")?;
    let s = &s[1..s.find(')').context("shape end")?];
    let shape = s
        .split(',')
        .map(str::trim)
        .filter(|x| !x.is_empty())
        .map(|x| x.parse::<usize>())
        .collect::<Result<Vec<_>, _>>()?;
    Ok((descr, fo, shape))
}

fn parse_npy(raw: &[u8]) -> Result<NpyArray> {
    if raw.len() < 10 || &raw[..6] != b"\x93NUMPY" {
        bail!("not an npy blob");
    }
    let (hl, off) = if raw[6] == 1 {
        (u16::from_le_bytes([raw[8], raw[9]]) as usize, 10)
    } else {
        (u32::from_le_bytes([raw[8], raw[9], raw[10], raw[11]]) as usize, 12)
    };
    let hdr = std::str::from_utf8(&raw[off..off + hl])?;
    let (descr, fortran, shape) = parse_header(hdr)?;
    if fortran {
        bail!("fortran order not supported");
    }
    let body = &raw[off + hl..];
    macro_rules! le {
        ($t:ty, $n:expr) => {
            body.chunks_exact($n).map(|c| <$t>::from_le_bytes(c.try_into().unwrap())).collect()
        };
    }
    let data = match descr.as_str() {
        "<f4" => NpyData::F32(le!(f32, 4)),
        "<f8" => NpyData::F64(le!(f64, 8)),
        "<i4" => NpyData::I32(le!(i32, 4)),
        "<i8" => NpyData::I64(le!(i64, 8)),
        "<u4" => NpyData::U32(le!(u32, 4)),
        "<i2" => NpyData::I16(le!(i16, 2)),
        "|i1" => NpyData::I8(body.iter().map(|&b| b as i8).collect()),
        "|u1" | "|b1" => NpyData::U8(body.to_vec()),
        other => bail!("dtype {other} not supported"),
    };
    Ok(NpyArray { shape, data })
}

/// Load every array of an `.npz` file, keyed by name without the `.npy` suffix.
pub fn load(path: &Path) -> Result<HashMap<String, NpyArray>> {
    let f = std::fs::File::open(path).with_context(|| format!("open {}", path.display()))?;
    let mut z = zip::ZipArchive::new(f)?;
    let mut out = HashMap::new();
    for i in 0..z.len() {
        let mut e = z.by_index(i)?;
        let name = e.name().to_string();
        let mut raw = Vec::with_capacity(e.size() as usize);
        e.read_to_end(&mut raw)?;
        if !raw.starts_with(b"\x93NUMPY") {
            continue;
        }
        let key = name.strip_suffix(".npy").unwrap_or(&name).to_string();
        out.insert(key, parse_npy(&raw).with_context(|| format!("{} in {}", name, path.display()))?);
    }
    Ok(out)
}
