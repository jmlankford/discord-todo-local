#!/usr/bin/env python3
"""
TaskBot v2 — simulate a Twilio inbound SMS with a VALID signature.

/sms and /reply are protected by Twilio signature validation, so a plain curl
gets 403 at the door. This builds a correct X-Twilio-Signature (using the same
TWILIO_AUTH the server validates against) and POSTs to the server locally, which
proves both signature validation AND the dormant no-op path in one shot — without
ever printing the token.

Run INSIDE the taskbot container:
    docker exec -w /app taskbot python /tmp/simulate_inbound_sms.py --from "+1715..." --body "1"
Then check:  docker logs --since 1m taskbot   (expect a [reply][sms-disabled] line
and no outbound SMS while SMS_ENABLED=false).
"""

import argparse
import urllib.parse
import urllib.request

from twilio.request_validator import RequestValidator

import config


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="from_", required=True, help="sender number (E.164)")
    ap.add_argument("--body", default="1", help="message body (e.g. a task number)")
    ap.add_argument("--path", default="/sms", choices=["/sms", "/reply"])
    ap.add_argument("--host", default="http://localhost:8080",
                    help="where to POST (server reconstructs the signed URL from BASE_URL)")
    args = ap.parse_args()

    params = {"From": args.from_, "Body": args.body}
    # The server validates against f"{BASE_URL}{path}", so sign that exact URL.
    signed_url = f"{config.BASE_URL}{args.path}"
    signature = RequestValidator(config.TWILIO_AUTH).compute_signature(signed_url, params)

    data = urllib.parse.urlencode(params).encode()
    req = urllib.request.Request(
        f"{args.host}{args.path}",
        data=data,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "X-Twilio-Signature": signature,
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10) as r:
        print(f"HTTP {r.status}")
        print(r.read().decode(errors="replace")[:500])


if __name__ == "__main__":
    main()
