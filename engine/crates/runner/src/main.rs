#[path="../../coach/src/observation.rs"]
mod observation;
#[path="../../coach/src/smart_coach.rs"]
mod smart_coach;

#[cfg(feature = "stats")]
mod stats;
#[cfg(feature = "stats")]
#[global_allocator]
static GLOBAL: stats::Counting = stats::Counting;
#[cfg(all(feature = "mimalloc", not(feature = "stats")))]
#[global_allocator]
static GLOBAL: mimalloc::MiMalloc = mimalloc::MiMalloc;

use anyhow::{bail, Context, Result};
use serde_json::{json, Value};
use std::io;

/// One request of the plugin's seven_map_coach._run (unchanged logic of the shipped runner).
fn answer(mut request: Value) -> Result<Value> {
    Ok(match request["operation"].as_str() {
        Some("decide") => {
            let team = request["team"].as_u64().filter(|&t| t < 2).context("team")? as usize;
            let view = observation::pre_round_view(&request["state"], team);
            let mut memory = request["memory"].take();
            let decision = smart_coach::decide(&mut memory, &view)?;
            json!({"decision": decision, "memory": memory})
        }
        Some("play") => {
            let mut state = request["state"].take();
            let mut memories = request["memories"].take();
            let report = emsim::api::play_round(&mut state, &request["orders"], true)?;
            let map = state["map"].as_str().context("map")?;
            let seed = state["seed"].as_str().context("seed")?;
            for (team, memory) in memories.as_array_mut().context("memories")?.iter_mut().enumerate() {
                if !memory.is_null() {
                    smart_coach::observe(memory, &observation::observe_round(&report, team, map, seed))?;
                }
            }
            json!({"state":state, "report":report, "memories":memories})
        }
        _ => bail!("unknown operation")
    })
}

fn main() -> Result<()> {
    if std::env::args().nth(1).as_deref() == Some("--serve") {
        // league-core: one long-lived runner (map data loaded once).  One request per line, one answer per
        // line; a failing request answers {"error": ...} and the runner keeps serving.
        use std::io::{BufRead, Write};
        let stdout = io::stdout();
        #[cfg(feature = "stats")]
        let mut sf = std::env::var("EMSIM_STATS").ok().map(|p| std::fs::OpenOptions::new().create(true).append(true).open(p).expect("EMSIM_STATS"));
        #[cfg(feature = "stats")]
        let every: u64 = std::env::var("EMSIM_STATS_EVERY").ok().and_then(|v| v.parse().ok()).unwrap_or(50);
        #[cfg(feature = "stats")]
        let mut nreq: u64 = 0;
        for line in io::stdin().lock().lines() {
            let line = line?;
            #[cfg(feature = "stats")]
            let (t0, op) = (std::time::Instant::now(), line.find("\"operation\": \"").or(line.find("\"operation\":\"")).map(|i| line[i + 13..].trim_start_matches([':', ' ', '"']).chars().take_while(|c| c.is_alphabetic()).collect::<String>()).unwrap_or_default());
            let out = serde_json::from_str::<Value>(&line).map_err(anyhow::Error::from).and_then(answer);
            #[cfg(feature = "stats")]
            let bytes_in = line.len();
            #[cfg(feature = "stats")]
            drop(line);
            let mut buf = Vec::new();
            match out {
                Ok(v) => serde_json::to_writer(&mut buf, &v)?,
                Err(e) => serde_json::to_writer(&mut buf, &json!({"error": format!("{e:#}")}))?,
            }
            buf.push(b'\n');
            let mut lock = stdout.lock();
            lock.write_all(&buf)?;
            lock.flush()?;
            drop(lock);
            #[cfg(feature = "stats")]
            if let Some(f) = sf.as_mut() {
                nreq += 1;
                let us = t0.elapsed().as_micros();
                let olen = buf.len();
                drop(buf);
                let full = nreq % every == 0 || nreq == 1;
                let _ = writeln!(f, "{}", stats::sample(nreq, &op, us, bytes_in, olen, full));
            }
        }
        return Ok(());
    }
    let request: Value = serde_json::from_reader(io::stdin().lock())?;
    let answer = answer(request)?;
    serde_json::to_writer(io::stdout().lock(), &answer)?;
    Ok(())
}
