"""Multi-interface HTTP/HTTPS Turbo Downloader using parallel Range segments."""

from __future__ import annotations

import asyncio
import os
import re
import ssl
import time
import uuid
from pathlib import Path
from typing import Callable
from urllib.parse import unquote, urljoin, urlsplit

from ..config import AppConfig
from ..models import DownloadSegment, DownloadTask, NetworkInterface
from .balancer import LoadBalancer
from .health import InterfaceManager

_SSL_CTX = ssl.create_default_context()


def sanitize_filename(name: str, fallback: str = "download.bin") -> str:
    clean = unquote(name).strip().strip("\"'")
    clean = os.path.basename(clean)
    clean = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", clean)
    clean = clean.strip(". ")
    return clean or fallback


def unique_path(directory: Path, filename: str) -> Path:
    candidate = directory / filename
    if not candidate.exists():
        return candidate
    stem = candidate.stem
    suffix = candidate.suffix
    idx = 1
    while True:
        alt = directory / f"{stem} ({idx}){suffix}"
        if not alt.exists():
            return alt
        idx += 1


async def _read_http_headers(
    reader: asyncio.StreamReader,
) -> tuple[int, dict[str, str]]:
    raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=15.0)
    lines = raw.decode("latin-1").split("\r\n")
    status_parts = lines[0].split(" ", 2)
    status = int(status_parts[1]) if len(status_parts) >= 2 else 0
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return status, headers


async def _iter_http_body(
    reader: asyncio.StreamReader, headers: dict[str, str]
):
    te = headers.get("transfer-encoding", "").lower()
    if "chunked" in te:
        while True:
            size_line = await asyncio.wait_for(reader.readline(), timeout=20.0)
            if not size_line:
                break
            size_hex = size_line.split(b";", 1)[0].strip()
            if not size_hex:
                continue
            chunk_len = int(size_hex, 16)
            if chunk_len == 0:
                # Consume trailing headers
                while True:
                    trailer = await asyncio.wait_for(reader.readline(), timeout=10.0)
                    if not trailer or trailer in (b"\r\n", b"\n"):
                        break
                break
            remaining = chunk_len
            while remaining > 0:
                data = await asyncio.wait_for(
                    reader.read(min(65536, remaining)), timeout=20.0
                )
                if not data:
                    raise EOFError("Unexpected EOF in chunked body")
                remaining -= len(data)
                yield data
            await asyncio.wait_for(reader.readexactly(2), timeout=10.0)
        return

    cl = headers.get("content-length")
    if cl is not None:
        remaining = int(cl)
        while remaining > 0:
            data = await asyncio.wait_for(
                reader.read(min(65536, remaining)), timeout=25.0
            )
            if not data:
                raise EOFError("Connection closed before Content-Length completed")
            remaining -= len(data)
            yield data
        return

    while True:
        data = await asyncio.wait_for(reader.read(65536), timeout=25.0)
        if not data:
            break
        yield data


class TurboDownloader:
    """Downloads files in parallel byte-range segments split across active WAN interfaces."""

    def __init__(
        self,
        config: AppConfig,
        iface_mgr: InterfaceManager,
        balancer: LoadBalancer,
    ) -> None:
        self.config = config
        self.iface_mgr = iface_mgr
        self.balancer = balancer
        self.tasks: dict[str, DownloadTask] = {}
        self._bg_jobs: dict[str, asyncio.Task[None]] = {}
        self._cancel_flags: set[str] = set()

    def list_tasks(self) -> list[dict]:
        items = sorted(
            self.tasks.values(), key=lambda t: t.created_at, reverse=True
        )
        return [t.to_dict() for t in items]

    def get_task(self, task_id: str) -> DownloadTask | None:
        return self.tasks.get(task_id)

    def start_download(
        self,
        url: str,
        threads: int = 8,
        save_dir: str | None = None,
        filename: str | None = None,
    ) -> DownloadTask:
        parsed = urlsplit(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("URL must start with http:// or https://")

        threads = max(1, min(32, int(threads)))
        target_dir = Path(save_dir or self.config.download_dir).expanduser()
        target_dir.mkdir(parents=True, exist_ok=True)

        guessed_name = sanitize_filename(
            filename or os.path.basename(parsed.path) or "download.bin"
        )
        final_path = unique_path(target_dir, guessed_name)

        task_id = uuid.uuid4().hex[:10]
        task = DownloadTask(
            id=task_id,
            url=url,
            filename=final_path.name,
            save_path=str(final_path),
            threads=threads,
            status="queued",
            created_at=time.time(),
        )
        self.tasks[task_id] = task
        job = asyncio.create_task(self._run_task(task, target_dir))
        self._bg_jobs[task_id] = job
        return task

    def cancel_download(self, task_id: str) -> bool:
        task = self.tasks.get(task_id)
        if not task:
            return False
        self._cancel_flags.add(task_id)
        job = self._bg_jobs.get(task_id)
        if job and not job.done():
            job.cancel()
        if task.status in ("queued", "running"):
            task.status = "cancelled"
        return True

    async def _open_http_request(
        self,
        url: str,
        method: str,
        iface: NetworkInterface,
        extra_headers: dict[str, str] | None = None,
        follow_redirects: bool = True,
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter, int, dict[str, str], str]:
        current_url = url
        for _ in range(6):
            parts = urlsplit(current_url)
            is_https = parts.scheme == "https"
            host = parts.hostname
            if not host:
                raise ValueError(f"Invalid URL: {current_url}")
            port = parts.port or (443 if is_https else 80)
            path = parts.path or "/"
            if parts.query:
                path = f"{path}?{parts.query}"

            reader, writer = await self.iface_mgr.open_bound_connection(
                iface,
                host,
                port,
                timeout=max(6.0, self.config.connect_timeout_sec),
                ssl_ctx=_SSL_CTX if is_https else None,
                server_hostname=host,
            )
            try:
                host_hdr = host if (port in (80, 443)) else f"{host}:{port}"
                req_lines = [
                    f"{method} {path} HTTP/1.1",
                    f"Host: {host_hdr}",
                    "User-Agent: DoubleWiFi-Turbo/1.0",
                    "Accept: */*",
                    "Connection: close",
                ]
                if extra_headers:
                    for k, v in extra_headers.items():
                        req_lines.append(f"{k}: {v}")
                req_bytes = ("\r\n".join(req_lines) + "\r\n\r\n").encode("latin-1")
                writer.write(req_bytes)
                await writer.drain()

                status, headers = await _read_http_headers(reader)
                if follow_redirects and status in (301, 302, 303, 307, 308):
                    loc = headers.get("location")
                    writer.close()
                    if not loc:
                        raise ValueError("Redirect without Location header")
                    current_url = urljoin(current_url, loc)
                    continue
                return reader, writer, status, headers, current_url
            except Exception:
                writer.close()
                raise

        raise ValueError("Too many HTTP redirects")

    def _active_interfaces(self) -> list[NetworkInterface]:
        ifaces = [
            i
            for i in self.iface_mgr.get_interfaces()
            if i.is_routable and i.role == "active"
        ]
        if not ifaces:
            ifaces = [
                i
                for i in self.iface_mgr.get_interfaces()
                if i.is_routable and i.role != "disabled"
            ]
        return ifaces

    async def _probe_download(
        self, url: str, iface: NetworkInterface
    ) -> tuple[str, int, bool, str | None]:
        # Probe with GET Range: bytes=0-0 (widely supported, reveals Content-Range + final URL)
        reader, writer, status, headers, final_url = await self._open_http_request(
            url, "GET", iface, extra_headers={"Range": "bytes=0-0"}
        )
        writer.close()

        filename = None
        cd = headers.get("content-disposition", "")
        m = re.search(r"filename\*=UTF-8''([^;\r\n]+)", cd, re.I) or re.search(
            r'filename="?([^";\r\n]+)"?', cd, re.I
        )
        if m:
            filename = sanitize_filename(m.group(1))
        else:
            path_name = os.path.basename(urlsplit(final_url).path)
            if path_name:
                filename = sanitize_filename(path_name)

        if status == 206:
            cr = headers.get("content-range", "")
            m_tot = re.search(r"/(\d+)$", cr)
            total = int(m_tot.group(1)) if m_tot else 0
            return final_url, total, total > 0, filename

        cl = headers.get("content-length")
        total = int(cl) if cl and cl.isdigit() else 0
        supports_range = headers.get("accept-ranges", "").lower() == "bytes" and total > 0
        return final_url, total, supports_range, filename

    async def _run_task(self, task: DownloadTask, target_dir: Path) -> None:
        task.status = "running"
        part_path = Path(task.save_path + ".dwpart")
        file_lock = asyncio.Lock()
        speed_task: asyncio.Task[None] | None = None

        async def track_speed() -> None:
            prev_bytes = 0
            prev_t = time.monotonic()
            while task.status == "running":
                await asyncio.sleep(0.5)
                now = time.monotonic()
                dt = max(0.1, now - prev_t)
                cur = task.downloaded_bytes
                task.speed_bps = max(0.0, (cur - prev_bytes) / dt)
                prev_bytes = cur
                prev_t = now

        try:
            candidates = self.balancer.pick_candidates(
                self.iface_mgr.get_interfaces(),
                strategy=self.config.strategy,
                auto_failover=True,
            )
            if not candidates:
                raise ConnectionError("No active network interface available for download.")

            final_url, total_bytes, supports_range, probed_name = await self._probe_download(
                task.url, candidates[0]
            )
            if probed_name:
                final_path = unique_path(target_dir, probed_name)
                task.filename = final_path.name
                task.save_path = str(final_path)
                part_path = Path(task.save_path + ".dwpart")

            task.total_bytes = total_bytes
            task.supports_range = supports_range and total_bytes >= 256 * 1024

            if task.supports_range:
                num_segs = min(task.threads, max(1, total_bytes // (128 * 1024)))
                chunk_size = total_bytes // num_segs
                segs: list[DownloadSegment] = []
                for idx in range(num_segs):
                    s = idx * chunk_size
                    e = (total_bytes - 1) if idx == num_segs - 1 else (s + chunk_size - 1)
                    segs.append(DownloadSegment(index=idx, start=s, end=e))
                task.segments = segs
            else:
                task.segments = [DownloadSegment(index=0, start=0, end=max(0, total_bytes - 1))]

            # Pre-create .dwpart file
            with open(part_path, "wb") as fh:
                if total_bytes > 0:
                    fh.truncate(total_bytes)

            speed_task = asyncio.create_task(track_speed())

            with open(part_path, "r+b") as fh:
                await self._download_segments(
                    task, final_url, fh, file_lock
                )

            if task.id in self._cancel_flags:
                raise asyncio.CancelledError()

            os.replace(part_path, task.save_path)
            task.status = "completed"
            task.speed_bps = 0.0
            task.completed_at = time.time()
        except asyncio.CancelledError:
            task.status = "cancelled"
            task.speed_bps = 0.0
            if part_path.exists():
                try:
                    part_path.unlink()
                except OSError:
                    pass
        except Exception as exc:
            task.status = "failed"
            task.error = str(exc)
            task.speed_bps = 0.0
        finally:
            if speed_task:
                speed_task.cancel()
                await asyncio.gather(speed_task, return_exceptions=True)

    async def _download_segments(
        self,
        task: DownloadTask,
        url: str,
        fh,
        file_lock: asyncio.Lock,
    ) -> None:
        active_ifaces = self._active_interfaces()
        if not active_ifaces:
            raise ConnectionError("No active interfaces")

        # Build weighted interface schedule for distributing segments proportionally
        weighted_ring: list[NetworkInterface] = []
        for iface in active_ifaces:
            weighted_ring.extend([iface] * max(1, min(10, iface.weight)))

        async def run_segment(seg: DownloadSegment, initial_iface: NetworkInterface) -> None:
            seg.status = "running"
            iface_pool = [initial_iface] + [i for i in active_ifaces if i.id != initial_iface.id]
            attempt = 0

            while attempt < 5:
                if task.id in self._cancel_flags:
                    raise asyncio.CancelledError()

                cur_ifaces = self._active_interfaces() or iface_pool
                iface = (
                    initial_iface
                    if attempt == 0 and initial_iface in cur_ifaces
                    else cur_ifaces[attempt % len(cur_ifaces)]
                )
                seg.interface_id = iface.id
                resume_from = seg.start + seg.downloaded
                extra = (
                    {"Range": f"bytes={resume_from}-{seg.end}"}
                    if task.supports_range
                    else None
                )

                writer: asyncio.StreamWriter | None = None
                try:
                    reader, writer, status, headers, _ = await self._open_http_request(
                        url, "GET", iface, extra_headers=extra
                    )
                    if status not in (200, 206):
                        raise ConnectionError(f"HTTP {status}")
                    if task.supports_range and status != 206 and resume_from > 0:
                        raise ConnectionError("Server ignored Range on retry")

                    t0 = time.monotonic()
                    bytes_in_attempt = 0
                    async for chunk in _iter_http_body(reader, headers):
                        if task.id in self._cancel_flags:
                            raise asyncio.CancelledError()
                        offset = seg.start + seg.downloaded
                        async with file_lock:
                            fh.seek(offset)
                            fh.write(chunk)
                        n = len(chunk)
                        seg.downloaded += n
                        bytes_in_attempt += n
                        task.downloaded_bytes += n
                        task.per_interface_bytes[iface.id] = (
                            task.per_interface_bytes.get(iface.id, 0) + n
                        )
                        self.iface_mgr.record_proxy_bytes(iface.id, rx_bytes=n)
                        dt = max(0.1, time.monotonic() - t0)
                        seg.speed_bps = bytes_in_attempt / dt

                    seg.status = "completed"
                    seg.speed_bps = 0.0
                    return
                except asyncio.CancelledError:
                    raise
                except Exception:
                    attempt += 1
                    await asyncio.sleep(0.4 * attempt)
                finally:
                    if writer is not None:
                        try:
                            writer.close()
                        except Exception:
                            pass

            seg.status = "failed"
            raise ConnectionError(f"Segment {seg.index} failed after retries")

        coros = [
            run_segment(seg, weighted_ring[idx % len(weighted_ring)])
            for idx, seg in enumerate(task.segments)
        ]
        await asyncio.gather(*coros)
