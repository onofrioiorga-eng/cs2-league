//! Differential test against CPython (tools/gen_pyrand_vectors.py -> tools/vectors/pyrand_vectors.json).
use pyrand::Random;
use serde_json::Value;

fn hex_words(h: &str) -> Vec<u32> {
    let h = h.trim_start_matches("0x");
    let mut words = Vec::new();
    let bytes = h.as_bytes();
    let mut end = bytes.len();
    while end > 0 {
        let start = end.saturating_sub(8);
        words.push(u32::from_str_radix(std::str::from_utf8(&bytes[start..end]).unwrap(), 16).unwrap());
        end = start;
    }
    words
}

fn words_hex(w: &[u32]) -> String {
    let mut n = w.len();
    while n > 0 && w[n - 1] == 0 {
        n -= 1;
    }
    if n == 0 {
        return "0x0".into();
    }
    let mut s = format!("0x{:x}", w[n - 1]);
    for x in w[..n - 1].iter().rev() {
        s.push_str(&format!("{:08x}", x));
    }
    s
}

fn hex_bytes(h: &str) -> Vec<u8> {
    (0..h.len() / 2).map(|i| u8::from_str_radix(&h[2 * i..2 * i + 2], 16).unwrap()).collect()
}

fn f(v: &Value) -> f64 {
    v.as_f64().unwrap()
}
fn i(v: &Value) -> i64 {
    v.as_i64().unwrap()
}
fn fl(v: &Value) -> Vec<f64> {
    v.as_array().unwrap().iter().map(f).collect()
}
fn il(v: &Value) -> Vec<i64> {
    v.as_array().unwrap().iter().map(i).collect()
}
fn bits_eq(a: &[f64], b: &[f64], what: &str) {
    assert_eq!(a.len(), b.len(), "{what}: length");
    for (k, (x, y)) in a.iter().zip(b).enumerate() {
        assert_eq!(x.to_bits(), y.to_bits(), "{what}[{k}]: {x} != {y}");
    }
}

#[test]
fn cpython_vectors() {
    let path = concat!(env!("CARGO_MANIFEST_DIR"), "/../../tools/vectors/pyrand_vectors.json");
    let txt = std::fs::read_to_string(path).expect("run tools/gen_pyrand_vectors.py");
    let v: Value = serde_json::from_str(&txt).unwrap();
    let cases = v["cases"].as_array().unwrap();
    assert!(cases.len() >= 30);
    for c in cases {
        let mk = || -> Random {
            match c["kind"].as_str().unwrap() {
                "int" => Random::from_words(&hex_words(c["hex"].as_str().unwrap())),
                "str" => Random::from_str_seed(c["s"].as_str().unwrap()),
                "bytes" => Random::from_bytes_seed(&hex_bytes(c["hex"].as_str().unwrap())),
                k => panic!("{k}"),
            }
        };
        let tag = format!("{} {}", c["kind"], c.get("hex").or(c.get("s")).unwrap());
        let o = &c["out"];

        let mut r = mk();
        let got: Vec<f64> = (0..1500).map(|_| r.random()).collect();
        bits_eq(&got, &fl(&o["random"]), &format!("{tag} random"));

        let mut r = mk();
        for e in o["getrandbits"].as_array().unwrap() {
            let k = e[0].as_u64().unwrap() as u32;
            assert_eq!(words_hex(&r.getrandbits_words(k)), e[1].as_str().unwrap(), "{tag} getrandbits({k})");
        }

        let mut r = mk();
        for e in o["randbelow"].as_array().unwrap() {
            let n: u64 = e[0].as_str().unwrap().parse().unwrap();
            let exp: Vec<u64> = e[1].as_array().unwrap().iter().map(|x| x.as_u64().unwrap()).collect();
            let got: Vec<u64> = (0..exp.len()).map(|_| r.randbelow(n)).collect();
            assert_eq!(got, exp, "{tag} randbelow({n})");
        }

        let mut r = mk();
        for e in o["randrange"].as_array().unwrap() {
            let exp = il(&e[3]);
            let got: Vec<i64> = if e[0].is_null() {
                (0..exp.len()).map(|_| r.randrange1(i(&e[1]))).collect()
            } else {
                (0..exp.len()).map(|_| r.randrange(i(&e[0]), i(&e[1]), i(&e[2]))).collect()
            };
            assert_eq!(got, exp, "{tag} randrange {e:?}");
        }

        let mut r = mk();
        for e in o["randint"].as_array().unwrap() {
            let exp = il(&e[2]);
            let got: Vec<i64> = (0..exp.len()).map(|_| r.randint(i(&e[0]), i(&e[1]))).collect();
            assert_eq!(got, exp, "{tag} randint");
        }

        let mut r = mk();
        for e in o["choice"].as_array().unwrap() {
            let n = e[0].as_u64().unwrap() as usize;
            let pop: Vec<i64> = (0..n as i64).collect();
            let exp = il(&e[1]);
            let got: Vec<i64> = (0..exp.len()).map(|_| *r.choice(&pop)).collect();
            assert_eq!(got, exp, "{tag} choice({n})");
        }

        let mut r = mk();
        for e in o["shuffle"].as_array().unwrap() {
            let n = e[0].as_u64().unwrap() as i64;
            let mut x: Vec<i64> = (0..n).collect();
            r.shuffle(&mut x);
            assert_eq!(x, il(&e[1]), "{tag} shuffle({n})");
        }

        let mut r = mk();
        for e in o["sample"].as_array().unwrap() {
            let (n, k) = (e[0].as_u64().unwrap() as usize, e[1].as_u64().unwrap() as usize);
            let pop: Vec<i64> = (0..n as i64).collect();
            assert_eq!(r.sample(&pop, k), il(&e[2]), "{tag} sample({n}, {k})");
        }

        let mut r = mk();
        for e in o["choices"].as_array().unwrap() {
            let n = e["n"].as_u64().unwrap() as usize;
            let k = e["k"].as_u64().unwrap() as usize;
            let exp: Vec<usize> = e["out"].as_array().unwrap().iter().map(|x| x.as_u64().unwrap() as usize).collect();
            let got = if let Some(w) = e.get("weights") {
                r.choices_weighted_indices(&fl(w), k)
            } else if let Some(cw) = e.get("cum") {
                r.choices_cum_indices(&fl(cw), k)
            } else {
                r.choices_indices(n, k)
            };
            assert_eq!(got, exp, "{tag} choices {e}");
        }

        let mut r = mk();
        for e in o["uniform"].as_array().unwrap() {
            let exp = fl(&e[2]);
            let got: Vec<f64> = (0..exp.len()).map(|_| r.uniform(f(&e[0]), f(&e[1]))).collect();
            bits_eq(&got, &exp, &format!("{tag} uniform"));
        }

        for (name, m) in [("gauss", 0), ("normalvariate", 1), ("gammavariate", 2), ("betavariate", 3)] {
            let mut r = mk();
            for e in o[name].as_array().unwrap() {
                let exp = fl(&e[2]);
                let (a, b) = (f(&e[0]), f(&e[1]));
                let got: Vec<f64> = (0..exp.len())
                    .map(|_| match m {
                        0 => r.gauss(a, b),
                        1 => r.normalvariate(a, b),
                        2 => r.gammavariate(a, b),
                        _ => r.betavariate(a, b),
                    })
                    .collect();
                bits_eq(&got, &exp, &format!("{tag} {name}({a}, {b})"));
            }
        }

        let mut r = mk();
        let ab = ["A", "B"];
        let xyz = ["x", "y", "z"];
        for (k, e) in o["mix"].as_array().unwrap().iter().enumerate() {
            match k % 7 {
                0 => assert_eq!(r.gauss(0.0, 1.0).to_bits(), f(e).to_bits(), "{tag} mix {k}"),
                1 => assert_eq!(r.random().to_bits(), f(e).to_bits(), "{tag} mix {k}"),
                2 => assert_eq!(*r.choice(&ab), e.as_str().unwrap(), "{tag} mix {k}"),
                3 => assert_eq!(r.betavariate(1.0 + (k % 5) as f64, 2.5).to_bits(), f(e).to_bits(), "{tag} mix {k}"),
                4 => assert_eq!(r.randrange1(2), i(e), "{tag} mix {k}"),
                5 => assert_eq!(r.choices_weighted(&xyz, &[7.0, 2.0, 0.25], 1)[0], e.as_str().unwrap(), "{tag} mix {k}"),
                _ => assert_eq!(r.gauss(5.0, 2.0).to_bits(), f(e).to_bits(), "{tag} mix {k}"),
            }
        }
    }
}
