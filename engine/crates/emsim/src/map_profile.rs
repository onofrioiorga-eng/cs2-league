//! Professional Mirage has its own opening library. These profiles describe the
//! other six competitive maps using Cologne Major and CAC 2026 round manifests.
#[derive(Clone, Copy, Debug)]
pub struct MapProfile {
    pub first_contact_q25: f64,
    pub first_contact_median: f64,
    pub plant_median: f64,
    pub plant_a_share: f64,
}

pub fn profile(map: &str) -> Option<MapProfile> {
    let (first_contact_q25, first_contact_median, plant_median, a, b) = match map {
        "ancient" => (15.88, 23.84, 66.95, 222, 215),
        "anubis" => (20.61, 34.85, 79.22, 105, 132),
        "dust" => (18.23, 35.22, 81.52, 271, 221),
        "inferno" => (21.55, 36.98, 80.94, 239, 264),
        "nuke" => (17.88, 29.82, 73.86, 225, 210),
        "overpass" => (20.89, 33.58, 87.40, 110, 112),
        _ => return None,
    };
    Some(MapProfile {
        first_contact_q25,
        first_contact_median,
        plant_median,
        plant_a_share: f64::from(a) / f64::from(a + b),
    })
}
