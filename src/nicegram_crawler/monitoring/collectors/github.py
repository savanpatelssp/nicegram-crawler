"""Conditional, paginated GitHub REST collector for public repositories."""

import asyncio
import json
import re
from typing import Any
from urllib.parse import quote, urlparse

import httpx

from nicegram_crawler.core.config.settings import RuntimeSettings, SourceConfig
from nicegram_crawler.core.exceptions import SourceError
from nicegram_crawler.monitoring.collectors.base import CollectedDocument

MAX_JSON_BYTES = 8 * 1024 * 1024
MAX_COLLECTED_BYTES = 18_000_000
MAX_PAGES = 3


class GitHubCollector:
    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        token: str | None = None,
        *,
        timeout_seconds: float = 20,
        max_pages: int = MAX_PAGES,
    ) -> None:
        if timeout_seconds < 1 or timeout_seconds > 120 or max_pages < 1 or max_pages > 10:
            raise ValueError("GitHub timeout or pagination limit is outside the safe range.")
        self.client = client
        self.token = token
        self.timeout_seconds = timeout_seconds
        self.max_pages = max_pages

    async def collect(
        self, source: SourceConfig, previous: dict[str, Any] | None = None
    ) -> CollectedDocument:
        parsed = urlparse(str(source.url))
        parts = [part for part in parsed.path.strip("/").split("/") if part]
        if parsed.hostname not in {"github.com", "www.github.com"} or len(parts) < 2:
            raise SourceError("GitHub repository sources must use github.com/{owner}/{repo}.")
        owner, repo = parts[0], parts[1].removesuffix(".git")
        api_root = f"https://api.github.com/repos/{owner}/{repo}"
        previous_cache = (previous or {}).get("_cache", {})
        if not isinstance(previous_cache, dict):
            previous_cache = {}
        cache: dict[str, dict[str, Any]] = {}
        client = self.client
        close_client = client is None
        if client is None:
            headers = {
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            }
            token = self.token or RuntimeSettings().github_token
            if token:
                headers["Authorization"] = f"Bearer {token}"
            client = httpx.AsyncClient(
                timeout=httpx.Timeout(self.timeout_seconds, connect=min(8.0, self.timeout_seconds)),
                follow_redirects=True,
                headers=headers,
            )
        try:
            repository = await self._get_json(client, f"{api_root}", previous_cache, cache)
            branches, branches_truncated = await self._get_paginated(
                client, f"{api_root}/branches?per_page=100", previous_cache, cache
            )
            tags, tags_truncated = await self._get_paginated(
                client, f"{api_root}/tags?per_page=100", previous_cache, cache
            )
            releases, releases_truncated = await self._get_paginated(
                client, f"{api_root}/releases?per_page=100", previous_cache, cache
            )
            commits, commits_truncated = await self._get_paginated(
                client, f"{api_root}/commits?per_page=20", previous_cache, cache
            )
            if not isinstance(repository, dict):
                raise SourceError("GitHub repository API returned an unexpected payload.")
            head_sha = (
                str(commits[0].get("sha", "")) if commits and isinstance(commits[0], dict) else ""
            )
            previous_head = (previous or {}).get("data", {}).get("head_sha")
            file_changes: list[dict[str, Any]] = []
            compared_commits: list[dict[str, Any]] = []
            if (
                head_sha
                and isinstance(previous_head, str)
                and previous_head
                and previous_head != head_sha
            ):
                comparison = await self._get_json(
                    client,
                    f"{api_root}/compare/{previous_head}...{head_sha}?per_page=100",
                    previous_cache,
                    cache,
                )
                if isinstance(comparison, dict):
                    compared_commits = [
                        _commit_summary(value)
                        for value in comparison.get("commits", [])
                        if isinstance(value, dict)
                    ]
                    file_changes = [
                        _file_summary(value)
                        for value in comparison.get("files", [])
                        if isinstance(value, dict)
                    ]
            elif head_sha:
                commit_detail = await self._get_json(
                    client, f"{api_root}/commits/{head_sha}", previous_cache, cache
                )
                if isinstance(commit_detail, dict):
                    file_changes = [
                        _file_summary(value)
                        for value in commit_detail.get("files", [])
                        if isinstance(value, dict)
                    ]
                    compared_commits = [_commit_summary(commit_detail)]
            latest_release = next(
                (
                    item
                    for item in releases
                    if isinstance(item, dict)
                    and not item.get("draft")
                    and not item.get("prerelease")
                ),
                None,
            )
            version = str(latest_release.get("tag_name")) if latest_release else None
            stable_releases = [
                item
                for item in releases
                if isinstance(item, dict)
                and not item.get("draft")
                and not item.get("prerelease")
                and isinstance(item.get("tag_name"), str)
            ]
            release_comparison: dict[str, Any] | None = None
            if len(stable_releases) > 1:
                newest, previous_release = stable_releases[0], stable_releases[1]
                head_tag = str(newest["tag_name"])
                base_tag = str(previous_release["tag_name"])
                compare_path = (
                    f"{api_root}/compare/{quote(base_tag, safe='')}..."
                    f"{quote(head_tag, safe='')}"
                )
                try:
                    comparison = await self._get_json(
                        client, compare_path, previous_cache, cache
                    )
                    if isinstance(comparison, dict):
                        release_comparison = _release_comparison_summary(
                            comparison,
                            repository_url=str(source.url),
                            base_tag=base_tag,
                            head_tag=head_tag,
                        )
                except SourceError:
                    # Release comparison is supplementary; collector health still reflects
                    # the required repository and release endpoints.
                    release_comparison = {
                        "available": False,
                        "base_tag": base_tag,
                        "head_tag": head_tag,
                    }
            data = {
                "repository": {
                    key: repository.get(key)
                    for key in (
                        "full_name",
                        "description",
                        "html_url",
                        "default_branch",
                        "archived",
                        "visibility",
                        "pushed_at",
                        "license",
                    )
                },
                "branches": [_branch_summary(item) for item in branches if isinstance(item, dict)],
                "tags": [_tag_summary(item) for item in tags if isinstance(item, dict)],
                "releases": [_release_summary(item) for item in releases if isinstance(item, dict)],
                "commits": [_commit_summary(item) for item in commits if isinstance(item, dict)],
                "head_sha": head_sha,
                "head_changes": file_changes,
                "compared_commits": compared_commits,
                "release_comparison": release_comparison,
            }
            serialized_size = len(
                json.dumps(
                    {"data": data, "_cache": cache},
                    sort_keys=True,
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode("utf-8")
            )
            if serialized_size > MAX_COLLECTED_BYTES:
                raise SourceError(
                    "GitHub normalized data and HTTP cache exceed the 18 MB crawl limit."
                )
            return CollectedDocument(
                data=data,
                cache=cache,
                version=version,
                mime_type="application/vnd.github+json",
                metadata={
                    "repository_url": str(source.url),
                    "head_sha": head_sha,
                    "collection_limits": {
                        "pagination_max_pages": self.max_pages,
                        "truncated_endpoints": [
                            name
                            for name, truncated in (
                                ("branches", branches_truncated),
                                ("tags", tags_truncated),
                                ("releases", releases_truncated),
                                ("commits", commits_truncated),
                            )
                            if truncated
                        ],
                    },
                },
            )
        finally:
            if close_client:
                await client.aclose()

    async def _get_json(
        self,
        client: httpx.AsyncClient,
        url: str,
        previous_cache: dict[str, Any],
        cache: dict[str, dict[str, Any]],
    ) -> Any:
        cached = previous_cache.get(url)
        headers: dict[str, str] = {}
        if isinstance(cached, dict) and isinstance(cached.get("etag"), str):
            headers["If-None-Match"] = str(cached["etag"])
        for attempt in range(3):
            try:
                async with client.stream("GET", url, headers=headers) as response:
                    if response.status_code == 304 and isinstance(cached, dict):
                        value = cached.get("value")
                        cache[url] = dict(cached)
                        _ensure_cache_size(cache)
                        return value
                    if response.status_code in {429, 500, 502, 503, 504} and attempt < 2:
                        await asyncio.sleep(min(2.0, _retry_delay(response, attempt)))
                        continue
                    if response.status_code == 403:
                        if response.headers.get("x-ratelimit-remaining") == "0":
                            reset = response.headers.get("x-ratelimit-reset", "unknown")
                            raise SourceError(
                                "GitHub unauthenticated/API rate limit exhausted "
                                f"(reset epoch {reset})."
                            )
                        if response.headers.get("retry-after") and attempt < 2:
                            await asyncio.sleep(min(2.0, _retry_delay(response, attempt)))
                            continue
                    if response.status_code >= 400:
                        raise SourceError(
                            "GitHub API returned HTTP "
                            f"{response.status_code} for {url.rsplit('/', 1)[-1]}."
                        )
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > MAX_JSON_BYTES:
                            raise SourceError(
                                "GitHub API response exceeded the 8 MiB safety limit."
                            )
                    try:
                        value = json.loads(body)
                    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                        raise SourceError("GitHub API returned invalid JSON.") from exc
                    entry: dict[str, Any] = {"value": value}
                    if response.headers.get("etag"):
                        entry["etag"] = response.headers["etag"]
                    next_link = _next_link(response.headers.get("link", ""))
                    if next_link:
                        entry["next"] = next_link
                    cache[url] = entry
                    _ensure_cache_size(cache)
                    return value
            except httpx.HTTPError as exc:
                if attempt == 2:
                    raise SourceError(f"GitHub request failed ({type(exc).__name__}).") from exc
                await asyncio.sleep(0.25 * (2**attempt))
                continue
        raise SourceError("GitHub API retry limit exhausted.")

    async def _get_paginated(
        self,
        client: httpx.AsyncClient,
        url: str,
        previous_cache: dict[str, Any],
        cache: dict[str, dict[str, Any]],
    ) -> tuple[list[Any], bool]:
        values: list[Any] = []
        next_url: str | None = url
        page = 0
        while next_url and page < self.max_pages:
            page += 1
            value = await self._get_json(client, next_url, previous_cache, cache)
            if not isinstance(value, list):
                raise SourceError("GitHub paginated endpoint returned a non-list payload.")
            values.extend(value)
            entry = cache.get(next_url, {})
            next_url = entry.get("next") if isinstance(entry.get("next"), str) else None
            if next_url:
                parsed_next = urlparse(next_url)
                if parsed_next.scheme != "https" or parsed_next.hostname != "api.github.com":
                    raise SourceError("GitHub pagination link pointed outside api.github.com.")
        return values, next_url is not None


def _retry_delay(response: httpx.Response, attempt: int) -> float:
    try:
        return max(0.0, float(response.headers.get("retry-after", "")))
    except ValueError:
        return float(0.25 * (2**attempt))


def _ensure_cache_size(cache: dict[str, dict[str, Any]]) -> None:
    size = len(
        json.dumps(cache, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )
    if size > MAX_COLLECTED_BYTES:
        raise SourceError("GitHub HTTP cache exceeds the 18 MB crawl limit.")


def _next_link(header: str) -> str | None:
    for link in header.split(","):
        match = re.match(r'\s*<([^>]+)>\s*;\s*rel="next"', link)
        if match:
            return match.group(1)
    return None


def _commit_summary(item: dict[str, Any]) -> dict[str, Any]:
    commit = item.get("commit", {}) if isinstance(item.get("commit"), dict) else {}
    author = commit.get("author", {}) if isinstance(commit.get("author"), dict) else {}
    return {
        "sha": item.get("sha"),
        "message": str(commit.get("message", ""))[:2000],
        "author": author.get("name"),
        "date": author.get("date"),
        "url": item.get("html_url"),
    }


def _file_summary(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "filename": item.get("filename"),
        "status": item.get("status"),
        "additions": item.get("additions"),
        "deletions": item.get("deletions"),
        "changes": item.get("changes"),
        "patch": str(item.get("patch", ""))[:6000],
        "blob_url": item.get("blob_url"),
        "raw_url": item.get("raw_url"),
    }


def _branch_summary(item: dict[str, Any]) -> dict[str, Any]:
    commit = item.get("commit", {}) if isinstance(item.get("commit"), dict) else {}
    return {"name": item.get("name"), "sha": commit.get("sha"), "protected": item.get("protected")}


def _tag_summary(item: dict[str, Any]) -> dict[str, Any]:
    commit = item.get("commit", {}) if isinstance(item.get("commit"), dict) else {}
    return {
        "name": item.get("name"),
        "sha": commit.get("sha"),
        "zipball_url": item.get("zipball_url"),
    }


def _release_summary(item: dict[str, Any]) -> dict[str, Any]:
    assets = item.get("assets", []) if isinstance(item.get("assets"), list) else []
    return {
        "tag_name": item.get("tag_name"),
        "name": item.get("name"),
        "published_at": item.get("published_at"),
        "html_url": item.get("html_url"),
        "release_notes": str(item.get("body") or "")[:20_000],
        "prerelease": item.get("prerelease"),
        "draft": item.get("draft"),
        "assets": [
            {
                "name": asset.get("name"),
                "size": asset.get("size"),
                "browser_download_url": asset.get("browser_download_url"),
                "digest": asset.get("digest"),
                "content_type": asset.get("content_type"),
            }
            for asset in assets
            if isinstance(asset, dict)
        ],
    }


def _release_comparison_summary(
    comparison: dict[str, Any], *, repository_url: str, base_tag: str, head_tag: str
) -> dict[str, Any]:
    """Keep a bounded, source-attributed release diff for technical history."""
    files = comparison.get("files", [])
    commits = comparison.get("commits", [])
    normalized_files: list[dict[str, Any]] = []
    if isinstance(files, list):
        for item in files[:150]:
            if not isinstance(item, dict) or not isinstance(item.get("filename"), str):
                continue
            normalized: dict[str, Any] = {
                key: item.get(key)
                for key in ("filename", "status", "additions", "deletions", "changes")
            }
            patch = item.get("patch")
            if isinstance(patch, str):
                normalized["patch"] = patch[:2_000]
            normalized_files.append(normalized)
    normalized_commits: list[dict[str, Any]] = []
    if isinstance(commits, list):
        for item in commits[:100]:
            if not isinstance(item, dict):
                continue
            commit = item.get("commit", {})
            message = commit.get("message") if isinstance(commit, dict) else None
            normalized_commits.append(
                {
                    "sha": item.get("sha"),
                    "url": item.get("html_url"),
                    "message": str(message or "").splitlines()[0][:300],
                }
            )
    owner_repo = urlparse(repository_url).path.strip("/")
    return {
        "available": True,
        "base_tag": base_tag,
        "head_tag": head_tag,
        "compare_url": f"https://github.com/{owner_repo}/compare/{base_tag}...{head_tag}",
        "status": comparison.get("status"),
        "ahead_by": comparison.get("ahead_by"),
        "total_commits": comparison.get("total_commits"),
        "commits": normalized_commits,
        "files": normalized_files,
        "files_truncated": isinstance(files, list) and len(files) > len(normalized_files),
    }
