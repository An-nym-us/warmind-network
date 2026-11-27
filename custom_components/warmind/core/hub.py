"""Find and download model files from Hugging Face.

THIS IS THE ONLY CODE IN WARMIND NETWORK THAT TALKS TO THE INTERNET.

It runs only when an administrator searches or presses Download in the
panel. The only thing sent out is the search text and the name of the file
being fetched. Every download is checked against the SHA-256 checksum that
Hugging Face publishes for it before the file is put in place.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote, urljoin, urlsplit

import aiohttp

HUB_URL = "https://huggingface.co"
CHUNK = 4 * 1024 * 1024
MAX_JSON_BYTES = 8 * 1024 * 1024  # a file listing is a few hundred KB at most
MAX_REDIRECTS = 5
# Hugging Face hands big files to its download servers by redirect. Only
# follow a redirect that stays on one of these domains, over HTTPS.
TRUSTED_DOMAINS = ("huggingface.co", "hf.co")

_REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95}$")
_FILE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,200}\.gguf$")
_SPLIT_PART = re.compile(r"-\d{5}-of-\d{5}\.gguf$")
_QUANT = re.compile(r"[.-]((?:I?Q\d[A-Za-z0-9_]*)|B?F16|F32)\.gguf$", re.IGNORECASE)

RunBlocking = Callable[..., Awaitable[Any]]


class HubError(Exception):
    """Something went wrong talking to Hugging Face, or a check failed."""


@dataclass
class ModelFile:
    path: str  # path inside the repository
    name: str  # file name it is saved under
    size: int
    sha256: str | None
    quant: str  # "Q4_K_M", "Q8_0", ... or "" if the name does not say


def check_repo(repo: str) -> str:
    if not _REPO.match(repo) or ".." in repo:
        raise HubError(f"'{repo}' is not a valid repository name (expected owner/name).")
    return repo


def safe_file_name(path: str) -> str:
    """The name a repository file is saved under. Never contains a folder,
    so a crafted path cannot write outside the models folder."""
    name = PurePosixPath(path).name
    if not _FILE_NAME.match(name) or ".." in path:
        raise HubError(f"'{path}' is not a usable .gguf file name.")
    return name


class HubClient:
    def __init__(self, session: aiohttp.ClientSession, base_url: str = HUB_URL) -> None:
        self._session = session
        self._base = base_url.rstrip("/")
        self._base_host = urlsplit(self._base).hostname

    def _redirect_allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if host == self._base_host and parts.scheme == urlsplit(self._base).scheme:
            return True
        return parts.scheme == "https" and any(
            host == domain or host.endswith("." + domain) for domain in TRUSTED_DOMAINS
        )

    async def _open(
        self,
        url: str,
        *,
        params: dict | None = None,
        headers: dict | None = None,
        timeout: aiohttp.ClientTimeout,
    ) -> aiohttp.ClientResponse:
        """GET ``url``, following redirects ourselves so each hop can be checked.

        The caller must release the response.
        """
        for _hop in range(MAX_REDIRECTS + 1):
            response = await self._session.get(
                url, params=params, headers=headers, timeout=timeout, allow_redirects=False
            )
            if response.status not in (301, 302, 303, 307, 308):
                return response
            target = response.headers.get("Location", "")
            response.release()
            url = urljoin(url, target)
            params = None  # a redirect address is complete as given
            if not self._redirect_allowed(url):
                raise HubError(
                    "Hugging Face redirected to an address outside huggingface.co, "
                    "which Warmind Network does not follow."
                )
        raise HubError("Too many redirects.")

    async def _get_json(self, path: str, params: dict | None = None) -> Any:
        try:
            response = await self._open(
                f"{self._base}{path}", params=params, timeout=aiohttp.ClientTimeout(total=30)
            )
            async with response:
                if response.status == 404:
                    raise HubError("Not found on Hugging Face.")
                if response.status in (401, 403):
                    raise HubError("That repository needs a Hugging Face login, which is not supported.")
                if response.status >= 400:
                    raise HubError(f"Hugging Face returned an error ({response.status}).")
                # Read the whole answer, but give up if it grows past the limit.
                body = bytearray()
                async for chunk in response.content.iter_chunked(64 * 1024):
                    body += chunk
                    if len(body) > MAX_JSON_BYTES:
                        raise HubError("The answer from Hugging Face was unexpectedly large.")
                return json.loads(body)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise HubError(f"Could not reach Hugging Face: {err!r}") from err

    async def search(self, query: str, limit: int = 20) -> list[dict]:
        """Repositories that contain GGUF files, most downloaded first."""
        query = query.strip()[:100]
        if not query:
            return []
        data = await self._get_json(
            "/api/models",
            {
                "search": query,
                "filter": "gguf",
                "sort": "downloads",
                "direction": "-1",
                "limit": str(limit),
            },
        )
        results = []
        for item in data if isinstance(data, list) else []:
            repo = item.get("id")
            if isinstance(repo, str) and _REPO.match(repo):
                results.append(
                    {
                        "repo": repo,
                        "downloads": int(item.get("downloads") or 0),
                        "likes": int(item.get("likes") or 0),
                    }
                )
        return results

    async def files(self, repo: str) -> dict:
        """The model files in a repository, smallest first.

        Leaves out vision add-on files ("mmproj") and models that are split
        over several files, which this downloader does not handle.
        """
        check_repo(repo)
        data = await self._get_json(
            f"/api/models/{repo}/tree/main", {"recursive": "true"}
        )
        found: list[ModelFile] = []
        skipped = 0
        for entry in data if isinstance(data, list) else []:
            path = entry.get("path", "")
            if entry.get("type") != "file" or not path.lower().endswith(".gguf"):
                continue
            if "mmproj" in path.lower() or _SPLIT_PART.search(path):
                skipped += 1
                continue
            try:
                name = safe_file_name(path)
            except HubError:
                skipped += 1
                continue
            lfs = entry.get("lfs") or {}
            quant = _QUANT.search(name)
            found.append(
                ModelFile(
                    path=path,
                    name=name,
                    size=int(lfs.get("size") or entry.get("size") or 0),
                    sha256=lfs.get("oid"),
                    quant=quant.group(1).upper() if quant else "",
                )
            )
        found.sort(key=lambda f: f.size)
        return {"repo": repo, "files": [asdict(f) for f in found], "skipped": skipped}

    async def find_file(self, repo: str, path: str) -> ModelFile:
        listing = await self.files(repo)
        for item in listing["files"]:
            if item["path"] == path:
                return ModelFile(**item)
        raise HubError(f"{path} is not a downloadable model file in {repo}.")

    async def download(
        self,
        repo: str,
        file: ModelFile,
        folder: Path,
        on_progress: Callable[[int], None],
        run_blocking: RunBlocking,
    ) -> Path:
        """Download ``file`` into ``folder`` and return the finished path.

        Data goes to "<name>.part" first. If the download stops, the next
        attempt continues where it left off. The file only gets its real name
        after its size and SHA-256 checksum have been verified.
        """
        check_repo(repo)
        target = folder / safe_file_name(file.path)
        part = target.with_name(target.name + ".part")
        hasher = hashlib.sha256()

        def prepare() -> int:
            folder.mkdir(parents=True, exist_ok=True)
            have = part.stat().st_size if part.exists() else 0
            if have > file.size or have == 0:
                part.unlink(missing_ok=True)
                return 0
            with part.open("rb") as existing:  # re-hash what we already have
                while chunk := existing.read(CHUNK):
                    hasher.update(chunk)
            return have

        done = await run_blocking(prepare)
        on_progress(done)
        url = f"{self._base}/{repo}/resolve/main/{quote(file.path)}"
        headers = {"Range": f"bytes={done}-"} if done else {}
        handle = None
        too_big = False
        # Data arrives in small pieces. Collect them here and write to disk a
        # few megabytes at a time, so a 20 GB file is not 300,000 tiny writes.
        buffer = bytearray()

        def write(chunk: bytes) -> None:
            handle.write(chunk)
            hasher.update(chunk)

        async def flush() -> int:
            data = bytes(buffer)
            buffer.clear()
            await run_blocking(write, data)
            return len(data)

        try:
            if done < file.size:
                response = await self._open(
                    url,
                    headers=headers,
                    timeout=aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=120),
                )
                async with response:
                    if response.status == 200 and done:
                        # The server ignored our "continue from here": start over.
                        done = 0
                        hasher = hashlib.sha256()
                        await run_blocking(part.unlink, True)
                    elif response.status not in (200, 206):
                        raise HubError(f"Download failed ({response.status}).")
                    handle = await run_blocking(part.open, "ab")
                    async for chunk in response.content.iter_chunked(CHUNK):
                        buffer += chunk
                        if done + len(buffer) > file.size:
                            # More data than the file is supposed to have:
                            # stop before it fills the disk.
                            buffer.clear()
                            too_big = True
                            break
                        on_progress(done + len(buffer))
                        if len(buffer) >= CHUNK:
                            done += await flush()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise HubError(f"Download interrupted: {err!r}. Start it again to continue.") from err
        finally:
            # Also runs when the download is cancelled: keep what arrived so
            # the next attempt can continue from there.
            if handle is not None:
                if buffer:
                    done += await flush()
                await run_blocking(handle.close)

        if too_big:
            await run_blocking(part.unlink, True)
            raise HubError("The server sent more data than the file should have. Deleted it.")
        if done != file.size:
            raise HubError("Download ended early. Start it again to continue.")
        if file.sha256 and hasher.hexdigest() != file.sha256:
            await run_blocking(part.unlink, True)
            raise HubError("Checksum did not match, so the file was deleted. Try again.")
        await run_blocking(part.replace, target)
        return target
