//! CPython semantics needed for bit-identical output.
//!
//! `round_n` comes from the earlier Rust port (cs-manager-rs `crates/emsim/src/py.rs`, vector-tested
//! against CPython there).  `Num` models a Python int-or-float with Python's mixed arithmetic, so sums
//! of JSON numbers keep the type (and the exact float bits) Python would produce.
use rusqlite::types::ValueRef;
use serde_json::{Number, Value};

/// Python `round(x, n)` for floats, n >= 0 (correctly rounded, ties to even on the exact binary value).
pub fn round_n(x: f64, n: usize) -> f64 {
    if !x.is_finite() || n > 22 {
        return x;
    }
    let r: f64 = format!("{:.*}", n, x).parse().unwrap();
    if r == 0.0 {
        return 0.0f64.copysign(x); // CPython keeps the sign of zero
    }
    r
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Num {
    Int(i64),
    Float(f64),
}

impl Num {
    pub fn from_json(v: &Value) -> Option<Num> {
        match v {
            Value::Number(n) if n.is_i64() => n.as_i64().map(Num::Int),
            Value::Number(n) => n.as_f64().map(Num::Float),
            Value::Bool(b) => Some(Num::Int(*b as i64)),
            _ => None,
        }
    }
    pub fn f64(self) -> f64 {
        match self {
            Num::Int(i) => i as f64,
            Num::Float(f) => f,
        }
    }
    /// Python `a + b`.
    pub fn add(self, o: Num) -> Num {
        match (self, o) {
            (Num::Int(a), Num::Int(b)) => Num::Int(a.checked_add(b).expect("integer overflow")),
            (a, b) => Num::Float(a.f64() + b.f64()),
        }
    }
    pub fn is_zero(self) -> bool {
        self.f64() == 0.0
    }
    pub fn json(self) -> Value {
        match self {
            Num::Int(i) => Value::from(i),
            Num::Float(f) => float(f),
        }
    }
}

pub fn float(f: f64) -> Value {
    Number::from_f64(f).map(Value::Number).unwrap_or(Value::Null)
}

/// A SQLite value as the Python sqlite3 module returns it, in JSON form.
pub fn sql(v: ValueRef<'_>) -> Value {
    match v {
        ValueRef::Null => Value::Null,
        ValueRef::Integer(i) => Value::from(i),
        ValueRef::Real(f) => float(f),
        ValueRef::Text(t) => Value::String(String::from_utf8_lossy(t).into_owned()),
        ValueRef::Blob(_) => Value::Null,
    }
}

/// Python truthiness of a JSON value.
pub fn truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64().map_or(false, |f| f != 0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

/// `str(float)` for the clock values used in dump keys (plain notation, at least one decimal).
pub fn float_str(f: f64) -> String {
    if f.fract() == 0.0 && f.abs() < 1e16 {
        format!("{:.1}", f)
    } else {
        format!("{}", f)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn rounding_matches_cpython() {
        assert_eq!(round_n(0.125, 2), 0.12);
        assert_eq!(round_n(2.675, 2), 2.67);
        assert_eq!(round_n(1.05, 1), 1.1); // 1.05 is 1.0500000000000000444
        assert_eq!(round_n(-0.0001, 2).to_bits(), (-0.0f64).to_bits());
    }
    #[test]
    fn mixed_sum_keeps_python_types() {
        assert_eq!(Num::Int(2).add(Num::Int(3)), Num::Int(5));
        assert_eq!(Num::Int(2).add(Num::Float(0.5)), Num::Float(2.5));
    }
}
