# Snapshot Custody

Snapshot Custody is a local municipal inventory backup exercise. It captures UTF-8 fixtures, records a SHA-256 digest for each file, and can verify or stage the contents. Staging creates a fresh directory and never changes the working inventory. The example records are fictional.

```sh
python3 snapshot.py --store .demo capture examples district-drill
python3 snapshot.py --store .demo verify SNAPSHOT_ID
python3 snapshot.py --store .demo stage SNAPSHOT_ID ./staged-drill
```

The commands use the Python standard library. Capturing and staging a valid copy does not make it the authoritative inventory. The baseline makes no decisions about operational cutover, entitlements, or future service.

The recovery-desk exercise builds on this custody evidence with dependency scheduling, workstation occupancy, reserved versus phased guarantees, simulation receipts, and segment SLA queries. See [`DESK.md`](DESK.md) for the scenario verdict and timeline.

```sh
python3 prepare_evidence.py
python3 recovery_desk.py demo
python3 -m unittest discover -s tests -v
```
