"""Native OS file/folder picker using built-in OS tools (zero Tk/Rust dependencies)."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from typing import Literal

from core.platform_utils import is_macos, is_windows, subprocess_window_kwargs

PickKind = Literal['file', 'multiple', 'folder', 'save']


def _clean_extensions(extensions: list[str] | tuple[str, ...] | None) -> list[str]:
    out: list[str] = []
    for ext in extensions or ():
        clean = str(ext).strip().lstrip('.').lower()
        if clean and clean.isalnum() and clean not in out:
            out.append(clean)
    return out


def _pick_macos(kind: PickKind, title: str, extensions: list[str], default_name: str) -> str | list[str] | None:
    osascript = shutil.which('osascript') or '/usr/bin/osascript'
    prompt = title or '请选择'
    if kind == 'folder':
        script = (
            'on run argv\n'
            '  set p to item 1 of argv\n'
            '  return POSIX path of (choose folder with prompt p)\n'
            'end run'
        )
        args = [osascript, '-e', script, '--', prompt]
    elif kind == 'save':
        script = (
            'on run argv\n'
            '  set p to item 1 of argv\n'
            '  set n to item 2 of argv\n'
            '  if n is "" then\n'
            '    return POSIX path of (choose file name with prompt p)\n'
            '  else\n'
            '    return POSIX path of (choose file name with prompt p default name n)\n'
            '  end if\n'
            'end run'
        )
        args = [osascript, '-e', script, '--', prompt, default_name or '']
    elif kind == 'multiple':
        if extensions:
            script = (
                'on run argv\n'
                '  set p to item 1 of argv\n'
                '  set exts to items 2 thru -1 of argv\n'
                '  set chosen to choose file with prompt p of type exts with multiple selections allowed\n'
                '  set out to {}\n'
                '  repeat with f in chosen\n'
                '    set end of out to POSIX path of f\n'
                '  end repeat\n'
                '  set AppleScript\'s text item delimiters to linefeed\n'
                '  return out as text\n'
                'end run'
            )
            args = [osascript, '-e', script, '--', prompt, *extensions]
        else:
            script = (
                'on run argv\n'
                '  set p to item 1 of argv\n'
                '  set chosen to choose file with prompt p with multiple selections allowed\n'
                '  set out to {}\n'
                '  repeat with f in chosen\n'
                '    set end of out to POSIX path of f\n'
                '  end repeat\n'
                '  set AppleScript\'s text item delimiters to linefeed\n'
                '  return out as text\n'
                'end run'
            )
            args = [osascript, '-e', script, '--', prompt]
    else:  # 'file'
        if extensions:
            script = (
                'on run argv\n'
                '  set p to item 1 of argv\n'
                '  set exts to items 2 thru -1 of argv\n'
                '  return POSIX path of (choose file with prompt p of type exts)\n'
                'end run'
            )
            args = [osascript, '-e', script, '--', prompt, *extensions]
        else:
            script = (
                'on run argv\n'
                '  set p to item 1 of argv\n'
                '  return POSIX path of (choose file with prompt p)\n'
                'end run'
            )
            args = [osascript, '-e', script, '--', prompt]

    result = subprocess.run(args, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        err = (result.stderr or '').lower()
        if '-128' in err or 'cancel' in err:
            return [] if kind == 'multiple' else None
        raise OSError(f'系统文件选择窗口调用失败：{(result.stderr or "").strip()}')
    lines = [line.strip() for line in (result.stdout or '').splitlines() if line.strip()]
    if kind == 'multiple':
        return lines
    return lines[0] if lines else None


def _win_filter(title: str, extensions: list[str]) -> str:
    if not extensions:
        return '所有文件 (*.*)|*.*'
    patterns = ';'.join(f'*.{ext}' for ext in extensions)
    label = (title or '支持的文件').replace('|', ' ')
    return f'{label} ({patterns})|{patterns}|所有文件 (*.*)|*.*'


def _pick_windows(kind: PickKind, title: str, extensions: list[str], default_name: str) -> str | list[str] | None:
    ps = shutil.which('powershell') or 'powershell'
    env = os.environ.copy()
    env['GD_DLG_KIND'] = kind
    env['GD_DLG_TITLE'] = title or '请选择'
    env['GD_DLG_FILTER'] = _win_filter(title, extensions)
    env['GD_DLG_DEFAULT'] = default_name or ''
    env['GD_DLG_EXT'] = extensions[0] if extensions else ''

    script = (
        '[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); '
        'Add-Type -AssemblyName System.Windows.Forms; '
        '$owner = New-Object System.Windows.Forms.Form; '
        '$owner.TopMost = $true; '
        '$kind = $env:GD_DLG_KIND; '
        'if ($kind -eq "folder") { '
        '  $dlg = New-Object System.Windows.Forms.FolderBrowserDialog; '
        '  $dlg.Description = $env:GD_DLG_TITLE; '
        '  if ($dlg.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $dlg.SelectedPath } '
        '} elseif ($kind -eq "save") { '
        '  $dlg = New-Object System.Windows.Forms.SaveFileDialog; '
        '  $dlg.Title = $env:GD_DLG_TITLE; '
        '  $dlg.Filter = $env:GD_DLG_FILTER; '
        '  if ($env:GD_DLG_DEFAULT) { $dlg.FileName = $env:GD_DLG_DEFAULT }; '
        '  if ($env:GD_DLG_EXT) { $dlg.DefaultExt = $env:GD_DLG_EXT }; '
        '  if ($dlg.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $dlg.FileName } '
        '} else { '
        '  $dlg = New-Object System.Windows.Forms.OpenFileDialog; '
        '  $dlg.Title = $env:GD_DLG_TITLE; '
        '  $dlg.Filter = $env:GD_DLG_FILTER; '
        '  $dlg.Multiselect = ($kind -eq "multiple"); '
        '  if ($dlg.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) { '
        '    foreach ($f in $dlg.FileNames) { Write-Output $f } '
        '  } '
        '}'
    )
    result = subprocess.run(
        [ps, '-NoProfile', '-STA', '-Command', script],
        capture_output=True,
        text=True,
        encoding='utf-8',
        errors='replace',
        env=env,
        check=False,
        **subprocess_window_kwargs(),
    )
    if result.returncode != 0:
        raise OSError(f'Windows 文件选择窗口调用失败：{(result.stderr or "").strip()}')
    lines = [line.strip() for line in (result.stdout or '').splitlines() if line.strip()]
    if kind == 'multiple':
        return lines
    return lines[0] if lines else None


def _pick_linux(kind: PickKind, title: str, extensions: list[str], default_name: str) -> str | list[str] | None:
    zenity = shutil.which('zenity')
    if not zenity:
        raise OSError('当前系统未检测到可用的图形文件选择工具（zenity）')
    args = [zenity, '--file-selection', f'--title={title or "请选择"}']
    if kind == 'folder':
        args.append('--directory')
    elif kind == 'save':
        args.extend(['--save', '--confirm-overwrite'])
        if default_name:
            args.append(f'--filename={default_name}')
    elif kind == 'multiple':
        args.extend(['--multiple', '--separator=\n'])
    if extensions and kind != 'folder':
        patterns = ' '.join(f'*.{ext}' for ext in extensions)
        args.append(f'--file-filter={title or "支持的文件"} | {patterns}')
    result = subprocess.run(args, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        return [] if kind == 'multiple' else None
    lines = [line.strip() for line in (result.stdout or '').splitlines() if line.strip()]
    if kind == 'multiple':
        return lines
    return lines[0] if lines else None


def pick_path(
    kind: PickKind,
    *,
    title: str = '',
    extensions: list[str] | tuple[str, ...] | None = None,
    default_name: str = '',
) -> str | list[str] | None:
    """Open an OS-native file or folder chooser and return selected path(s)."""
    if kind not in ('file', 'multiple', 'folder', 'save'):
        raise ValueError(f'不支持的选择类型：{kind}')
    clean_exts = _clean_extensions(extensions)
    if is_macos():
        return _pick_macos(kind, title, clean_exts, default_name)
    if is_windows():
        return _pick_windows(kind, title, clean_exts, default_name)
    return _pick_linux(kind, title, clean_exts, default_name)
