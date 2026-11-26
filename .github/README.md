# cs2-league

`league-core` is a Rust service that runs the scheduling and transaction layer of a
Counter-Strike league manager game played through a QQ bot.

- **Single writer.** One process owns the SQLite write connection and opens every
  write transaction.
- **Match and tournament loops.** Advances matches every second and tournaments on a
  timer, pauses when the bot is down, and shifts deadlines by the downtime on restart.
- **Python workers.** Game rules and settlement run in Python worker processes; every
  SQL statement is executed by `league-core` inside its own transaction.
- **HTTP.** Read endpoints with gzip, cached responses while the database is locked,
  and a channel that dispatches web requests to the workers.

## Build

```
cd league-core
cargo build --release
```

This repository currently contains the Rust service only. The game plugin, the
simulation engine and the deployment scripts are not included.
