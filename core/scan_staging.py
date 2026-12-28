"""Overlap writing private image files with acquisition of the next scan."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import time

from core.image_store import ScanPage, stage_scan_image


class ScanStaging:
    """Use the returned page copies for a checkpoint inside this context.

    The scanner remains the owner of the original list and all recovery files.
    Only immutable Base64 strings are passed to the writer thread.
    """

    def __init__(self, enabled=True):
        self._enabled = enabled
        self._folder = self._pool = None
        self._seen = 0
        self._failed = False
        self._jobs = {}

    def __enter__(self):
        if self._enabled:
            try:
                self._folder = tempfile.TemporaryDirectory(prefix='gdscan-')
                self._root = Path(self._folder.name).resolve()
                self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix='scan-store')
            except (OSError, RuntimeError):
                self._enabled = False
        return self

    def _write(self, encoded):
        if not self._failed:
            try:
                return stage_scan_image(self._root, encoded)
            except (OSError, MemoryError, RuntimeError):
                # Do not keep retrying a full disk or retain large tracebacks
                # for every queued face. The checkpoint still has the originals.
                self._failed = True
            except ValueError:
                pass  # Let normal project validation handle this image.
        return None

    def push(self, pages):
        """Receive cumulative ordered notifications without waiting for disk I/O."""
        if not self._enabled or self._pool is None or self._failed:
            return
        for page in pages[self._seen:]:
            for part in (page, page.get('raw_scan')):
                if not isinstance(part, dict):
                    continue
                encoded = part.get('image')
                if isinstance(encoded, str) and id(encoded) not in self._jobs:
                    try:
                        self._jobs[id(encoded)] = self._pool.submit(self._write, encoded)
                    except (OSError, RuntimeError):
                        self._enabled = False
                        return
        self._seen = len(pages)

    def _copy(self, page):
        encoded = page.get('image')
        job = self._jobs.get(id(encoded))
        fields = job.result() if job is not None else None
        # Final selection may reorder, replace or drop pages. Never match
        # by row, filename, or the identity of a mutable page dictionary.
        if fields is None or fields['image_ref'].encoded is not encoded:
            return ScanPage(page)
        result = dict(page)
        result.pop('image')
        result.update(fields)
        return result

    def finish(self, pages):
        if self._pool is not None:
            self._pool.shutdown(wait=True)
            self._pool = None
        if not self._enabled:
            return pages
        result = []
        for page in pages:
            saved = self._copy(page)
            if isinstance(page.get('raw_scan'), dict):
                saved['raw_scan'] = self._copy(page['raw_scan'])
            result.append(saved)
        return result

    def __exit__(self, exc_type, exc, tb):
        try:
            if self._pool is not None:
                self._pool.shutdown(wait=True, cancel_futures=True)
                self._pool = None
        finally:
            self._jobs.clear()
            if self._folder is not None:
                # Short Windows sharing locks from antivirus can outlive the writer.
                for delay in (0, .04, .12):
                    if delay:
                        time.sleep(delay)
                    try:
                        self._folder.cleanup()
                        break
                    except OSError:
                        # A sharing lock must not turn an already committed batch
                        # into a failed import or cause the caller to rescan it.
                        continue
                self._folder = None
