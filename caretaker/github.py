"""The few GitHub calls the caretaker needs."""

import base64
from datetime import UTC, datetime
from urllib.parse import quote

import httpx


class GitHub:
    def __init__(self, token: str, transport: httpx.BaseTransport | None = None):
        self.token = token
        self.token_expires: datetime | None = None
        self.client = httpx.Client(
            base_url="https://api.github.com",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            timeout=30,
            transport=transport or httpx.HTTPTransport(retries=3),
        )

    def request(self, method: str, path: str, **kwargs) -> httpx.Response:
        response = self.client.request(method, path, **kwargs)
        expires = response.headers.get("github-authentication-token-expiration")
        if expires:
            # Sent as "2027-12-27 08:00:00 UTC" or with an offset such as "+0530".
            text = expires.replace("UTC", "+0000")
            self.token_expires = datetime.strptime(text, "%Y-%m-%d %H:%M:%S %z").astimezone(UTC)
        return response

    def get(self, path: str, **params):
        response = self.request("GET", path, params=params)
        response.raise_for_status()
        return response.json()

    def my_repositories(self) -> list[dict]:
        found, page = [], 1
        while True:
            batch = self.get("/user/repos", affiliation="owner", per_page=100, page=page)
            found += batch
            if len(batch) < 100:
                return found
            page += 1

    def latest_run(self, full_name: str, branch: str) -> str | None:
        """Return how the last finished GitHub Actions run on a branch ended, or None if there is none."""
        response = self.request(
            "GET",
            f"/repos/{full_name}/actions/runs",
            params={"branch": branch, "status": "completed", "per_page": 1, "exclude_pull_requests": True},
        )
        if response.status_code == 404:
            return None
        response.raise_for_status()
        runs = response.json()["workflow_runs"]
        return runs[0]["conclusion"] if runs else None

    def post(self, path: str, body: dict, exists_ok: bool = False) -> None:
        response = self.request("POST", path, json=body)
        if not (exists_ok and response.status_code == 422):
            response.raise_for_status()

    def read_file(self, full_name: str, path: str, branch: str = "") -> tuple[str | None, str | None]:
        """Return a file's text and its version, or (None, None) if it does not exist."""
        params = {"ref": branch} if branch else {}
        response = self.request("GET", f"/repos/{full_name}/contents/{quote(path)}", params=params)
        if response.status_code == 404:
            return None, None
        response.raise_for_status()
        body = response.json()
        if body.get("encoding") != "base64":  # GitHub leaves the text out above 1 MB
            blob = self.get(f"/repos/{full_name}/git/blobs/{body['sha']}")
            return base64.b64decode(blob["content"]).decode(), body["sha"]
        return base64.b64decode(body["content"]).decode(), body["sha"]

    def write_file(self, full_name: str, path: str, text: str, message: str, branch: str = "") -> None:
        old, version = self.read_file(full_name, path, branch)
        if old == text:
            return
        body = {"message": message, "content": base64.b64encode(text.encode()).decode()}
        if branch:
            body["branch"] = branch
        if version:
            body["sha"] = version
        self.request("PUT", f"/repos/{full_name}/contents/{quote(path)}", json=body).raise_for_status()
