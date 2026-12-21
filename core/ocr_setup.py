"""Manage local CPU OCR models in a writable user cache (never a paid API)."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Any

from core.app_log import format_exception_safe, get_logger

_MODEL_KINDS = ('det', 'rec', 'cls')
_LOG = get_logger('core.ocr')


def ocr_model_dir() -> Path:
    """Return the writable directory for cached or user-provided ONNX OCR models."""
    override = os.environ.get('GRADEDESK_OCR_MODEL_DIR', '').strip()
    if override:
        return Path(override).expanduser()
    base = Path(os.environ.get('LOCALAPPDATA') or (Path.home() / '.cache'))
    return base / 'GradeDesk' / 'ocr-models'


def _bundled_model_dir() -> Path | None:
    try:
        import rapidocr
    except ImportError:
        return None
    return Path(rapidocr.__file__).resolve().parent / 'models'


def find_local_models(*, search_dirs: tuple[Path, ...] = ()) -> dict[str, str]:
    """Locate pre-existing det/rec/cls ONNX models across cache and bundled dirs."""
    candidates: list[Path] = [ocr_model_dir(), *(Path(p) for p in search_dirs)]
    bundled = _bundled_model_dir()
    if bundled is not None:
        candidates.append(bundled)

    found: dict[str, str] = {}
    seen: set[Path] = set()
    for directory in candidates:
        try:
            resolved = directory.resolve()
        except OSError:
            resolved = directory
        if resolved in seen or not directory.is_dir():
            continue
        seen.add(resolved)
        for kind in _MODEL_KINDS:
            key = f'{kind.capitalize()}.model_path'
            if key in found:
                continue
            matches = sorted(directory.glob(f'*{kind}*.onnx'))
            if len(matches) == 1:
                found[key] = str(matches[0])
    return found


def create_rapidocr(extra_params: dict[str, Any] | None = None):
    """Build a RapidOCR instance using cached local models or on-demand user download."""
    from rapidocr import RapidOCR

    model_dir = ocr_model_dir()
    model_dir.mkdir(parents=True, exist_ok=True)
    params: dict[str, Any] = {
        'Global.model_root_dir': str(model_dir),
        'EngineConfig.onnxruntime.intra_op_num_threads': 2,
        'EngineConfig.onnxruntime.inter_op_num_threads': 1,
    }
    local_models = find_local_models()
    params.update(local_models)
    if extra_params:
        params.update(extra_params)
    if len(local_models) == len(_MODEL_KINDS):
        _LOG.info('初始化本地 RapidOCR：命中已有缓存模型 (%s)', ', '.join(sorted(local_models)))
    else:
        _LOG.info('初始化本地 RapidOCR：缺少本地模型（已命中 %d/3），首次推理将按需下载至 %s', len(local_models), model_dir)
    return RapidOCR(params=params)


def wrap_ocr_error(exc: Exception) -> OSError:
    """Normalize RapidOCR download/load exceptions into OSError for graceful fallback."""
    _LOG.warning('本地 OCR 不可用: %s', format_exception_safe(exc))
    if isinstance(exc, OSError):
        return exc
    return OSError(f'本地 OCR 模型不可用（首次使用需联网自动下载，或将模型放入 {ocr_model_dir()}）：{exc}')


def ensure_ocr_models(target_dir: str | Path | None = None) -> Path:
    """Download default CPU OCR models into target_dir (or user cache dir)."""
    from rapidocr.main import DEFAULT_CFG_PATH
    from rapidocr.inference_engine.base import FileInfo
    from rapidocr.utils.download_models import download_task
    from rapidocr.utils.parse_parameters import ParseParams

    dest = Path(target_dir).expanduser().resolve() if target_dir else ocr_model_dir().resolve()
    dest.mkdir(parents=True, exist_ok=True)
    cfg = ParseParams.load(DEFAULT_CFG_PATH)
    for section_name, flag in (('Det', 'use_det'), ('Cls', 'use_cls'), ('Rec', 'use_rec')):
        if not cfg.Global.get(flag, True):
            continue
        section = cfg[section_name]
        download_task(
            dest,
            FileInfo(
                section.engine_type,
                section.ocr_version,
                section.task_type,
                section.lang_type,
                section.model_type,
            ),
        )
    return dest


def main(argv: list[str] | None = None):
    parser = argparse.ArgumentParser(description='Prepare local RapidOCR ONNX models.')
    parser.add_argument('--dir', default=None, help='Target directory for downloaded models.')
    parser.add_argument('--bundled', action='store_true', help='Download into rapidocr package models/ dir.')
    args = parser.parse_args(argv)
    target = _bundled_model_dir() if args.bundled else args.dir
    print('Preparing local OCR models. First installation may need internet.')
    dest = ensure_ocr_models(target)
    print(f'Local OCR ready at {dest}. Recognition runs on this computer.')


if __name__ == '__main__':
    main()
