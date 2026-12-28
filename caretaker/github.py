"""The few GitHub calls the caretaker needs."""

import base64
import os
import random
import subprocess
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

import httpx


def with_token(token: str) -> dict[str, str]:
    # The token goes in through the environment, so it is not saved in the copy or shown in a process list.
    return {
        **os.environ,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "url.https://x-access-token:" + token + "@github.com/.insteadOf",
        "GIT_CONFIG_VALUE_0": "https://github.com/",
    }


def clone(address: str, token: str, folder: Path) -> None:
    command = [
        "git",
        "clone",
        "--quiet",
        "--single-branch",
        "--no-tags",
        address,
        str(folder),
    ]
    subprocess.run(command, env=with_token(token), capture_output=True, check=True, timeout=600)  # noqa: S603


def git(folder: Path, *arguments: str) -> str | None:
    """Return what git prints, or None if it fails."""
    done = subprocess.run(["git", "-C", str(folder), *arguments], capture_output=True, text=True)  # noqa: S603, S607
    return done.stdout if done.returncode == 0 else None


def push(folder: Path, token: str, branch: str) -> None:
    """Send a practice branch, and replace what it held before. No other branch can be named here."""
    if not branch.startswith("norns-practice-"):
        raise ValueError("only a practice branch may be replaced")
    command = ["git", "-C", str(folder), "push", "--quiet", "--force", "origin", f"HEAD:refs/heads/{branch}"]
    subprocess.run(command, env=with_token(token), capture_output=True, check=True, timeout=600)  # noqa: S603


def head(folder: Path) -> str | None:
    commit = git(folder, "rev-parse", "HEAD")
    return commit.strip() if commit else None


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

    def post(self, path: str, body: dict, exists_ok: bool = False) -> dict:
        response = self.request("POST", path, json=body)
        if not (exists_ok and response.status_code == 422):
            response.raise_for_status()
        return response.json()

    def put(self, path: str, body: dict) -> dict:
        response = self.request("PUT", path, json=body)
        response.raise_for_status()
        return response.json()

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

    def write_file(
        self,
        full_name: str,
        path: str,
        text: str | Callable[[str | None], str],
        message: str,
        branch: str = "",
    ) -> None:
        """Save a file. `text` can also be a function that makes the new text from the one that is there."""
        # GitHub refuses a save when another Norn saved at the same time, and sometimes hands out the version
        # before the last one. Then the new text is made again from what is there now.
        for wait in (1, 2, 4, 8, 16, 0):
            old, version = self.read_file(full_name, path, branch)
            new = text if isinstance(text, str) else text(old)
            if old == new:
                return
            body = {"message": message, "content": base64.b64encode(new.encode()).decode()}
            if branch:
                body["branch"] = branch
            if version:
                body["sha"] = version
            response = self.request("PUT", f"/repos/{full_name}/contents/{quote(path)}", json=body)
            if response.status_code != 409 or not wait:
                break
            time.sleep(wait * random.uniform(0.5, 1.5))  # noqa: S311 - not for security
        response.raise_for_status()

    def delete_file(self, full_name: str, path: str, message: str, branch: str = "") -> None:
        _, version = self.read_file(full_name, path, branch)
        if version:
            body = {"message": message, "sha": version}
            if branch:
                body["branch"] = branch
            self.request("DELETE", f"/repos/{full_name}/contents/{quote(path)}", json=body).raise_for_status()
