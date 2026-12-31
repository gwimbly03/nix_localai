# Run with bash tests/sharing.sh /absolute/path/to/bin/opencode-share
set -euo pipefail
bin=${1:?Rust binary path required}
tmp=$(mktemp -d)
export XDG_RUNTIME_DIR="$tmp" OPENCODE_SESSION_ID=ses_test
export PATH="$tmp:$PATH"
cd "$tmp"
mkdir -m700 opencode-share
echo '{"expires":4102444800}' >opencode-share/keep.draft
for name in tailscale opencode systemd-run systemctl; do
  printf '#!%s\n' "$(command -v bash)" >"$name"
  chmod +x "$name"
done
cat >>tailscale <<'STUB'
case "$*" in
  'status --json') echo '{"Self":{"DNSName":"mock.ts.net."}}';;
  'serve status --json') echo '{}';;
  'funnel status --json') jq -n --arg p "$(cat target)" '{Foreground:{mock:{AllowFunnel:{"mock.ts.net:10000":true},Web:{"mock.ts.net:10000":{Handlers:{"/":{Proxy:$p}}}}}}}';;
  'funnel --https=10000 '*) echo "$3" >target; exec sleep 90;;
  *) exit 1;;
esac
STUB
echo 'cat export.json' >>opencode
for name in tailscale opencode systemd-run systemctl; do test "$(command -v "$name")" = "$tmp/$name"; done
cat >export.json <<'DATA'
{"info":{"id":"ses_test"},"messages":[{"type":"user","id":"q","text":"hello there"},{"type":"assistant","id":"a","finish":"stop","content":[{"type":"text","text":"first reply"},{"type":"reasoning","text":"private reasoning"}]}]}
DATA
export SHARE_BIN="$bin"
"$bin" serve &
pid=$!
trap 'kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true; rm -rf -- "$tmp"' EXIT
for i in {1..50}; do test -f opencode-share/control && break; sleep .1; done
origin=$(jq -r .url opencode-share/control)
if "$bin" share list 2>/dev/null; then exit 1; fi
result=$("$bin" share live 1h)
secret=$(echo "$result" | sed -n 's,^https://mock.ts.net:10000/,,p')
test "${#secret}" = 43
id=$(echo "$result" | awk '/Revoke/{print $NF}')
target=$(cat target)
[[ $target == http://127.0.0.1:* ]]
req(){ curl --noproxy '*' --max-time 5 -sS -o response -w '%{http_code}' "$@"; }
test "$(req "$target/$secret")" = 200
grep -q 'first reply' response
grep -q 'http-equiv="refresh"' response
if grep -q 'private reasoning' response; then exit 1; fi
test "$(req "$target/$secret?extra")" = 404
test "$(req -X POST "$target/$secret")" = 405
"$bin" list | grep -Fq -- "$secret"
other=$(OPENCODE_SESSION_ID=ses_other "$bin" list)
[[ $other == *"$id"* && $other != *"$secret"* ]]
jq '.messages += [{"type":"user","id":"q2","text":"future question"},{"type":"assistant","id":"a2","finish":"stop","content":[{"type":"text","text":"future reply"}]}]' export.json >next
mv next export.json
for i in {1..15}; do
  test "$(req "$target/$secret")" = 200
  if grep -q 'future reply' response; then break; fi
  sleep 1
done
grep -q 'future reply' response
preview=$("$bin" update "$id" | sed -n '2p')
test "$(req "$preview")" = 200
test "$(req "$target/review/${preview##*/}")" = 404
nonce=$(jq -r .nonce "opencode-share/${preview##*/}.draft")
test "$(req -d "nonce=$nonce&row=0" "$preview")" = 403
test "$(req -H "Origin: $origin" -d 'nonce=no&row=0' "$preview")" = 403
test "$(req -H "Origin: $origin" -d "nonce=$nonce&row=0" "$preview")" = 200
test "$(req "$preview")" = 404
test "$(req "$target/$secret")" = 200
grep -q 'hello there' response
if grep -Eq 'future reply|first reply|http-equiv="refresh"' response; then exit 1; fi
"$bin" revoke "$id"
test "$(req "$target/$secret")" = 404
echo 'Sharing integration passed'
