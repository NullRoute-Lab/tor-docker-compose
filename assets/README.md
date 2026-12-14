# Release operations

Run **Verify and promote Compose assets** from the default branch. The Tuesday
02:17 UTC schedule uses the same path. Enable Actions and scheduled events on
the organization fork. A stale fork or a disabled schedule requires a manual
dispatch. Check each run and its promotion job before deploying.

The archived v1 bundle and Conjure release remain pinned. Two native runners
check their GitHub release digests and discover CluvexStudio/Aether's latest
stable 2.x tag. The checks bind the owner, repository, successful publisher
workflow at the tag SHA, publisher SHA256SUMS, GitHub asset digests, license,
release recipe and identity module. A changed recipe or config requires review.
The initial 2.5.0 input hashes are pinned separately. Upstream's checksum file
and GitHub digests share a trust domain. Neither proves reproducible builds or
protects against compromise of that publisher. There was no separate attestation
available for the reviewed binary.

The native checks use scratch containers without network, credentials or identities.
The tests cover required options and rejecting an invalid upstream. A separate
read-only integration job exercises the project as currently pinned on pushes
and manual runs. Client connectivity and identity checks belong to host staging.

After both native checks pass, a clean job rebuilds the exact two checked
packages without running upstream code. Each contains the original client
executable and notices. No optional carrier binaries are distributed. The
release also includes the source at the full tag commit, provenance and checksums.
A published tag is never overwritten. An incomplete draft fails closed and
requires review. The workflow compares GitHub digests even on an unchanged run.

The final push updates the release tag, both client hashes and provenance in a
single commit. A blocked push falls back to a branch and, where permitted, a PR.
Check for a review failure or a missing PR permission in Actions. This workflow
does not depend on a second event from a bot commit. Hosts must read all files
from one reviewed Git commit, verify the release checksums and test their own
architecture before switching. Reverting the pin commit restores the previous
version. Keep the prior local image for disconnected recovery.

# Psiphon

Sunday 01:21 UTC checks the stored signed package and the current publisher
feed in a disposable runner. It verifies the pinned public key, envelope,
decompression bounds and RSA/SHA-256 signature. It never exports databases,
server lists, identities or logs. A missing feed leaves the existing seed alone.
The signature authenticates the data. Redistribution rights and cold-start
compatibility still need review before publishing a replacement. Keep any
machine-specific boot cache private. Never seed over an existing identity or
datastore, including when a server-list file is missing.

# Cold start

Use the MultiTor image's Python interpreter for `assets/seed.py`, mounting
`psiphon-seed` read-only at `/seed` and the client's private storage at
`/config`. Run the seeder and client as the owner of the prepared config.
The wrapper `/bin/sh /client.sh` requires a preconfigured
`/config/psiphon.config`. It bypasses the image's root entrypoint, including
its environment-based configuration generation and user-management logic.
Keep the upstream proxy in the actual file and isolate the client network.

The compressed package alone did not populate a fresh datastore during an
offline test. The seeder checks the pinned package, decodes its authenticated
payload into a private file and never copies a database. The wrapper validates
the payload again and passes `-serverList` only before any state exists.
A warm launch ignores that file. Keep both SHA-256 values, the wrapper and
the verified package synchronized in one reviewed commit. Run the tests from
the repository root with `python3 -m unittest discover -s assets`.
