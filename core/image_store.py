"""Content-addressed project images and a bounded cache of decoded pages."""
import base64
from collections import OrderedDict
from functools import lru_cache
import gzip
import hashlib
import io
from itertools import chain
import os
from pathlib import Path
import re
import secrets
import stat as filetype
import tempfile
from threading import RLock

from PIL import Image


_IMAGE_MIMES = {'png': 'image/png', 'jpg': 'image/jpeg', 'webp': 'image/webp'}
_ASSET_NAME = re.compile(r'(?:[0-9a-f]{16}|[0-9a-f]{64})\.(png|jpg|webp|json\.gz)')
MAX_DECODED_PAGES = 24
MAX_DECODED_BYTES = 96 * 1024 * 1024
_DECODED = OrderedDict()
_DECODED_LOCK = RLock()
_decoded_bytes = 0


class ImageAssetError(ValueError):
    """The project references an unavailable or invalid local resource."""


class ImageRef(str):
    """The string on disk, bound to its project directory only in memory."""

    def __new__(cls, relative, root):
        ref = super().__new__(cls, relative)
        ref.root = root
        return ref

    def __copy__(self):
        return self

    def __deepcopy__(self, memo):
        return self


class _TemporaryImageRef(ImageRef):
    """Do not retain a temporary import bitmap in the shared preview cache."""


class ScanPage(dict):
    """Track an unstaged scan's newly created assets for import rollback."""


class _ScanImageRef(_TemporaryImageRef):
    """A private spool file, always backed by the immutable scanner output."""

    def __new__(cls, relative, root, encoded, digest, stamp):
        ref = super().__new__(cls, relative, root)
        ref.encoded, ref.digest, ref.stamp = encoded, digest, stamp
        return ref


def asset_directory(project):
    project = Path(project).resolve()
    return project.with_name(project.name + '.assets')


def _directory_is_local(root):
    # Avoid following a substituted symlink or junction outside the project.
    return root.resolve() == root


def asset_path(root, relative, *, history=False):
    if not isinstance(relative, str) or not relative.startswith('assets/'):
        raise ImageAssetError('项目资源引用格式无效。')
    name = relative[len('assets/'):]
    match = _ASSET_NAME.fullmatch(name)
    if not match or (match[1] == 'json.gz') != history:
        raise ImageAssetError('项目资源引用格式无效。')
    return root / name


def _missing(path, label):
    return ImageAssetError(
        f'找不到项目资源「{label or path.name}」（{path.name}）。'
        f'请确认项目旁的「{path.parent.name}」文件夹完整，并已下载到本机。'
    )


def _file_stamp(path, label, *, single_link=False):
    try:
        stat = path.lstat()
        if filetype.S_ISLNK(stat.st_mode) or (single_link and stat.st_nlink != 1):
            raise ImageAssetError('项目资源不能指向其他文件。')
        if not stat.st_size or not filetype.S_ISREG(stat.st_mode):
            raise _missing(path, label)
    except OSError as exc:
        raise _missing(path, label) from exc
    return stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino


def _ref_path(page):
    ref = page.get('image_ref')
    if not isinstance(ref, ImageRef):
        raise ImageAssetError('找不到图片来源，请从原项目文件打开这张图片。')
    if not _directory_is_local(ref.root):
        raise ImageAssetError('项目资源文件夹位置无效。')
    return asset_path(ref.root, ref)


def image_fields(page):
    """Pass a page to a caller that replaces labels without reading image data."""
    inline = page.get('image')
    if inline is not None:
        return {'image': inline}
    return {'image_ref': page['image_ref'], 'image_mime': page.get('image_mime')}


def image_bytes(page):
    inline = page.get('image')
    if inline is None and isinstance(ref := page.get('image_ref'), _ScanImageRef):
        inline = ref.encoded
    if inline is not None:
        try:
            return base64.b64decode(inline)
        except (TypeError, ValueError) as exc:
            raise ImageAssetError(f"项目图片「{page.get('name', '未命名')}」的编码已损坏。") from exc
    path = _ref_path(page)
    _file_stamp(path, page.get('name'))
    try:
        return path.read_bytes()
    except OSError as exc:
        raise _missing(path, page.get('name')) from exc


def image_base64(page):
    inline = page.get('image')
    if inline is not None:
        return inline
    if isinstance(ref := page.get('image_ref'), _ScanImageRef):
        return ref.encoded
    return base64.b64encode(image_bytes(page)).decode('ascii')


@lru_cache(maxsize=256)
def _file_base64_hash(path, stamp):
    return hashlib.sha256(base64.b64encode(path.read_bytes())).hexdigest()


def image_base64_hash(page):
    """Preserve the hashes used by existing OCR, request and print caches."""
    inline = page.get('image')
    if inline is not None or isinstance(page.get('image_ref'), _ScanImageRef):
        return hashlib.sha256(image_base64(page).encode('ascii')).hexdigest()
    path = _ref_path(page)
    try:
        return _file_base64_hash(path, _file_stamp(path, page.get('name')))
    except OSError as exc:
        raise _missing(path, page.get('name')) from exc


def image_mime(page):
    if 'image' in page:
        inline = page.get('image_mime')
        if inline in _IMAGE_MIMES.values():
            return inline
        try:
            return _IMAGE_MIMES[_image_suffix(image_bytes(page), page.get('name'))]
        except ImageAssetError:
            return 'image/png'
    return _IMAGE_MIMES[Path(page['image_ref']).suffix[1:]]


def _decode(data, label):
    try:
        with Image.open(io.BytesIO(data)) as source:
            return source.convert('RGB')
    except (OSError, ValueError) as exc:
        raise ImageAssetError(f'项目图片「{label or "未命名"}」无法读取，请检查原扫描或恢复资源文件。') from exc


def cached_rgb(page):
    """Shared RGB bitmap for read-only use. Call image_pil for a mutable copy."""
    global _decoded_bytes
    label = page.get('name')
    if 'image' in page or isinstance(page.get('image_ref'), _TemporaryImageRef):
        return _decode(image_bytes(page), label)
    path = _ref_path(page)
    key = (path, _file_stamp(path, label))
    with _DECODED_LOCK:
        cached = _DECODED.get(key)
        if cached is not None:
            _DECODED.move_to_end(key)
            return cached
    # Let different pages decode concurrently. Check again before adding.
    try:
        bitmap = _decode(path.read_bytes(), label or path.name)
    except OSError as exc:
        raise _missing(path, label) from exc
    size = bitmap.width * bitmap.height * 3
    if size > MAX_DECODED_BYTES:
        return bitmap
    with _DECODED_LOCK:
        cached = _DECODED.get(key)
        if cached is not None:
            _DECODED.move_to_end(key)
            return cached
        while _DECODED and (len(_DECODED) >= MAX_DECODED_PAGES or
                            _decoded_bytes + size > MAX_DECODED_BYTES):
            _, old = _DECODED.popitem(last=False)
            _decoded_bytes -= old.width * old.height * 3
        _DECODED[key] = bitmap
        _decoded_bytes += size
    return bitmap


def image_pil(page):
    bitmap = cached_rgb(page)
    return bitmap if 'image' in page else bitmap.copy()


def pdf_image_bytes(page):
    # MuPDF accepts PNG and JPEG on all supported builds. Normalize optional
    # WebP only for this PDF operation, without touching the saved asset.
    if image_mime(page) != 'image/webp':
        return image_bytes(page)
    stream = io.BytesIO()
    cached_rgb(page).save(stream, format='PNG')
    return stream.getvalue()


def reusable_jpeg(image, data):
    """Only reuse an unmodified, single, plain JPEG. Do not pass through
    EXIF, comments, profiles, attached thumbnails or trailing data on import.
    """
    return (image.format == 'JPEG' and image.mode in ('L', 'RGB')
            and max(image.size) <= 3600 and data.endswith(b'\xff\xd9')
            and data.find(b'\xff\xd9') == len(data)-2
            and all(key == 'APP0' and payload.startswith(b'JFIF\0')
                    and len(payload) == 14 and payload[-2:] == b'\0\0'
                    for key, payload in image.applist))


def _image_suffix(data, label):
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'png'
    if data.startswith(b'\xff\xd8\xff'):
        return 'jpg'
    if data.startswith(b'RIFF') and data[8:12] == b'WEBP':
        return 'webp'
    raise ImageAssetError(f'项目图片「{label or "未命名"}」的格式无法识别。')


def _scan_chunks(encoded):
    # Bound extra memory and time holding the GIL for large colour scans.
    chunk = 512 * 1024
    for start in range(0, len(encoded), chunk):
        end = start + chunk
        if end < len(encoded) and encoded[end-1] == '=':
            raise ImageAssetError('扫描图片编码无效。')
        yield base64.b64decode(encoded[start:end], validate=True)


def stage_scan_image(root, encoded):
    """Spool only our own decoded bytes. Never accept a driver or recovery path."""
    if not _directory_is_local(root):
        raise ImageAssetError('扫描暂存目录位置无效。')
    chunks = _scan_chunks(encoded)
    first = next(chunks, b'')
    suffix = _image_suffix(first, None)
    relative = f'assets/{secrets.token_hex(8)}.{suffix}'
    source = asset_path(root, relative)
    digest = hashlib.sha256()
    stream = source.open('xb')
    try:
        with stream:
            for data in chain((first,), chunks):
                digest.update(data)
                stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            size = stream.tell()
        # Check readability and the header on the writer thread. Opening each
        # newly written file for the first time can be expensive on Windows.
        stamp = _file_stamp(source, None, single_link=True)
        with source.open('rb') as stream:
            if stamp[0] != size or stream.read(12) != first[:12]:
                raise ImageAssetError('扫描暂存图片写入不完整。')
    except Exception:
        source.unlink(missing_ok=True)
        raise
    ref = _ScanImageRef(relative, root, encoded, digest.hexdigest(), stamp)
    return {'image_ref': ref, 'image_mime': _IMAGE_MIMES[suffix]}


def _install_scan_once(target, ref, label):
    """Verify the private file before installing. Never replace an existing asset."""
    source = asset_path(ref.root, ref)
    try:
        if not _directory_is_local(ref.root) or _file_stamp(source, label, single_link=True) != ref.stamp:
            raise ImageAssetError('扫描暂存文件已变化。')
        with source.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        if digest != ref.digest or _file_stamp(source, label, single_link=True) != ref.stamp:
            raise ImageAssetError('扫描暂存图片校验失败。')
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            if os.name == 'nt':
                # Unlike POSIX rename, Windows rename refuses an existing target.
                # This also works where creating hard links is disallowed.
                os.rename(source, target)
                return True
            os.link(source, target)
        except FileExistsError:
            return False
    except (OSError, ImageAssetError):
        # Different volume, no hard links, or the temporary file disappeared.
        return _write_chunks_once(target, _scan_chunks(ref.encoded))
    try:
        source.unlink()
    except OSError:
        pass  # The staging context retries removal on exit.
    return True


def _write_once(path, payload):
    return _write_chunks_once(path, (payload,))


def _write_chunks_once(path, chunks):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix='.asset-', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.writelines(chunks)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(name, path)
        except FileExistsError:
            return False
        except OSError:
            # Filesystems without hard links can still atomically install
            # the finished file. The caller checks any pre-existing content.
            if path.exists():
                return False
            os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)
    return True


def clean_assets(root, keep, *, current=None):
    """Remove only files belonging to the project's resource store."""
    if not root.is_dir() or not _directory_is_local(root):
        return
    try:
        with os.scandir(root) as entries:
            for entry in entries:
                if (entry.name not in keep and _ASSET_NAME.fullmatch(entry.name)
                    and entry.is_file(follow_symlinks=False)):
                    if current is not None and not current():
                        return
                    try:
                        (root / entry.name).unlink()
                    except OSError:
                        pass  # A sync or reader may hold it. Retry on the next save.
        if not keep:
            root.rmdir()
    except OSError:
        pass


class AssetWriter:
    """Build a portable snapshot before changing any live page object."""

    def __init__(self, project):
        self.root = asset_directory(project)
        if not _directory_is_local(self.root):
            raise ImageAssetError('项目资源文件夹位置无效。')
        self.keep = set()
        self.updates = {}
        self._written = {}
        self._inline = {}
        self._copies = {}
        self._imported = {}
        self._had_root = self.root.exists()

    def stage_image(self, data, label):
        """Keep one encoded page on disk until snapshot() rebinds it to the project."""
        ref = self._asset_for_pixels(data, label)
        return {'image_ref': _TemporaryImageRef(str(ref), self.root),
                'image_mime': _IMAGE_MIMES[Path(ref).suffix[1:]]}

    def discard_import(self, current):
        """Undo only files created by this import before its manifest was installed."""
        if not self._imported or not _directory_is_local(self.root):
            return
        for path, stamp in self._imported.items():
            try:
                if current() and _file_stamp(path, None) == stamp:
                    path.unlink()
            except (OSError, ImageAssetError):
                pass  # Keep resources if another writer might have touched them.
        if not self._had_root:
            try:
                self.root.rmdir()  # Only an empty directory.
            except OSError:
                pass

    def _asset_for_pixels(self, data, label, *, importing=False):
        suffix = _image_suffix(data, label)
        digest = hashlib.sha256(data).hexdigest()
        return self._asset_for_digest(suffix, digest, label, lambda path: _write_once(path, data), importing)

    def _asset_for_digest(self, suffix, digest, label, install, importing):
        for stem in (digest[:16], digest):
            name = f'{stem}.{suffix}'
            target = self.root / name
            known = self._written.get(name)
            if known is None:
                if not target.exists() and install(target):
                    known = digest
                    if importing:
                        self._imported[target] = _file_stamp(target, label)
                else:
                    _file_stamp(target, label)
                    with target.open('rb') as stream:
                        known = hashlib.file_digest(stream, 'sha256').hexdigest()
                self._written[name] = known
            if known == digest:
                return ImageRef('assets/' + name, self.root)
        raise ImageAssetError(f'项目图片「{label or "未命名"}」的存储校验失败。')

    def _page_ref(self, page):
        if 'image' in page:
            # Multiple views may refer to the same in-memory Base64 string.
            key = id(page['image'])
            if key not in self._inline:
                self._inline[key] = self._asset_for_pixels(
                    image_bytes(page), page.get('name'), importing=isinstance(page, ScanPage))
            return self._inline[key]
        ref = page['image_ref']
        if isinstance(ref, _ScanImageRef):
            return self._asset_for_digest(
                Path(ref).suffix[1:], ref.digest, page.get('name'),
                lambda path: _install_scan_once(path, ref, page.get('name')), True)
        if isinstance(ref, ImageRef) and ref.root == self.root:
            source = asset_path(self.root, ref)
            if source.name not in self.keep:
                _file_stamp(source, page.get('name'))
            return ref
        source = _ref_path(page)
        if source not in self._copies:
            self._copies[source] = self._asset_for_pixels(
                image_bytes(page), page.get('name'), importing=isinstance(ref, _TemporaryImageRef))
        return self._copies[source]

    def snapshot(self, value, opaque):
        if id(value) in opaque:
            return value
        if isinstance(value, dict):
            if isinstance(value.get('image'), str) or 'image_ref' in value:
                ref = self._page_ref(value)
                name = Path(ref).name
                mime = _IMAGE_MIMES[Path(name).suffix[1:]]
                self.keep.add(name)
                self.updates[id(value)] = (value, ref, mime)
                return {**{key: self.snapshot(item, opaque) for key, item in value.items()
                            if key not in ('image', 'image_ref', 'image_mime')},
                        'image_ref': ref, 'image_mime': mime}
            return {key: self.snapshot(item, opaque) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.snapshot(item, opaque) for item in value]
        return value

    def write_history(self, payload):
        name = hashlib.sha256(payload).hexdigest()[:16] + '.json.gz'
        target = self.root / name
        if not target.exists():
            _write_once(target, gzip.compress(payload, compresslevel=1, mtime=0))
        _file_stamp(target, '批改历史')
        self.keep.add(name)
        return 'assets/' + name

    def bind_saved_pages(self):
        for page, ref, mime in self.updates.values():
            page['image_ref'] = ref
            page['image_mime'] = mime
            page.pop('image', None)


def load_history(root, relative):
    if not _directory_is_local(root):
        raise ImageAssetError('项目资源文件夹位置无效。')
    path = asset_path(root, relative, history=True)
    _file_stamp(path, '批改历史')
    try:
        with gzip.open(path, 'rb') as history:
            return history.read()
    except (EOFError, OSError) as exc:
        raise ImageAssetError(f'无法读取项目的批改历史（{path.name}），请恢复同名资源文件夹。') from exc


def bind_image_refs(project, root):
    if not _directory_is_local(root):
        raise ImageAssetError('项目资源文件夹位置无效。')
    refs = {}

    def visit(value):
        if isinstance(value, dict):
            if 'image_ref' in value:
                relative = value['image_ref']
                path = asset_path(root, relative)
                if relative not in refs:
                    _file_stamp(path, value.get('name'))
                    refs[relative] = ImageRef(relative, root)
                value['image_ref'] = refs[relative]
                value['image_mime'] = _IMAGE_MIMES[path.suffix[1:]]
            for item in value.values():
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)

    visit(project)
