# Snapshot Custody

Snapshot Custody is a local municipal inventory backup exercise. It captures UTF-8 fixtures, records a SHA-256 digest for each file, and can verify or stage the contents. Staging creates a fresh directory and never changes the working inventory. The example records are fictional.

```sh
python3 snapshot.py --store .demo capture examples district-drill
python3 snapshot.py --store .demo verify SNAPSHOT_ID
python3 snapshot.py --store .demo stage SNAPSHOT_ID ./staged-drill
```

The commands use the Python standard library. Capturing and staging a valid copy does not make it the authoritative inventory. The baseline makes no decisions about operational cutover, entitlements, or future service.
