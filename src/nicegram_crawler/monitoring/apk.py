"""Bounded APK download, hashing, ZIP inventory, and optional metadata tooling."""

import hashlib
import os
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from nicegram_crawler.core.exceptions import SourceError

ALLOWED_DOWNLOAD_HOSTS = {
    "github.com",
    "release-assets.githubusercontent.com",
    "objects.githubusercontent.com",
}
MAX_ZIP_ENTRIES = 100_000
MAX_TOTAL_UNCOMPRESSED = 2_000_000_000


@dataclass(frozen=True, slots=True)
class APKInspection:
    path: str
    sha256: str
    size_bytes: int
    package_name: str | None
    version_name: str | None
    version_code: int | None
    manifest_format: str
    manifest_permissions: tuple[str, ...]
    resource_files: tuple[str, ...]
    asset_files: tuple[str, ...]
    dex_files: tuple[str, ...]
    native_libraries: tuple[str, ...]
    tools: dict[str, str | None]
    signing_certificate_sha256: str | None = None
    tool_output: dict[str, str] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "package_name": self.package_name,
            "version_name": self.version_name,
            "version_code": self.version_code,
            "manifest_format": self.manifest_format,
            "manifest_permissions": list(self.manifest_permissions),
            "resource_count": len(self.resource_files),
            "resource_files": list(self.resource_files),
            "asset_count": len(self.asset_files),
            "asset_files": list(self.asset_files),
            "dex_files": list(self.dex_files),
            "native_libraries": list(self.native_libraries),
            "tools": self.tools,
            "signing_certificate_sha256": self.signing_certificate_sha256,
            "tool_output": self.tool_output or {},
        }


def inspect_apk(path: Path, *, run_optional_tools: bool = True) -> APKInspection:
    """Inspect a local APK without extracting or executing its contents."""
    if path.is_symlink():
        raise SourceError("APK path must refer to a regular, non-symlink file.")
    candidate = path.resolve(strict=True)
    if not candidate.is_file():
        raise SourceError("APK path must refer to a regular, non-symlink file.")
    size = candidate.stat().st_size
    if size <= 0 or size > 1_073_741_824:
        raise SourceError("APK size must be between 1 byte and 1 GiB.")
    digest = _sha256(candidate)
    try:
        with zipfile.ZipFile(candidate) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_ZIP_ENTRIES:
                raise SourceError("APK contains too many ZIP entries to inspect safely.")
            if sum(info.file_size for info in infos) > MAX_TOTAL_UNCOMPRESSED:
                raise SourceError("APK declared uncompressed content exceeds the safety limit.")
            names = [_safe_member_name(info.filename) for info in infos]
            if len(names) != len(set(names)):
                raise SourceError("APK contains duplicate ZIP member names.")
            if any((info.external_attr >> 16) & 0o170000 == 0o120000 for info in infos):
                raise SourceError("APK contains a symbolic-link ZIP entry.")
            files = [name for name, info in zip(names, infos, strict=True) if not info.is_dir()]
            manifest_format, package, version_name, version_code, permissions = _manifest(archive)
            resources = tuple(sorted(name for name in files if name.startswith("res/")))
            assets = tuple(sorted(name for name in files if name.startswith("assets/")))
            dex = tuple(sorted(name for name in files if name.endswith(".dex")))
            native = tuple(
                sorted(name for name in files if name.startswith("lib/") and name.endswith(".so"))
            )
    except zipfile.BadZipFile as exc:
        raise SourceError("The downloaded artifact is not a valid APK ZIP archive.") from exc
    tools = {
        name: shutil.which(name)
        for name in ("apkanalyzer", "aapt", "aapt2", "apksigner", "apktool", "jadx", "keytool")
    }
    tool_output: dict[str, str] = {}
    certificate = None
    if run_optional_tools:
        if tools["apkanalyzer"]:
            for operation in ("application-id", "version-name", "version-code"):
                output = _run_tool(
                    [str(tools["apkanalyzer"]), "manifest", operation, str(candidate)]
                )
                if output:
                    tool_output[f"apkanalyzer_{operation}"] = output[:2_000]
                    if operation == "application-id" and package is None:
                        package = output.strip()
                    elif operation == "version-name" and version_name is None:
                        version_name = output.strip()
                    elif operation == "version-code" and version_code is None:
                        try:
                            version_code = int(output.strip())
                        except ValueError:
                            pass
        if tools["aapt"]:
            output = _run_tool([str(tools["aapt"]), "dump", "badging", str(candidate)])
            if output:
                tool_output["aapt"] = output[:20_000]
        if tools["apksigner"]:
            output = _run_tool([str(tools["apksigner"]), "verify", "--print-certs", str(candidate)])
            if output:
                tool_output["apksigner"] = output[:20_000]
                marker = "Signer #1 certificate SHA-256 digest:"
                for line in output.splitlines():
                    if marker in line:
                        certificate = line.split(marker, 1)[1].strip().replace(":", "").lower()
                        break
    return APKInspection(
        path=str(candidate),
        sha256=digest,
        size_bytes=size,
        package_name=package,
        version_name=version_name,
        version_code=version_code,
        manifest_format=manifest_format,
        manifest_permissions=permissions,
        resource_files=resources,
        asset_files=assets,
        dex_files=dex,
        native_libraries=native,
        tools=tools,
        signing_certificate_sha256=certificate,
        tool_output=tool_output,
    )


async def download_official_apk(
    url: str,
    destination_dir: Path,
    *,
    max_bytes: int = 268_435_456,
    expected_sha256: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> Path:
    """Stream a verified GitHub release APK to a private temporary directory."""
    if max_bytes < 1024 or max_bytes > 1_073_741_824:
        raise ValueError("max_bytes must be between 1 KiB and 1 GiB.")
    parsed = urlparse(url)
    if (
        parsed.scheme != "https"
        or parsed.hostname not in ALLOWED_DOWNLOAD_HOSTS
        or parsed.username is not None
        or parsed.password is not None
        or parsed.port not in {None, 443}
    ):
        raise SourceError("APK downloads are restricted to official GitHub release asset hosts.")
    if parsed.hostname == "github.com" and "/releases/download/" not in parsed.path:
        raise SourceError("APK download URL must identify a versioned GitHub release asset.")
    own_client = client is None
    if client is None:
        client = httpx.AsyncClient(
            timeout=httpx.Timeout(45.0, connect=10.0), follow_redirects=False
        )
    destination_dir.mkdir(parents=True, exist_ok=True)
    temporary_root = Path(tempfile.mkdtemp(prefix="nicegram-apk-", dir=destination_dir))
    (temporary_root / ".nicegram-crawler-apk-tmp").write_text(
        "temporary artifact\n", encoding="utf-8"
    )
    current_url = url
    try:
        for redirect in range(6):
            parsed_current = urlparse(current_url)
            if (
                parsed_current.scheme != "https"
                or parsed_current.hostname not in ALLOWED_DOWNLOAD_HOSTS
                or parsed_current.username is not None
                or parsed_current.password is not None
                or parsed_current.port not in {None, 443}
            ):
                raise SourceError("APK redirect points to an unapproved host.")
            async with client.stream(
                "GET", current_url, headers={"User-Agent": "NicegramCrawler/0.1"}
            ) as response:
                if response.status_code in {301, 302, 303, 307, 308}:
                    location = response.headers.get("location")
                    if not location or redirect == 5:
                        raise SourceError("APK download exceeded the redirect limit.")
                    current_url = str(response.url.join(location))
                    continue
                if response.status_code >= 400:
                    raise SourceError(f"Official APK host returned HTTP {response.status_code}.")
                length = response.headers.get("content-length")
                if length and int(length) > max_bytes:
                    raise SourceError(f"APK exceeds configured download limit ({max_bytes} bytes).")
                part_path = temporary_root / "artifact.part"
                digest = hashlib.sha256()
                count = 0
                with part_path.open("xb") as output:
                    async for chunk in response.aiter_bytes():
                        count += len(chunk)
                        if count > max_bytes:
                            raise SourceError(
                                f"APK exceeds configured download limit ({max_bytes} bytes)."
                            )
                        digest.update(chunk)
                        output.write(chunk)
                    output.flush()
                    os.fsync(output.fileno())
                actual = digest.hexdigest()
                if expected_sha256 and actual.lower() != expected_sha256.lower().removeprefix(
                    "sha256:"
                ):
                    raise SourceError(
                        "Downloaded APK SHA-256 does not match GitHub release metadata."
                    )
                destination = temporary_root / "artifact.apk"
                part_path.replace(destination)
                return destination
        raise SourceError("APK download did not complete.")
    except Exception:
        shutil.rmtree(temporary_root, ignore_errors=True)
        raise
    finally:
        if own_client:
            await client.aclose()


async def get_cached_official_apk(
    url: str,
    cache_dir: Path,
    *,
    expected_sha256: str,
    max_bytes: int = 268_435_456,
    client: httpx.AsyncClient | None = None,
) -> Path:
    """Return a hash-verified cached artifact or download it once into the cache."""
    normalized_digest = expected_sha256.lower().removeprefix("sha256:")
    if len(normalized_digest) != 64 or any(
        character not in "0123456789abcdef" for character in normalized_digest
    ):
        raise SourceError("A complete official SHA-256 digest is required for APK caching.")
    cache_dir.mkdir(parents=True, exist_ok=True)
    cached_path = cache_dir / f"{normalized_digest}.apk"
    if cached_path.is_symlink():
        raise SourceError("Cached APK path must not be a symbolic link.")
    if cached_path.is_file():
        size = cached_path.stat().st_size
        if 0 < size <= max_bytes and _sha256(cached_path) == normalized_digest:
            return cached_path

    downloaded = await download_official_apk(
        url,
        cache_dir,
        max_bytes=max_bytes,
        expected_sha256=normalized_digest,
        client=client,
    )
    descriptor, temporary_name = tempfile.mkstemp(prefix=".apk-cache-", dir=cache_dir)
    os.close(descriptor)
    temporary_path = Path(temporary_name)
    try:
        shutil.copyfile(downloaded, temporary_path)
        if _sha256(temporary_path) != normalized_digest:
            raise SourceError("Cached APK failed its SHA-256 verification.")
        os.replace(temporary_path, cached_path)
        return cached_path
    finally:
        temporary_path.unlink(missing_ok=True)
        cleanup_download(downloaded)


def cleanup_download(path: Path) -> None:
    """Remove only the private temporary directory created for one APK download."""
    parent = path.resolve().parent
    marker = parent / ".nicegram-crawler-apk-tmp"
    if parent.name.startswith("nicegram-apk-") and marker.is_file():
        shutil.rmtree(parent, ignore_errors=True)


def _manifest(
    archive: zipfile.ZipFile,
) -> tuple[str, str | None, str | None, int | None, tuple[str, ...]]:
    try:
        info = archive.getinfo("AndroidManifest.xml")
    except KeyError:
        return "missing", None, None, None, ()
    if info.file_size > 2_000_000:
        return "too_large", None, None, None, ()
    raw = archive.read(info)
    if not raw.lstrip().startswith(b"<"):
        return "binary_android_xml", None, None, None, ()
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return "invalid_text_xml", None, None, None, ()
    android_ns = "{http://schemas.android.com/apk/res/android}"
    version_code = root.attrib.get(f"{android_ns}versionCode")
    permissions = tuple(
        sorted(
            element.attrib.get(f"{android_ns}name", "")
            for element in root.findall("uses-permission")
            if element.attrib.get(f"{android_ns}name")
        )
    )
    try:
        parsed_code = int(version_code) if version_code else None
    except ValueError:
        parsed_code = None
    return (
        "text_xml",
        root.attrib.get("package"),
        root.attrib.get(f"{android_ns}versionName"),
        parsed_code,
        permissions,
    )


def _safe_member_name(name: str) -> str:
    normalized = name.replace("\\", "/")
    parts = normalized.split("/")
    if normalized.startswith("/") or any(part in {".", ".."} for part in parts):
        raise SourceError("APK contains an unsafe ZIP member path.")
    return normalized


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _run_tool(command: list[str]) -> str | None:
    try:
        result = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
            env={"PATH": os.environ.get("PATH", ""), "LANG": "C"},
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    output = result.stdout or result.stderr
    return output if result.returncode == 0 else None
