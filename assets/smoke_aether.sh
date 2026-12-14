#!/usr/bin/env bash
# No credentials, writable bind mounts, network access or live identities.
set -euo pipefail
stage=${1:?pass the directory from aether_release.py stage}
version=${2:?pass a stable version}
arch=$(uname -m)
case "$arch" in x86_64|aarch64) ;; *) exit 1 ;; esac
dir=$(mktemp -d)
image="aether-smoke:check-$$"
cleanup() {
  docker image rm "$image" >/dev/null 2>&1 || true
  rm -rf -- "$dir"
}
trap cleanup EXIT
(cd "$stage" && sha256sum --strict -c SHA256SUMS)
tar -xzf "$stage/aether-linux-$arch-musl.tar.gz" -C "$dir" aether
docker build --network none --tag "$image" "$dir" -f - <<'DOCKERFILE'
FROM scratch
COPY --chmod=0555 aether /aether
USER 65534:65534
ENTRYPOINT ["/aether"]
DOCKERFILE
run_client() {
  timeout 15 docker run --rm --network none --read-only --memory=256m --pids-limit=64 \
    --cap-drop ALL --security-opt=no-new-privileges \
    --tmpfs /tmp:rw,noexec,nosuid,nodev,size=2m "$@" 2>&1
}
run_client "$image" --version >"$dir/version"
grep -Fqx "aether $version" "$dir/version"
run_client "$image" --help >"$dir/help"
for option in --config --masque --h2 --turbo --perf AETHER_SOCKS AETHER_UPSTREAM AETHER_QUICK_RECONNECT; do
  grep -Fq -- "$option" "$dir/help"
done
if run_client -e AETHER_UPSTREAM=bad://invalid "$image" \
    --masque --h2 --turbo -4 --perf low --config /tmp/example.toml >"$dir/failure"; then
  exit 1
else
  test "$?" -eq 1
fi
grep -Fq -- '--upstream cannot be used' "$dir/failure"
echo "Verified native $arch CLI and upstream error handling"
