# Run in the Nix build sandbox with isolated loopback.
set -euo pipefail
"$1/bin/qwen-reference" &
ref=$!
"$1/bin/qwen-image" &
worker=$!
trap 'kill "$worker" "$ref" 2>/dev/null || true' EXIT
url=http://127.0.0.1:5031
curl --retry 4 --retry-connrefused -fsS "$url/" >page
grep -q 'Qwen Image' page
post(){ curl -sS --max-time 20 -o response -w '%{http_code}' -H 'Content-Type: application/json' "$@"; }
test "$(post "$url/generate" -d '{"prompt":"x","size":"bogus"}')" = 400
test "$(post "$url/gif" -H 'Origin: https://example.invalid' -d '{}')" = 403
test "$(post "$url/gif" -d '{"title":"Test"}')" = 200
test "$(head -c 6 response)" = GIF89a
test "$(post http://127.0.0.1:5032/images/reference -d '"https://localhost"')" = 403
test "$(post http://127.0.0.1:5032/images/reference -H 'Host: localhost:8080' -H 'Origin: http://localhost:8080' -H 'Sec-Fetch-Site: same-origin' -d '"https://127.0.0.1"')" = 400
echo '{"id":1,"method":"tools/call","params":{"name":"create_gif","arguments":{"title":"Test"}}}' | "$1/bin/qwen-image-tool" | jq -e 'if .result.content[0].mimeType=="image/gif" then true else error(.result.content[0].text) end'
"$GIF_FFMPEG" -v error -f lavfi -i color=blue:size=64x64:duration=1 -c:v mpeg4 clip.mp4
printf '{"video":"%s"}' "$(base64 -w0 clip.mp4)" >video.json
test "$(post "$url/gif" --data-binary @video.json)" = 200
test "$(head -c 6 response)" = GIF89a
