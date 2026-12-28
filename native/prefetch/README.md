# prefetch — experimental Blood parallel downloader

`main.blood` is a small helper for first-launch setup: it downloads the
files in a `filename<TAB>url<TAB>sha256` manifest a few at a time
(`http.Client.execute_all`) instead of pip's one-at-a-time, and writes
them into a directory. `scripts/bootstrap.py` drives it:

1. pip resolves `requirements.txt` dry-run and reports exact URLs + hashes.
2. This helper (when a binary for the platform is in `bin/`) fetches the
   files in parallel; otherwise bootstrap uses its own thread pool.
3. Bootstrap verifies every file's SHA-256 against pip's report — **the
   verification is the trust decision** — then installs from the local
   directory with `--find-links`. Any failure falls back to a plain
   `pip install -r requirements.txt`, then to the per-package retry.

## Why Blood, and the honest limits

Chosen by the project owner to try Blood (anomalyco/blood) on a real,
bounded job. The limits shape the design:

- Blood is pre-alpha; its TLS and cryptography are **unaudited**. That is
  why this helper only *transports* bytes: integrity is decided afterwards
  by Python against pip's hashes. A bad byte here can only waste time.
- No backward compatibility promise before Blood 1.0: a rebuild may need
  source edits. `package.lock` (when present) pins the `http` package to
  the compiler version the binary was built with (v0.0.26).
- The app must run without this binary: missing helper = Python
  downloader = plain pip install, in that order.

## Rebuilding

Needs Blood v0.0.26 (or the version in `package.lock`), Clang 16+ and
lld (Linux) / Clang + VS Build Tools (Windows):

```sh
cd native/prefetch
blood pkg lock
blood test
blood build prefetch.main -o bin/prefetch-<platform>
```

`bin/` holds `prefetch-linux-x86_64` and `prefetch-windows-x86_64.exe`
when built. Windows builds are experimental upstream; the binary is
smoke-tested there by downloading one real wheel and hash-checking it.

Environment: `ULTRON_PREFETCH=0` skips prefetch in bootstrap;
`ULTRON_PREFETCH_JOBS` (1–8) sets parallelism (default 4).
