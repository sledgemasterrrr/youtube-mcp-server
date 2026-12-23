#!/usr/bin/env bash
# Run over authenticated SSH with a stopped, previously verified profile.
set -euo pipefail
umask 077
fail() { echo "$1" >&2; exit 1; }
[[ $# == 4 && $1 =~ ^[abc]$ && $2 =~ ^UC[A-Za-z0-9_-]{22}$ && $3 =~ ^(renew|upgrade|restore)$ && $4 =~ ^[a-z0-9-]{8,48}$ ]] || fail 'Expected slot, verified ID, action and unique backup label'
action=$3
label=$4
slot=$1
export YT_CHANNEL_ID=$2
name="private-youtube-$slot"
inspect() { docker inspect --type container --format "$1" "$name"; }
[[ $(inspect '{{.State.Status}}') == exited ]] || fail 'Stop only the intended publisher first'
actual=$(inspect '{{range .Config.Env}}{{if eq (index (split . "=") 0) "YT_CHANNEL_ID"}}{{println .}}{{end}}{{end}}')
[[ $actual == "YT_CHANNEL_ID=$YT_CHANNEL_ID" ]] || fail 'Channel mismatch. Do not relabel an existing profile.'
state=$(inspect '{{range .Mounts}}{{if and (eq .Type "bind") (eq .Destination "/state")}}{{.Source}}{{end}}{{end}}')
secrets=$(inspect '{{range .Mounts}}{{if and (eq .Type "bind") (eq .Destination "/secrets")}}{{.Source}}{{end}}{{end}}')
for dir in "$state" "$secrets"; do
  [[ $dir == /* && $dir != *,* && -d $dir && ! -L $dir && $(stat -c '%u:%g:%a' "$dir") == 10001:10001:700 ]] || fail 'Expected private 10001:10001 mode 0700 bind directories'
done
[[ $state != "$secrets" && -f "$state/publisher.sqlite" && ! -L "$state/publisher.sqlite" && -f "$state/oauth.json" && ! -L "$state/oauth.json" ]] || fail 'Requires initialized state and existing grant'
mode=$(inspect '{{range .Config.Env}}{{if eq (index (split . "=") 0) "YT_MODE"}}{{println .}}{{end}}{{end}}')
[[ $mode == YT_MODE=stage || $mode == YT_MODE=schedule ]] || fail 'Invalid current mode'
[[ $(inspect '{{range .Config.Env}}{{if eq (index (split . "=") 0) "YT_ANALYTICS"}}{{println .}}{{end}}{{end}}') == YT_ANALYTICS=1 ]] || fail 'Analytics profile required'
parent=$(dirname "$state")
[[ $state == /*/state && $parent != "$secrets" && $parent != / ]] || fail 'Check state parent'
vault="$parent/grant-$slot-$label"
if [[ $action != restore ]]; then
  mkdir -m 700 "$vault" && chown 10001:10001 "$vault" || fail 'Use a fresh backup label'
fi
[[ -d $vault && ! -L $vault && $(stat -c '%u:%g:%a' "$vault") == 10001:10001:700 ]] || fail 'Invalid backup folder'
base="/tmp/yt-consent-$slot"
mkdir -m 700 "$base" || fail 'Consent already running or stale socket directory'
trap 'rmdir "$base/pipe" "$base" 2>/dev/null || true' EXIT
install -d -m 0700 -o 10001 -g 10001 "$base/pipe"
docker run --rm -i --pull=never --log-driver=none --user 10001:10001 \
  --read-only --security-opt=no-new-privileges --cap-drop=ALL --pids-limit=48 --memory=384m \
  --tmpfs /media:ro,noexec,nosuid,nodev,size=1m \
  --tmpfs /tmp:rw,noexec,nosuid,nodev,size=16m,mode=1777 \
  --mount "type=bind,src=$state,dst=/state" \
  --mount "type=bind,src=$secrets,dst=/secrets,readonly" \
  --mount "type=bind,src=$vault,dst=/rollback" \
  --mount "type=bind,src=$base/pipe,dst=/handoff" \
  -e YT_CHANNEL_ID -e "$mode" -e YT_ANALYTICS=1 local/yt-consent:rotation "$action"
