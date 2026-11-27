# cs2-league

A Counter-Strike league manager game played through a QQ bot, and the Rust service
that runs its scheduling and transaction layer.

## Layout

| Path | What it is |
|---|---|
| `league-core/` | Rust service: the single database writer. Match and tournament loops, HTTP for the web pages, QQ command channel, background jobs. `league-core/worker/` holds the Python worker that loads the plugin code and executes it inside transactions opened by the service. |
| `engine/` | Rust round-simulation engine and the smart coach, built as a long-lived runner process. |
| `plugin/` | The AstrBot plugin: game rules, economy, tournaments, betting, web front end. |
| `tools/` | Replay, comparison and test drivers used during the migration. |
| `stage*/`, `deploy*/` | Notes written while the work was done. |

## Not included

Credentials, databases, player photos and other images, fonts, map data blobs and
compiled binaries are not in this repository, so the plugin does not run from a fresh
clone without supplying them. Group numbers and the public site address in `plugin/`
were replaced with placeholders.

## Build

```
cd league-core && cargo build --release
cd engine && cargo build --release
```
