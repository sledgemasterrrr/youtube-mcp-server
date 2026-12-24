#!/usr/bin/env bash
# Run over authenticated SSH with a root-only staged Desktop client file.
set -euo pipefail
umask 077
fail() { echo "$1" >&2; exit 1; }
management=0
if [[ $# == 5 && $4 == --management-only-force-ssl ]]; then
  management=1
  parent=$5
elif [[ $# != 3 ]]; then
  fail 'Expected stage arguments or explicit management-only authorization'
fi
[[ $1 =~ ^[abc]$ && $2 =~ ^UC[A-Za-z0-9_-]{22}$ ]] || fail 'Expected slot, Studio channel ID and private client file'
client=${3:-}
[[ -f $client && ! -L $client && $(stat -c '%u:%a:%h' "$client") == 0:600:1 ]] || fail 'Require root-owned, mode 0600, single-link Desktop JSON'
slot=$1
export YT_CHANNEL_ID=$2
name="private-youtube-$slot"
inspect() { docker inspect --type container --format "$1" "$name"; }
[[ $management == 1 || $(inspect '{{.State.Status}}') == exited ]] || fail 'Stop only the intended publisher first'
actual=$(inspect '{{range .Config.Env}}{{if eq (index (split . "=") 0) "YT_CHANNEL_ID"}}{{println .}}{{end}}{{end}}')
[[ $actual == "YT_CHANNEL_ID=$YT_CHANNEL_ID" ]] || fail 'Channel mismatch. Do not relabel an existing profile.'
if [[ $management == 1 ]]; then
  [[ $parent =~ ^/[a-zA-Z0-9_./-]+$ && -d $parent && $(realpath -e -- "$parent") == "$parent" && $(stat -c '%u:%a' "$parent") == 0:700 ]] || fail 'Require a dedicated canonical root-owned mode 0700 parent'
  for name in private-youtube-{a,b,c}; do
    for dest in state secrets media; do
      src=$(inspect "{{range .Mounts}}{{if and (eq .Type \"bind\") (eq .Destination \"/$dest\")}}{{.Source}}{{end}}{{end}}")
      [[ $src == /* && $src != / && -d $src && $(realpath -e -- "$src") == "$src" ]] || fail 'Missing canonical publisher mount'
      [[ "$parent/" != "$src/"* && "$src/" != "$parent/"* ]] || fail 'Candidate must be outside every publisher mount'
    done
  done
  candidate="$parent/$slot"
  mkdir -m 0700 -- "$candidate" || fail 'Refuse existing candidate'
  chown 10001:10001 "$candidate"
  args=(--mount "type=bind,src=$candidate,dst=/candidate" -e YT_MODE=schedule -e YT_ANALYTICS=0 -e YT_MANAGEMENT_CONSENT=force-ssl local/yt-consent:management)
else
  state=$(inspect '{{range .Mounts}}{{if and (eq .Type "bind") (eq .Destination "/state")}}{{.Source}}{{end}}{{end}}')
  secrets=$(inspect '{{range .Mounts}}{{if and (eq .Type "bind") (eq .Destination "/secrets")}}{{.Source}}{{end}}{{end}}')
  for dir in "$state" "$secrets"; do
    [[ $dir == /* && $dir != *,* && -d $dir && ! -L $dir && $(stat -c '%u:%g:%a' "$dir") == 10001:10001:700 ]] || fail 'Expected private 10001:10001 mode 0700 bind directories'
  done
  [[ $state != "$secrets" && -f "$state/publisher.sqlite" && ! -L "$state/publisher.sqlite" && ! -e "$state/oauth.json" ]] || fail 'Requires initialized state and no existing grant'
  args=(--mount "type=bind,src=$state,dst=/state" --mount "type=bind,src=$secrets,dst=/secrets" -e YT_MODE=stage -e YT_ANALYTICS=1 local/yt-consent:initial)
fi
base="/tmp/yt-consent-$slot"
mkdir -m 700 "$base" || fail 'Consent already running or stale socket directory'
trap 'rmdir "$base/pipe" "$base" 2>/dev/null || true' EXIT
install -d -m 0700 -o 10001 -g 10001 "$base/pipe"
docker run --rm -i --pull=never --log-driver=none --user 10001:10001 \
  --read-only --security-opt=no-new-privileges --cap-drop=ALL --pids-limit=48 --memory=384m \
  --tmpfs /media:ro,noexec,nosuid,nodev,size=1m \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,size=16m,mode=1777 \
  --mount "type=bind,src=$base/pipe,dst=/handoff" \
  -e YT_CHANNEL_ID "${args[@]}" < "$client"
