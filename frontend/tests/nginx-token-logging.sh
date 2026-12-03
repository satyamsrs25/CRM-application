#!/bin/sh
# Regression check: nginx never writes a login token to its access or error log, also while the API is down.
# Run: sh frontend/tests/nginx-token-logging.sh   (needs Docker; uses the nginx image from frontend/Dockerfile)
#
# It starts nginx with frontend/nginx.conf and an "api" upstream that refuses connections (nothing listens there), then:
#   1. attachment requests with a token in the address (what older app versions sent: ?token=..., also Token= and
#      after other parameters) must be refused by nginx before they are proxied, so no log line can carry them;
#   2. the same request with the token in the Authorization header (what the app sends now) must reach the upstream
#      step, fail with 502 and stay diagnosable: the error log records the upstream failure, and the access log line
#      and the X-Request-ID response header carry the same request ID;
#   3. neither log contains either token.
# Prints PASS / FAIL per check and exits 1 when any check fails. The tokens are made-up test values.
set -u
if [ "${1:-}" != "--inside" ]; then
  front=$(cd "$(dirname "$0")/.." && (pwd -W 2>/dev/null || pwd))
  image=$(sed -n 's/^FROM \(nginx[^ ]*\).*/\1/p' "$front/Dockerfile" | head -1)
  MSYS_NO_PATHCONV=1 exec docker run --rm --add-host api:127.0.0.1 \
    -v "$front/nginx.conf:/etc/nginx/conf.d/default.conf:ro" -v "$front/tests/nginx-token-logging.sh:/check.sh:ro" \
    "${image:-nginx:1.27-alpine}" sh /check.sh --inside
fi

# ---------- inside the nginx container ----------
QUERY_TOKEN="eyJ1aWQiOjF9.QUERYTOKENtestvalue123"
HEADER_TOKEN="eyJ1aWQiOjF9.HEADERTOKENtestvalue456"
rm -f /var/log/nginx/access.log /var/log/nginx/error.log  # files instead of the image's stdout/stderr links
nginx || exit 2
sleep 1
fail=0
check() { if [ "$1" = 0 ]; then echo "PASS  $2"; else echo "FAIL  $2"; fail=1; fi; }
status() { echo "$1" | sed -n 's/^ *HTTP\/1\.[01] \([0-9][0-9][0-9]\).*/\1/p' | tail -1; }

for query in "token=$QUERY_TOKEN" "Token=$QUERY_TOKEN" "inline=1&token=$QUERY_TOKEN"; do
  out=$(curl -s -o /dev/null -D - "http://127.0.0.1/api/emails/attachments/5?$query")
  [ "$(status "$out")" = 400 ]; check $? "a token in the address is refused before proxying (?${query%%=*}=...)"
done
out=$(curl -s -o /dev/null -D - -H "Authorization: Bearer $HEADER_TOKEN" "http://127.0.0.1/api/emails/attachments/5")
[ "$(status "$out")" = 502 ]; check $? "the header request reaches the upstream step and fails with 502 (API down)"
rid=$(echo "$out" | sed -n 's/^ *[Xx]-[Rr]equest-[Ii][Dd]: *\([0-9a-f]*\).*/\1/p' | head -1)
[ -n "$rid" ]; check $? "the 502 answer carries an X-Request-ID"

nginx -s quit
sleep 1
access=/var/log/nginx/access.log
errors=/var/log/nginx/error.log
line=$(grep "rid=$rid" "$access" | grep ' 502 ')
[ -n "$rid" ] && [ -n "$line" ]; check $? "the access log line for the 502 has the same request ID"
echo "$line" | grep -q 'ustatus=502'; check $? "the access log line shows the upstream result"
grep -q 'connect() failed' "$errors"; check $? "the error log still records the upstream failure"
! grep -q -e QUERYTOKEN -e HEADERTOKEN "$access"; check $? "the access log contains no token"
! grep -q -e QUERYTOKEN -e HEADERTOKEN "$errors"; check $? "the error log contains no token"

echo "--- access log"; cat "$access"
echo "--- error log (warnings and errors)"; grep -v "\[notice\]" "$errors"
exit $fail
