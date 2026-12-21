"""Prune verified-unused files from a PyInstaller Windows backend and smoke-test the sidecar."""
from __future__ import annotations

import argparse
import os
import shutil
import struct
import subprocess
import sys
from pathlib import Path


def pe_imported_dlls(path: Path) -> set[str]:
    """Parse standard and delay-load PE import tables, returning lowercase DLL names."""
    data = path.read_bytes()
    if len(data) < 0x40 or data[:2] != b'MZ':
        return set()
    pe_off = struct.unpack_from('<I', data, 0x3C)[0]
    if pe_off + 24 > len(data) or data[pe_off:pe_off + 4] != b'PE\0\0':
        return set()
    num_sec = struct.unpack_from('<H', data, pe_off + 6)[0]
    opt_size = struct.unpack_from('<H', data, pe_off + 20)[0]
    opt_off = pe_off + 24
    if opt_off + opt_size > len(data):
        return set()
    magic = struct.unpack_from('<H', data, opt_off)[0]
    if magic == 0x20B:  # PE32+ (64-bit)
        dd_off = opt_off + 112
        num_rva_off = opt_off + 108
    elif magic == 0x10B:  # PE32 (32-bit)
        dd_off = opt_off + 96
        num_rva_off = opt_off + 92
    else:
        return set()
    num_dirs = struct.unpack_from('<I', data, num_rva_off)[0]

    sec_off = opt_off + opt_size
    sections: list[tuple[int, int, int]] = []
    for i in range(num_sec):
        s = sec_off + i * 40
        if s + 40 > len(data):
            break
        vsize, vaddr, rsize, rptr = struct.unpack_from('<IIII', data, s + 8)
        sections.append((vaddr, max(vsize, rsize), rptr))

    def rva_to_off(rva: int) -> int | None:
        for va, sz, rp in sections:
            if va <= rva < va + sz:
                off = rp + (rva - va)
                return off if off < len(data) else None
        return None

    def read_cstr(off: int | None) -> str:
        if off is None or off >= len(data):
            return ''
        end = data.find(b'\0', off)
        if end < 0:
            return ''
        return data[off:end].decode('ascii', 'ignore').strip().lower()

    dlls: set[str] = set()

    # Data directory #1: Import Table (20-byte IMAGE_IMPORT_DESCRIPTOR entries, Name RVA at +12)
    if num_dirs > 1 and dd_off + 16 <= len(data):
        imp_rva, _ = struct.unpack_from('<II', data, dd_off + 8)
        off = rva_to_off(imp_rva) if imp_rva else None
        while off is not None and off + 20 <= len(data):
            fields = struct.unpack_from('<IIIII', data, off)
            if not any(fields):
                break
            name = read_cstr(rva_to_off(fields[3]))
            if name:
                dlls.add(name)
            off += 20

    # Data directory #13: Delay Import Descriptor (32-byte ImgDelayDescr entries, szName RVA at +4)
    if num_dirs > 13 and dd_off + 14 * 8 <= len(data):
        delay_rva, _ = struct.unpack_from('<II', data, dd_off + 13 * 8)
        off = rva_to_off(delay_rva) if delay_rva else None
        while off is not None and off + 32 <= len(data):
            attrs, name_rva = struct.unpack_from('<II', data, off)
            if not attrs and not name_rva:
                break
            # RVA-based delay descriptor (attrs & 1) is standard on modern MSVC/PE32+.
            if attrs & 1:
                name = read_cstr(rva_to_off(name_rva))
                if name:
                    dlls.add(name)
            off += 32

    return dlls


def _is_dll_imported_anywhere(root: Path, dll_name: str, *, exclude: set[Path] = frozenset()) -> bool:
    target = dll_name.lower()
    excluded = {p.resolve() for p in exclude}
    for bin_path in root.rglob('*'):
        if not bin_path.is_file():
            continue
        if bin_path.suffix.lower() not in ('.pyd', '.dll', '.exe'):
            continue
        if bin_path.resolve() in excluded:
            continue
        if target in pe_imported_dlls(bin_path):
            return True
    return False


def _rm_path(path: Path) -> int:
    if not path.exists() and not path.is_symlink():
        return 0
    if path.is_dir() and not path.is_symlink():
        size = sum(f.stat().st_size for f in path.rglob('*') if f.is_file())
        shutil.rmtree(path, ignore_errors=True)
        return size
    size = path.stat().st_size if path.is_file() else 0
    path.unlink(missing_ok=True)
    return size


def prune_backend(backend_dir: Path, *, bundle_ocr: bool = False) -> dict[str, int]:
    """Prune safe redundant files from a Windows PyInstaller --onedir backend."""
    internal = backend_dir / '_internal'
    if not internal.is_dir():
        raise FileNotFoundError(f'Missing PyInstaller _internal directory: {internal}')

    saved: dict[str, int] = {}

    def record(label: str, nbytes: int):
        if nbytes > 0:
            saved[label] = saved.get(label, 0) + nbytes

    # 1. Remove bundled OCR models unless explicitly requested (--bundle-ocr)
    if not bundle_ocr:
        record('rapidocr_models', _rm_path(internal / 'rapidocr' / 'models'))

    # 2. Remove unused onnxruntime Python subpackages & notices
    ort_dir = internal / 'onnxruntime'
    for rel in ('transformers', 'quantization', 'tools', 'datasets', 'backend',
                'ThirdPartyNotices.txt', 'Privacy.md'):
        record('onnxruntime_aux', _rm_path(ort_dir / rel))

    # 3. Remove unreferenced onnxruntime.dll ONLY after verifying PE import tables
    ort_dll_candidates = [
        p for p in (ort_dir / 'capi' / 'onnxruntime.dll', internal / 'onnxruntime.dll')
        if p.is_file()
    ]
    if ort_dll_candidates:
        if not _is_dll_imported_anywhere(internal, 'onnxruntime.dll', exclude=set(ort_dll_candidates)):
            for dll in ort_dll_candidates:
                record('onnxruntime_dead_dll', _rm_path(dll))

    # 4. Remove unreferenced OpenCV FFmpeg video DLL & Haar cascade XMLs (if stock cv2 was used)
    ffmpeg_candidates = [
        p for pattern in ('cv2/opencv_videoio_ffmpeg*.dll', 'opencv_videoio_ffmpeg*.dll')
        for p in internal.glob(pattern) if p.is_file()
    ]
    for dll in ffmpeg_candidates:
        if not _is_dll_imported_anywhere(internal, dll.name, exclude={dll}):
            record('cv2_ffmpeg_dll', _rm_path(dll))
    for xml in (internal / 'cv2' / 'data').glob('haarcascade_*.xml'):
        record('cv2_haarcascades', _rm_path(xml))

    # 5. Remove unused PIL AVIF extension if present
    for avif in internal.glob('PIL/_avif*.pyd'):
        record('pil_avif', _rm_path(avif))

    # 6. Remove PyMuPDF C++ developer headers & static .lib if collected
    record('pymupdf_devel', _rm_path(internal / 'pymupdf' / 'mupdf-devel'))

    # 7. Remove .pyi typing stubs
    for stub in internal.rglob('*.pyi'):
        record('pyi_stubs', _rm_path(stub))

    return saved


def smoke_test_sidecar(exe_path: Path, timeout_seconds: float | None = None) -> dict:
    if __package__:
        from . import desktop_smoke
    else:
        import desktop_smoke
    timeout = desktop_smoke.STARTUP_TIMEOUT if timeout_seconds is None else timeout_seconds
    return desktop_smoke.check_backend([str(exe_path)], timeout)


def dir_size_bytes(path: Path) -> int:
    return sum(f.stat().st_size for f in path.rglob('*') if f.is_file())


def find_slim_wheel(wheels_dir: Path, *, py_tag: str | None = None, plat_tag: str = 'win_amd64') -> Path | None:
    """Return the newest matching slim OpenCV wheel in wheels_dir, or None."""
    if not wheels_dir.is_dir():
        return None
    tag = py_tag or f'cp{sys.version_info.major}{sys.version_info.minor}'
    pattern = f'opencv_python_headless-*-{tag}-*-{plat_tag}.whl'
    matches = sorted(wheels_dir.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True)
    return matches[0] if matches else None


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, 'reconfigure'):
            try:
                stream.reconfigure(encoding='utf-8', errors='replace')
            except Exception:
                pass
    parser = argparse.ArgumentParser(description='Prune and verify GradeDesk Windows package.')
    parser.add_argument('backend_dir', type=Path, nargs='?', help='Path to PyInstaller output dir.')
    parser.add_argument('--find-wheel', type=Path, default=None, help='Print newest matching slim OpenCV wheel path.')
    parser.add_argument('--bundle-ocr', action='store_true', help='Keep bundled rapidocr/models.')
    parser.add_argument('--smoke-test', action='store_true', help='Run isolated desktop backend check.')
    parser.add_argument('--startup-check', action='store_true', help='Run GradeDesk.exe --startup-check self-test.')
    args = parser.parse_args(argv)

    if args.find_wheel is not None:
        found = find_slim_wheel(args.find_wheel)
        if found is not None:
            print(found.resolve())
        return 0

    if args.backend_dir is None:
        parser.error('backend_dir is required unless --find-wheel is specified')

    before = dir_size_bytes(args.backend_dir)
    saved = prune_backend(args.backend_dir, bundle_ocr=args.bundle_ocr)
    after = dir_size_bytes(args.backend_dir)
    print(f'Backend pruned: {before / 1024 / 1024:.1f} MB -> {after / 1024 / 1024:.1f} MB '
          f'(saved {(before - after) / 1024 / 1024:.1f} MB)')
    for k, v in sorted(saved.items(), key=lambda kv: -kv[1]):
        print(f'  - {k}: {v / 1024 / 1024:.2f} MB')

    if args.startup_check:
        exe = args.backend_dir / ('GradeDesk.exe' if sys.platform == 'win32' else 'GradeDesk')
        env = dict(os.environ)
        env['PYTHONUTF8'] = '1'
        env['PYTHONIOENCODING'] = 'utf-8'
        res = subprocess.run(
            [str(exe), '--startup-check'],
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            env=env,
            timeout=30,
        )
        if res.returncode != 0:
            raise RuntimeError(f'startup-check failed ({res.returncode}): {res.stdout}\n{res.stderr}')
        print(res.stdout.strip())
    elif args.smoke_test:
        exe = args.backend_dir / ('gradedesk-backend.exe' if sys.platform == 'win32' else 'gradedesk-backend')
        res = smoke_test_sidecar(exe)
        print(f"Sidecar smoke test passed: {res['url']} (platform={res['platform']})")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
