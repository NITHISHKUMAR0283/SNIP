"""Call a local SNIP redirect endpoint 20 times and report each response."""

import argparse
from collections import Counter
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener


DEFAULT_URL = "http://127.0.0.1:8000/r/smalleeeer"


class NoRedirect(HTTPRedirectHandler):
    """Keep HTTP 302 responses visible instead of requesting their destination."""

    def redirect_request(self, request, response, code, message, headers, url):
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default=DEFAULT_URL, help="Local SNIP redirect URL")
    parser.add_argument("--count", type=int, default=20, help="Number of requests (default: 20)")
    parser.add_argument(
        "--skip-click-tracking",
        action="store_true",
        help="Send X-Test-Run so successful redirects do not create click events",
    )
    args = parser.parse_args()

    parsed = urlparse(args.url)
    if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        parser.error("This script only calls a local HTTP API")
    if not parsed.path.startswith("/r/"):
        parser.error("URL must use the SNIP redirect route /r/<alias>")
    if args.count < 1:
        parser.error("--count must be at least 1")

    opener = build_opener(NoRedirect())
    counts: Counter[str] = Counter()
    for number in range(1, args.count + 1):
        headers = {"User-Agent": "SNIP-local-20-request-check"}
        if args.skip_click_tracking:
            headers["X-Test-Run"] = "true"
        request = Request(args.url, headers=headers)
        try:
            with opener.open(request, timeout=8) as response:
                status = response.status
                location = response.headers.get("Location", "")
        except HTTPError as exc:
            status = exc.code
            location = exc.headers.get("Location", "")
            exc.close()
        except (URLError, TimeoutError, OSError) as exc:
            status = f"ERROR:{type(exc).__name__}: {exc}"
            location = ""

        counts[str(status)] += 1
        suffix = f" | Location: {location}" if location else ""
        print(f"{number:02}/{args.count:02} HTTP {status}{suffix}")

    print(f"\nSummary: {dict(counts)}")
    if args.skip_click_tracking:
        print("Click tracking was skipped.")
    else:
        print("Click tracking was enabled for successful redirects.")
    return 0 if counts == {"302": args.count} else 1


if __name__ == "__main__":
    raise SystemExit(main())
