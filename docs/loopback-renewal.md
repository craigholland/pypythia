# Loopback certificate renewal and recovery

The Windows supervisor checks the local certificate before each authorized
launch. It also compares UTC to the renewal deadline while the backend is
ready. The certificate lasts 14 days. With 48 hours left, the supervisor
requests a normal drain and starts a new launch. Closing the desktop and
CLI or locking the workstation leaves this check active. No scheduled task
or tray application is needed.

## What changes during renewal

The supervisor stays in charge of the same runtime and PostgreSQL cluster.
A planned drain uses the ordinary shutdown deadlines and preserves the
crash budget. The backend, workers and any configured provider get new
processes. As with a manual restart, enable GPU execution again if needed.
The provider negotiates a fresh instance, certificate and directional tokens.
The user's bearer token has a separate lifetime. Its file is unchanged by
renewal or expiry. Continue to protect the whole runtime directory.

A client may briefly report an unavailable backend. The desktop monitor
reconnects on its next successful status probe. The CLI reads the current
pin on each connection. A stale pin fails TLS and an old launch cannot
authorize a mutation. If a reply was interrupted, use **Get receipt** or
`pythia receipt NAME` first. Retry an uncommitted request with its original
name and executor. A restart does not resume unfinished computation.

## After downtime or an interruption

1. Restore the same runtime locator and provider configuration. Check
   `pythia status`. It cannot start a backend or change credentials.
2. An explicit stop takes priority. Reopening the desktop leaves a stopped
   runtime stopped. If the machine was off beyond expiry, start the existing
   PostgreSQL cluster if necessary, then use `pythia start`. The supervisor
   can renew an expired pair locally before any RPC.
3. If status reports a missing supervisor with a surviving backend, use
   `pythia stop` to drain it. For a stale state with both processes gone,
   use `pythia reset` and then `pythia start`. Reset requires both locks.
4. On a TLS preparation failure, check the Windows clock, free space,
   runtime ownership and access to the protected credentials. Preserve all
   credential files together. After repair, use `pythia reset` and
   `pythia start`. If the matching key is lost, recover a verified matching
   installation. Never bypass trust verification, copy in an unrelated
   key or reinitialize the database to repair a certificate.

## How selection survives a process interruption

The supervisor holds its own lock and then the backend lock during key
changes. It flushes and verifies a fresh pair in `Credentials` before
atomically replacing `tls.pem`, the pin read by both native clients.

- Before that replacement, the original pin still selects `tls.key`.
  An unused staged pair can be discarded on the next authorized start.
- After replacement, if `tls.key` still belongs to the previous pin,
  the supervisor verifies `tls.next.key` against the published certificate
  and finishes the key move before launching any server. A missing or
  mismatched pair stops startup.

Leave `tls.next.key` and `tls.next.pem` in place for recovery. Never send
credentials to the WebView or include them in a report.
