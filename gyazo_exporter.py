#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
import csv
import errno
import hashlib
import json
import mimetypes
import os
import random
import re
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from getpass import getpass
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

API_URL = "https://gyazo.com/api/internal/images"
MANIFEST_NAME = "manifest.csv"
CHUNK_SIZE = 1024 * 1024
MANIFEST_BATCH_SIZE = 25
MANIFEST_FLUSH_SECONDS = 10
USER_AGENT = "Gyazo-Exporter/3.0"
MAX_ALIAS_LENGTH = 4096
MAX_IN_FLIGHT_FACTOR = 2

MANIFEST_FIELDS = [
    "image_id", "filename", "created_at", "source_url",
    "downloaded_bytes", "sha256", "quality_source", "status", "error",
]


@dataclass(frozen=True)
class Config:
    output_dir: Path
    workers: int = 6
    per_page: int = 100
    timeout: int = 45
    retries: int = 4
    verify: bool = False


class NonRetryableDownloadError(Exception):
    pass


class GyazoRedirectBlocker(HTTPRedirectHandler):
    MAX_REDIRECTS = 5

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urljoin(req.full_url, newurl)
        if not valid_gyazo_url(target):
            raise URLError(f"blocked redirect: {target}")
        try:
            hops = int(req.get_header("X-gyazo-redirect-count", "0"))
        except (TypeError, ValueError):
            hops = self.MAX_REDIRECTS
        if hops >= self.MAX_REDIRECTS:
            raise URLError("redirect limit exceeded")
        redirected = super().redirect_request(req, fp, code, msg, headers, target)
        if redirected is not None:
            redirected.add_header("X-gyazo-redirect-count", str(hops + 1))
            old_host = (urlparse(req.full_url).hostname or "").lower().rstrip(".")
            new_host = (urlparse(target).hostname or "").lower().rstrip(".")
            if old_host != new_host:
                for store_name in ("headers", "unredirected_hdrs"):
                    store = getattr(redirected, store_name, {})
                    for name in list(store):
                        if name.lower() == "cookie":
                            del store[name]
        return redirected


class HTTPRedirectHandlerNoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise URLError(f"blocked redirect: {newurl}")


OPENER = build_opener(GyazoRedirectBlocker())
API_OPENER = build_opener(HTTPRedirectHandlerNoRedirect())


def log(message: str) -> None:
    print(message, flush=True)


def retry_delay(attempt: int, retry_after: str | None = None) -> float:
    if retry_after:
        try:
            return min(60.0, max(0.0, float(retry_after)))
        except ValueError:
            try:
                retry_at = parsedate_to_datetime(retry_after)
                return min(60.0, max(0.0, (retry_at - datetime.now(timezone.utc)).total_seconds()))
            except (TypeError, ValueError, OverflowError):
                pass
    return min(2 ** attempt + random.random(), 30.0)


def decode_alias_id(alias: str) -> dict[str, Any]:
    if len(alias) > MAX_ALIAS_LENGTH:
        return {}
    parts = alias.split(".", 2)
    if len(parts) < 2 or not parts[1] or len(parts[1]) > MAX_ALIAS_LENGTH:
        return {}
    try:
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        decoded = base64.urlsafe_b64decode(payload.encode("ascii"))
        value = json.loads(decoded.decode("utf-8"))
        return value if isinstance(value, dict) else {}
    except (ValueError, UnicodeError, json.JSONDecodeError):
        return {}


def get_image_id(image: dict[str, Any]) -> str | None:
    for key in ("id", "image_id", "short_id"):
        value = image.get(key)
        if not isinstance(value, bool) and isinstance(value, (str, int)) and str(value).strip():
            return str(value).strip()
    alias = image.get("alias_id")
    if isinstance(alias, str):
        payload = decode_alias_id(alias)
        value = payload.get("img") or payload.get("id")
        if not isinstance(value, bool) and isinstance(value, (str, int)) and str(value).strip():
            return str(value).strip()
    return None


def safe_component(value: Any, limit: int = 70) -> str:
    text = str(value or "").strip()
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    text = text[:limit].strip(" .") or "Gyazo"
    stem = text.split(".", 1)[0].upper()
    if stem in {"CON", "PRN", "AUX", "NUL"} or re.fullmatch(r"(COM|LPT)[1-9]", stem):
        text = f"_{text}"
    return text


def parse_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return result if result.tzinfo else result.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def valid_gyazo_url(url: str) -> bool:
    try:
        parsed = urlparse(url)
        if parsed.scheme.lower() != "https" or parsed.username or parsed.password:
            return False
        raw_host = (parsed.hostname or "").lower().rstrip(".")
        if not raw_host or len(raw_host) > 253 or "%" in raw_host:
            return False
        labels = raw_host.split(".")
        normalized: list[str] = []
        for label in labels:
            if not label or len(label) > 63:
                return False
            ace = label.encode("idna").decode("ascii").lower()
            if ace.startswith("xn--"):
                decoded = ace.encode("ascii").decode("idna")
                if decoded.encode("idna").decode("ascii").lower() != ace:
                    return False
            normalized.append(ace)
        host = ".".join(normalized)
        return host == "gyazo.com" or host.endswith(".gyazo.com")
    except (UnicodeError, ValueError):
        return False


def safe_open(request: Request, timeout: int, allow_redirects: bool = True):
    if not valid_gyazo_url(request.full_url):
        raise ValueError("non-gyazo URL")
    opener = API_OPENER if not allow_redirects else OPENER
    return opener.open(request, timeout=timeout)


def api_get_page(page: int, cookie: str, config: Config) -> list[dict[str, Any]]:
    request = Request(
        f"{API_URL}?page={page}&per={config.per_page}",
        headers={
            "Cookie": f"Gyazo_session={cookie}",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    with safe_open(request, config.timeout, allow_redirects=False) as response:
        data = json.loads(response.read().decode("utf-8"))
    if not isinstance(data, list):
        raise RuntimeError(f"bad API payload on page {page}")
    return [entry for entry in data if isinstance(entry, dict)]


def collect_images(cookie: str, config: Config) -> list[dict[str, Any]]:
    images: list[dict[str, Any]] = []
    seen: set[str] = set()
    page = 1
    while True:
        batch = None
        for attempt in range(config.retries + 1):
            try:
                batch = api_get_page(page, cookie, config)
                break
            except HTTPError as exc:
                if exc.code in (401, 403):
                    raise RuntimeError(f"auth failed ({exc.code})") from exc
                if exc.code not in (408, 429, 500, 502, 503, 504) or attempt == config.retries:
                    raise
                delay = retry_delay(attempt, exc.headers.get("Retry-After"))
                log(f"page {page} HTTP {exc.code}; retry in {delay:.1f}s")
                time.sleep(delay)
            except (URLError, TimeoutError, json.JSONDecodeError) as exc:
                if attempt == config.retries:
                    raise RuntimeError(f"page {page}: {exc}") from exc
                time.sleep(retry_delay(attempt))
        if not batch:
            break
        added = 0
        for item in batch:
            identifier = get_image_id(item)
            if identifier and identifier not in seen:
                seen.add(identifier)
                images.append(item)
                added += 1
        print(f"\rLibrary: {len(images)} (page {page})", end="", flush=True)
        if added == 0 or len(batch) < config.per_page:
            break
        page += 1
    log("")
    return images


def download_candidates(image: dict[str, Any], identifier: str) -> list[tuple[str, str]]:
    candidates, seen = [], set()
    for key in ("original_url", "raw_url", "image_url", "url"):
        value = image.get(key)
        if isinstance(value, str) and valid_gyazo_url(value) and value not in seen:
            candidates.append((value, f"api:{key}"))
            seen.add(value)
    standard = f"https://i.gyazo.com/{identifier}.png"
    if standard not in seen:
        candidates.append((standard, "standard"))
        seen.add(standard)
    thumb = image.get("non_cropped_thumb")
    thumb_url = thumb.get("url") if isinstance(thumb, dict) else None
    if isinstance(thumb_url, str) and valid_gyazo_url(thumb_url) and thumb_url not in seen:
        candidates.append((thumb_url, "thumb"))
    return candidates


def extension_from_response(url: str, content_type: str) -> str:
    suffix = Path(urlparse(url).path).suffix.lower()
    if suffix and re.fullmatch(r"\.[a-z0-9]{1,8}", suffix):
        return suffix
    return mimetypes.guess_extension(content_type.split(";")[0].strip()) or ".bin"


def publish_without_overwrite(
    temporary: Path,
    output_dir: Path,
    label: str,
    identifier: str,
    extension: str,
    preferred_filename: str | None = None,
    max_name_attempts: int = 10_000,
) -> Path:
    base = f"{label}_{safe_component(identifier, 100)}"
    suffix = hashlib.sha256(identifier.encode("utf-8")).hexdigest()[:8]

    preferred = None
    if preferred_filename:
        parsed = Path(preferred_filename)
        if parsed.name == preferred_filename and parsed.suffix.lower() == extension.lower():
            preferred = output_dir / parsed.name

    for attempt in range(max_name_attempts):
        if preferred is not None and attempt == 0:
            candidate = preferred
        elif attempt == (1 if preferred is not None else 0):
            candidate = output_dir / f"{base}{extension}"
        else:
            n = attempt if preferred is None else attempt - 1
            name = f"{base}_{suffix}{extension}" if n == 1 else f"{base}_{suffix}_{n}{extension}"
            candidate = output_dir / name

        try:
            os.link(temporary, candidate)
            return candidate
        except FileExistsError:
            continue
        except OSError as exc:
            if exc.errno in (
                errno.EXDEV, errno.EPERM, errno.EACCES,
                errno.ENOTSUP, getattr(errno, "EOPNOTSUPP", errno.ENOTSUP),
            ):
                raise RuntimeError("hard-link publish unsupported") from exc
            raise

    raise RuntimeError(f"filename collision for {identifier}")


def set_file_times(path: Path, created_at: Any) -> None:
    timestamp = parse_timestamp(created_at)
    if not timestamp:
        return
    stamp = timestamp.timestamp()
    os.utime(path, (stamp, stamp))
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes

        class FILETIME(ctypes.Structure):
            _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

        ticks = int((stamp + 11644473600) * 10_000_000)
        ft = FILETIME(ticks & 0xFFFFFFFF, ticks >> 32)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.CreateFileW(str(path), 0x0100, 0x00000007, None, 3, 0x02000000, None)
        if handle != wintypes.HANDLE(-1).value:
            try:
                kernel32.SetFileTime(handle, ctypes.byref(ft), None, ctypes.byref(ft))
            finally:
                kernel32.CloseHandle(handle)
    except (AttributeError, OSError, TypeError):
        pass


def manifest_journal_path(path: Path) -> Path:
    return path.with_name(path.name + ".journal")


def _read_manifest_rows(path: Path, *, journal: bool = False) -> dict[str, dict[str, str]]:
    loaded: dict[str, dict[str, str]] = {}
    if not path.exists():
        return loaded
    encoding = "utf-8" if journal else "utf-8-sig"
    with path.open("r", newline="", encoding=encoding) as handle:
        reader = csv.DictReader(handle)
        expected = set(MANIFEST_FIELDS)
        if reader.fieldnames is None or not expected.issubset(set(reader.fieldnames)):
            return loaded
        for row in reader:
            if None in row or any(row.get(field) is None for field in MANIFEST_FIELDS):
                continue
            identifier = row.get("image_id", "")
            if identifier:
                loaded[identifier] = {field: row.get(field, "") or "" for field in MANIFEST_FIELDS}
    return loaded


def load_manifest(path: Path) -> dict[str, dict[str, str]]:
    loaded = _read_manifest_rows(path)
    journal = manifest_journal_path(path)
    if journal.exists():
        loaded.update(_read_manifest_rows(journal, journal=True))
    return loaded


def append_manifest_updates(path: Path, updates: dict[str, dict[str, str]]) -> None:
    if not updates:
        return
    journal = manifest_journal_path(path)
    needs_header = not journal.exists() or journal.stat().st_size == 0
    with journal.open("a", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=MANIFEST_FIELDS, extrasaction="ignore")
        if needs_header:
            writer.writeheader()
        for identifier in sorted(updates, key=str.casefold):
            writer.writerow(updates[identifier])
        handle.flush()
        os.fsync(handle.fileno())


def write_manifest(path: Path, rows: dict[str, dict[str, str]]) -> None:
    tmp = path.with_suffix(".csv.tmp")
    with tmp.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=MANIFEST_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows[key] for key in sorted(rows, key=str.casefold))
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
    journal = manifest_journal_path(path)
    if journal.exists():
        journal.unlink()


def file_is_complete(output_dir: Path, row: dict[str, str], verify: bool = False) -> bool:
    filename = row.get("filename", "")
    if row.get("status") != "downloaded" or not filename:
        return False
    root = output_dir.resolve()
    candidate = (root / filename).resolve()
    try:
        candidate.relative_to(root)
    except ValueError:
        return False
    if not candidate.is_file() or candidate.stat().st_size <= 0:
        return False
    expected_size = row.get("downloaded_bytes", "")
    if expected_size:
        try:
            parsed_size = int(expected_size)
        except (TypeError, ValueError, OverflowError):
            return False
        if parsed_size <= 0 or candidate.stat().st_size != parsed_size:
            return False
    if verify:
        expected_hash = row.get("sha256", "")
        if not expected_hash:
            return False
        digest = hashlib.sha256()
        with candidate.open("rb") as handle:
            for chunk in iter(lambda: handle.read(CHUNK_SIZE), b""):
                digest.update(chunk)
        return digest.hexdigest().lower() == expected_hash.lower()
    return True


def download_one(
    image: dict[str, Any],
    config: Config,
    previous_row: dict[str, str] | None,
) -> dict[str, str]:
    identifier = get_image_id(image)
    if not identifier:
        return {"image_id": "", "status": "skipped", "error": "missing id"}
    metadata = image.get("metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    label = safe_component(metadata.get("app") or metadata.get("title") or "Gyazo")
    created_at = str(image.get("created_at") or "")
    if previous_row and file_is_complete(config.output_dir, previous_row, config.verify):
        return dict(previous_row)

    errors = []
    candidates = download_candidates(image, identifier)
    first_source_url = candidates[0][0] if candidates else ""
    first_quality_source = candidates[0][1] if candidates else ""
    for url, quality_source in candidates:
        for attempt in range(config.retries + 1):
            temporary = None
            try:
                request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
                with safe_open(request, config.timeout) as response:
                    final_url = response.geturl()
                    if not valid_gyazo_url(final_url):
                        raise NonRetryableDownloadError("outside gyazo domain")
                    content_type = response.headers.get("Content-Type", "")
                    if "text/html" in content_type.lower():
                        raise NonRetryableDownloadError("html response")
                    extension = extension_from_response(final_url, content_type)
                    temporary = config.output_dir / f".{safe_component(identifier, 80)}.{os.getpid()}.{time.time_ns()}.part"
                    digest, total = hashlib.sha256(), 0
                    with temporary.open("wb") as output:
                        while chunk := response.read(CHUNK_SIZE):
                            output.write(chunk)
                            digest.update(chunk)
                            total += len(chunk)
                        output.flush()
                        os.fsync(output.fileno())
                if total == 0:
                    raise NonRetryableDownloadError("empty file")
                preferred = previous_row.get("filename") if previous_row else None
                destination = publish_without_overwrite(
                    temporary, config.output_dir, label, identifier, extension, preferred
                )
                temporary.unlink(missing_ok=True)
                set_file_times(destination, created_at)
                return {
                    "image_id": identifier,
                    "filename": destination.name,
                    "created_at": created_at,
                    "source_url": url,
                    "downloaded_bytes": str(total),
                    "sha256": digest.hexdigest(),
                    "quality_source": quality_source,
                    "status": "downloaded",
                    "error": "",
                }
            except HTTPError as exc:
                errors.append(f"HTTP {exc.code} {url}")
                if exc.code not in (408, 429, 500, 502, 503, 504) or attempt == config.retries:
                    break
                time.sleep(retry_delay(attempt, exc.headers.get("Retry-After")))
            except NonRetryableDownloadError as exc:
                errors.append(f"{exc} ({url})")
                break
            except (URLError, TimeoutError, OSError, ValueError) as exc:
                errors.append(f"{exc} ({url})")
                if attempt == config.retries:
                    break
                time.sleep(retry_delay(attempt))
            finally:
                if temporary and temporary.exists():
                    try:
                        temporary.unlink()
                    except OSError:
                        pass
    return {
        "image_id": identifier,
        "filename": "",
        "created_at": created_at,
        "source_url": first_source_url,
        "downloaded_bytes": "0",
        "sha256": "",
        "quality_source": first_quality_source,
        "status": "failed",
        "error": "; ".join(errors)[-500:],
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Export Gyazo library")
    parser.add_argument("--output", type=Path, default=Path("Gyazo_Export"))
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--per-page", type=int, default=100)
    parser.add_argument("--timeout", type=int, default=45)
    parser.add_argument("--retries", type=int, default=4)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args(argv)
    if not 1 <= args.workers <= 32:
        parser.error("--workers must be 1..32")
    if not 1 <= args.per_page <= 500:
        parser.error("--per-page must be 1..500")
    if args.timeout < 1 or args.retries < 0:
        parser.error("invalid --timeout or --retries")
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    config = Config(args.output, args.workers, args.per_page, args.timeout, args.retries, args.verify)
    cookie = os.environ.get("GYAZO_SESSION", "").strip()
    if not cookie:
        cookie = getpass("Gyazo_session: ").strip()
    if not cookie:
        log("missing cookie")
        return 2

    config.output_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = config.output_dir / MANIFEST_NAME
    rows = load_manifest(manifest_path)
    try:
        images = collect_images(cookie, config)
    except Exception as exc:
        log(f"library fetch failed: {exc}")
        return 1
    finally:
        cookie = ""

    pending = []
    already_done = 0
    for item in images:
        identifier = get_image_id(item)
        if identifier and identifier in rows and file_is_complete(config.output_dir, rows[identifier], config.verify):
            already_done += 1
        else:
            pending.append(item)

    log(f"images: {len(images)} (complete: {already_done})")
    downloaded = skipped = failed = completed = 0
    dirty = 0
    dirty_rows: dict[str, dict[str, str]] = {}
    last_flush = time.monotonic()
    iterator = iter(pending)
    limit = config.workers * MAX_IN_FLIGHT_FACTOR

    pool = ThreadPoolExecutor(max_workers=config.workers)
    in_flight = {}
    interrupted = False
    try:
        for _ in range(min(limit, len(pending))):
            item = next(iterator, None)
            if item is not None:
                future = pool.submit(download_one, item, config, rows.get(get_image_id(item) or ""))
                in_flight[future] = item

        while in_flight:
            done, _ = wait(in_flight, return_when=FIRST_COMPLETED)
            for future in done:
                item = in_flight.pop(future)
                try:
                    result = future.result()
                except Exception as exc:
                    identifier = get_image_id(item) or ""
                    result = {
                        "image_id": identifier,
                        "filename": "",
                        "created_at": str(item.get("created_at") or ""),
                        "source_url": "",
                        "downloaded_bytes": "0",
                        "sha256": "",
                        "quality_source": "",
                        "status": "failed",
                        "error": f"{type(exc).__name__}: {exc}"[-500:],
                    }
                identifier = result.get("image_id", "")
                if identifier:
                    rows[identifier] = result
                    dirty_rows[identifier] = result
                status = result.get("status")
                if status == "downloaded":
                    downloaded += 1
                elif status == "skipped":
                    skipped += 1
                else:
                    failed += 1
                    log(f"\nFAIL {identifier}: {result.get('error', '')}")
                completed += 1
                dirty += 1
                now = time.monotonic()
                if dirty >= MANIFEST_BATCH_SIZE or now - last_flush >= MANIFEST_FLUSH_SECONDS:
                    append_manifest_updates(manifest_path, dirty_rows)
                    dirty_rows.clear()
                    dirty, last_flush = 0, now
                print(
                    f"\r{completed}/{len(pending)} ok={downloaded} fail={failed} skip={skipped}",
                    end="",
                    flush=True,
                )

                next_item = next(iterator, None)
                if next_item is not None:
                    next_future = pool.submit(
                        download_one, next_item, config, rows.get(get_image_id(next_item) or "")
                    )
                    in_flight[next_future] = next_item
    except KeyboardInterrupt:
        interrupted = True
        log("\ninterrupted; saving progress")
        for future in in_flight:
            future.cancel()
        pool.shutdown(wait=False, cancel_futures=True)
        append_manifest_updates(manifest_path, dirty_rows)
        dirty_rows.clear()
        return 130
    finally:
        if not interrupted:
            pool.shutdown(wait=True)

    append_manifest_updates(manifest_path, dirty_rows)
    dirty_rows.clear()
    write_manifest(manifest_path, rows)
    log(f"\ndone: ok={downloaded} cached={already_done} skip={skipped} fail={failed}")
    log(f"manifest: {manifest_path.resolve()}")
    return 0 if failed == 0 and skipped == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
