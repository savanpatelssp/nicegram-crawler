"""Read public iOS release metadata through Apple's App Store lookup endpoint."""

from __future__ import annotations

import json
import re
from typing import Any

import httpx

from nicegram_crawler.core.config.settings import SourceConfig
from nicegram_crawler.core.exceptions import SourceError
from nicegram_crawler.monitoring.collectors.base import CollectedDocument

_APP_ID = re.compile(r"(?:^|/)id(\d+)(?:/|$)")
_API_URL = "https://itunes.apple.com/lookup"


class AppStoreCollector:
    """Collect listing metadata only; this adapter does not fetch an IPA."""

    def __init__(
        self,
        *,
        timeout_seconds: float = 20,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._client = client
        self._timeout = httpx.Timeout(timeout_seconds)

    async def collect(
        self, source: SourceConfig, previous: dict[str, Any] | None = None
    ) -> CollectedDocument:
        match = _APP_ID.search(source.url.path or "")
        if source.url.host != "apps.apple.com" or match is None:
            raise SourceError(
                "App Store source URL must be an apps.apple.com listing with an app ID."
            )

        app_id = match.group(1)
        country = source.options.get("country", "us")
        if not isinstance(country, str) or not re.fullmatch(r"[a-zA-Z]{2}", country):
            raise SourceError("App Store country must be a two-letter country code.")

        cache_key = f"{_API_URL}?id={app_id}&country={country.lower()}"
        prior_cache = (previous or {}).get("_cache", {})
        prior_entry = prior_cache.get(cache_key, {}) if isinstance(prior_cache, dict) else {}
        headers = {"Accept": "application/json", "User-Agent": "Nicegram-Crawler/0.1"}
        if isinstance(prior_entry, dict):
            if isinstance(prior_entry.get("etag"), str):
                headers["If-None-Match"] = prior_entry["etag"]
            if isinstance(prior_entry.get("last_modified"), str):
                headers["If-Modified-Since"] = prior_entry["last_modified"]

        client = self._client or httpx.AsyncClient(
            timeout=self._timeout,
            follow_redirects=False,
            headers={"User-Agent": "Nicegram-Crawler/0.1"},
        )
        close_client = self._client is None
        try:
            async with client.stream(
                "GET",
                _API_URL,
                params={"id": app_id, "country": country.lower()},
                headers=headers,
            ) as response:
                if response.status_code == 304:
                    cached_data = (previous or {}).get("data")
                    if not isinstance(cached_data, dict):
                        raise SourceError("App Store returned 304 without a stored observation.")
                    return CollectedDocument(
                        data=cached_data,
                        cache=prior_cache if isinstance(prior_cache, dict) else {},
                        version=_latest_version(cached_data),
                        mime_type="application/json",
                        metadata={"not_modified": True, "app_id": app_id},
                    )
                if response.status_code != 200:
                    raise SourceError(f"App Store lookup returned HTTP {response.status_code}.")
                content_length = response.headers.get("content-length")
                if (
                    content_length
                    and content_length.isdigit()
                    and int(content_length) > source.max_response_bytes
                ):
                    raise SourceError("App Store response exceeds the configured size limit.")
                chunks: list[bytes] = []
                total = 0
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > source.max_response_bytes:
                        raise SourceError("App Store response exceeds the configured size limit.")
                    chunks.append(chunk)
                try:
                    payload = json.loads(b"".join(chunks))
                except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                    raise SourceError("App Store lookup returned invalid JSON.") from exc
                data = _normalize_lookup(payload, app_id, source.url.unicode_string())
                next_cache = {
                    cache_key: {
                        "etag": response.headers.get("etag"),
                        "last_modified": response.headers.get("last-modified"),
                        "status": 200,
                    }
                }
                return CollectedDocument(
                    data=data,
                    cache=next_cache,
                    version=_latest_version(data),
                    mime_type="application/json",
                    metadata={"app_id": app_id, "country": country.lower()},
                )
        except httpx.TimeoutException as exc:
            raise SourceError("App Store lookup timed out.") from exc
        except httpx.RequestError as exc:
            raise SourceError("App Store lookup failed due to a network error.") from exc
        finally:
            if close_client:
                await client.aclose()


def _normalize_lookup(payload: object, app_id: str, listing_url: str) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise SourceError("App Store lookup returned an unexpected response.")
    results = payload.get("results")
    if not isinstance(results, list) or not results:
        raise SourceError("The configured App Store listing was not found.")
    item = results[0]
    if not isinstance(item, dict) or str(item.get("trackId")) != app_id:
        raise SourceError("App Store lookup returned a different listing.")

    release_version = item.get("version")
    if not isinstance(release_version, str) or not release_version.strip():
        raise SourceError("App Store listing does not provide a release version.")
    version = release_version.strip()
    release_date = item.get("currentVersionReleaseDate")
    track_url = item.get("trackViewUrl")
    release: dict[str, Any] = {
        "name": item.get("trackName") if isinstance(item.get("trackName"), str) else None,
        "tag_name": version,
        "published_at": release_date if isinstance(release_date, str) else None,
        "html_url": track_url if isinstance(track_url, str) else listing_url,
        "assets": [],
        "release_notes": (
            item.get("releaseNotes") if isinstance(item.get("releaseNotes"), str) else None
        ),
        "bundle_id": item.get("bundleId") if isinstance(item.get("bundleId"), str) else None,
        "minimum_os_version": (
            item.get("minimumOsVersion")
            if isinstance(item.get("minimumOsVersion"), str)
            else None
        ),
        "build_number": None,
        "artifact_url": None,
        "artifact_sha256": None,
        "artifact_size": None,
    }
    return {
        "platform": "ios",
        "app_id": app_id,
        "bundle_id": release["bundle_id"],
        "track_name": item.get("trackName") if isinstance(item.get("trackName"), str) else None,
        "listing_url": track_url if isinstance(track_url, str) else listing_url,
        "minimum_os_version": release["minimum_os_version"],
        "latest_version": version,
        "latest_release_date": release["published_at"],
        "release_notes": release["release_notes"],
        "artifact_available": False,
        "releases": [release],
    }


def _latest_version(data: dict[str, Any]) -> str | None:
    version = data.get("latest_version")
    return version if isinstance(version, str) else None
