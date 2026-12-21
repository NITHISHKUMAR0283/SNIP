import argparse
import getpass
import json
import os
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


class ApiRequestError(RuntimeError):
    pass


def _request_json(
    url: str,
    body: bytes,
    headers: dict[str, str],
) -> dict[str, object]:
    request = Request(url=url, data=body, headers=headers, method="POST")
    try:
        with urlopen(request, timeout=10) as response:
            result = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        error_body = exc.read().decode("utf-8", errors="replace")
        raise ApiRequestError(
            f"API returned HTTP {exc.code}: {error_body}"
        ) from exc
    except URLError as exc:
        raise ApiRequestError(f"Could not reach the API: {exc.reason}") from exc
    except TimeoutError as exc:
        raise ApiRequestError("The API request timed out.") from exc

    if not isinstance(result, dict):
        raise ApiRequestError("API returned an unexpected response.")
    return result


def _get_access_token(base_url: str) -> str:
    email = input("Email: ").strip()
    password = getpass.getpass("Password: ")
    login_response = _request_json(
        f"{base_url}/login",
        urlencode({"username": email, "password": password}).encode("ascii"),
        {"Content-Type": "application/x-www-form-urlencoded"},
    )

    access_token = login_response.get("access_token")
    if isinstance(access_token, str) and access_token:
        return access_token

    password_change_token = login_response.get("password_change_token")
    if (
        login_response.get("requires_password_change") is True
        and isinstance(password_change_token, str)
    ):
        new_password = getpass.getpass("Choose a new password: ")
        confirmation = getpass.getpass("Confirm new password: ")
        if new_password != confirmation:
            raise ApiRequestError("The new passwords do not match.")

        password_response = _request_json(
            f"{base_url}/login/change-password",
            json.dumps({"new_password": new_password}).encode("utf-8"),
            {
                "Authorization": f"Bearer {password_change_token}",
                "Content-Type": "application/json",
            },
        )
        access_token = password_response.get("access_token")
        if isinstance(access_token, str) and access_token:
            return access_token

    raise ApiRequestError("Login did not return an access token.")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Submit a demo task to the local SNIP API."
    )
    parser.add_argument(
        "--base-url",
        default="http://127.0.0.1:8000",
        help="API base URL (default: http://127.0.0.1:8000)",
    )
    parser.add_argument(
        "--description",
        default="Demo task from the command line",
        help="Description for the simulated task",
    )
    parser.add_argument(
        "--count",
        type=int,
        default=100,
        help="Number of demo tasks to enqueue (default: 100; maximum: 1000)",
    )
    args = parser.parse_args()
    if not 1 <= args.count <= 1000:
        parser.error("--count must be between 1 and 1000.")

    base_url = args.base_url.rstrip("/")
    token = os.environ.get("SNIP_ACCESS_TOKEN", "").strip()
    if not token:
        if not sys.stdin.isatty():
            parser.error("Run interactively to sign in, or set SNIP_ACCESS_TOKEN.")
        try:
            token = _get_access_token(base_url)
        except ApiRequestError as exc:
            print(str(exc), file=sys.stderr)
            return 1

    for index in range(1, args.count + 1):
        try:
            result = _request_json(
                f"{base_url}/tasks/demo",
                json.dumps({"description": args.description}).encode("utf-8"),
                {
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
            )
        except ApiRequestError as exc:
            print(
                f"Stopped after queueing {index - 1} of {args.count} tasks: {exc}",
                file=sys.stderr,
            )
            return 1

        print(
            "Queued task {}/{}: {}".format(
                index,
                args.count,
                result.get("task_id", "unknown task id"),
            )
        )

    print(f"Queued all {args.count} tasks.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
