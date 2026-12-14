# Versioned deployment jobs

These Linux user services operate on an already reviewed private deployment.
Keep their working directory outside Git with mode 0700. Install the scripts
from this directory next to run_local_scan.sh and utils. The deployment has
an explicit stack.json (Compose JSON), nr-prefixed service keys, matching
container names without nr- for the four clients, a named torstate volume,
and per-client bind directories. Keep the four public lists in a private
pool/tor with the other Tor templates. Mount multitor/templates read-only.
Place a verified native bbolt CLI at bin/bbolt. The client base image must
contain both executables under /app and BusyBox. Review this layout before
enabling timers. The repository checkout alone is not a live deployment.

Run bash ops/install-timers.sh in the release root. Check user lingering and
systemctl --user list-timers. Disable duplicate legacy cron or timer jobs.
The daily check runs at 03:30 and the weekly check on Wednesday at 04:15
(05:15 on arm64). Local wall clock, up to 12 minutes jitter, Persistent=true.
Separate retry slots fill the six-hour intervals. Only a pending marker from a
failed or interrupted job enables its retries. Marker files survive reboot.
A successful no-op clears the marker. Journal rate limits bound job output.

The daily job checks the Collector branch, successful check age (seven days
plus three days grace) and filtered Git tree metadata. An independent status ref attests the checked main revision and manifest digest. Valid objects are reused by
blob ID, including across changes to documentation or workflows. Only changed
or damaged blobs need downloading. Local quality selection runs even on a
network failure. A retry does not schedule another rotation.

The weekly job resolves a single approved organization revision and the
publisher's platform-specific Psiphon manifest. It verifies pins and local
image IDs before any candidate download. It never fetches a remote installer
or checks out changes over local edits. Candidate smoke tests run in isolated
containers. An upgrade requires successful preflight, quiescence and a separate
state copy. The old manifest and state remain available under revisions and
the prior mount path. The core uses a new named volume. Failed HTTPS validation
restores the prior manifest and requests only the affected service. Old versions
are retained for operator review. No global pruning is performed.

Use ops/stack stop to record intent before taking the maintenance lock. Use
ops/stack start for deliberate activation. Direct Docker stops are also checked
before deployment. The controller checks again under lock before loading any
idle Tor template. If a scheduled job is interrupted, inspect the manifest,
running IDs and previous.json before a manual retry. Use ops/stack status,
ops/stack daily, ops/stack weekly, and ops/stack retry warp2 as needed.

A failed preflight leaves the candidate available for the next retry. A private
receipt binds its immutable image ID to the installed base, host architecture,
approved revision and installer policy. A missing image, tag mismatch or damaged
receipt forces fresh verification. Psiphon uses the platform digest directly and
rechecks the local platform and executable before promotion. No rollback slot is
written while a required preflight route is unavailable.

Selection has its own pending marker. Retries repeat a failed or interrupted
local evaluation, and skip it after local success. Readiness and throughput
can use different circuits. Only a separately attributed speed measurement
may influence guard selection. Backend measurements remain useful for load
balancing. An explicit stack stop records intent immediately and waits for
the maintenance lock, even during long downloads. A restarting or OOM-killed
candidate triggers rollback. An ambiguous stop stays stopped for review.
