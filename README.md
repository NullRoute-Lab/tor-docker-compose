# MultiTor Compose

The public entry point is SOCKS5 on 127.0.0.1:26378. Use SOCKS5h so Tor
resolves destination names. The custom balancer does not publish an HAProxy
backend or statistics page. The ingress proxy forwards only the following
loopback ports to clients on the internal Docker network.

| Port | Client | Transport |
| --- | --- | --- |
| 2080 | Psiphon SOCKS5 | MultiTor |
| 9080 | Psiphon HTTP CONNECT | MultiTor |
| 1819 | Aether SOCKS5, optional | MASQUE over HTTP/2 through MultiTor |
| 9086 | WARP Plus SOCKS5, optional | independent userspace WireGuard |

## First installation

Use a local Docker Engine and Compose with profiles on Linux. Check
`docker compose --profile '*' config --quiet` and adjust memory and process
limits for the host. Precreate the bind directories as the account with UID
1000. Keep each installation's state separate. Set the desired EgressRegion
in the Psiphon config and retain the multitor2 upstream. Use a private copy
for personal changes. Avoid tracking generated templates or live data.

```sh
mkdir -p aether/config warp/config
docker compose pull psiphon2
docker compose --profile aether --profile warp build
docker compose --profile aether --profile warp up -d --no-build --pull never
curl -fsS --noproxy '' --proxy socks5h://127.0.0.1:26378 --max-time 30 https://example.com/ -o /dev/null
```

Omit unwanted profiles. WARP needs working registration and UDP. The chain
network has no route to the Internet except the explicit SOCKS service.
Aether uses one designated MASQUE peer, configurable with AETHER_PEER.
A successful tunnel depends on gateway support, the network and exit.
Validate actual HTTPS requests after bootstrap. A port check alone is insufficient.
Use `docker compose stop` for an intentional stop. Restart policies are
unless-stopped. Preserve the named state volume, the seed, client credentials
and datastore when changing versions. Shut down the writer before copying a
live BoltDB and check an isolated restore before activation.

## Daily updates

Run `bash run_local_scan.sh` from a local scheduler once daily. It refuses to
start a stopped service. It no longer runs the historical relay sweep, changes
the Onionoo cache or restarts the stack. The legacy scanner entry point
delegates to the same guard. The packaged pyz is unused. Public feed generation
is reviewed in [Collector](https://github.com/NullRoute-Lab/Tor-Bridges-Collector).
The weekly publisher and ten-day freshness gate allow three days of grace. See [host jobs](ops/README.md). Refresh checks the last
successful feed job separately from the commit age. Offline operation keeps
the last working files. An offline reviewed Git checkout is supported with
`--collector-dir PATH`. Review losses above 5% before approving a specific SHA.
Use `bash update_templates.sh --rollback` to restore the previous generation.

For bounded selection, put a private full copy of the original templates in
`pool/tor` before first use, retain a trusted public baseline in
`pool/.collector-baseline/bridges-*` for legacy installations and run
`python3 utils/select_bridges.py "$PWD" IMAGE` before startup. The generated
subset is mounted via the parent directory. Daily runs consume attributed
probe successes and change at most one idle unhealthy worker. Healthy streams
stay on their circuits. Scores expire after seven days. Without a private pool,
refresh only stages the full templates for the next deliberate start.

## Supply chain

See [asset policy](assets/README.md) and [original mirror](assets/mirror.lock).
MultiTor is pinned to a full commit from the organization's repository.
Conjure uses checksummed musl builds. Alpine supplies Tor, Snowflake,
WebTunnel, meek and lyrebird. CI fetches upstream release evidence for
validation, clients download project assets from NullRoute-Lab. Base images,
distro packages, the original Psiphon publisher and ordinary client traffic
are external dependencies. The signed seed check is read-only. The launcher
uses the verified decoded payload only on the first cold start and never
publishes a client database. Preserve cached images by ID and stage updates
in a separate directory. Never use an unattended pull in a personal checkout.
