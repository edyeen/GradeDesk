"""Explicit, local scan and print bridges. Never deletes blank pages or guesses duplex order."""
import os, shutil, subprocess, sys
from pathlib import Path
from core.platform_utils import subprocess_window_kwargs

def scan(executable,profile,output,paper,*,duplex=False,cancel=None,source=None):
    if os.name!='nt':raise ValueError('扫描直连需要Windows；当前环境可导入PDF模拟流程')
    if not executable or not os.path.isfile(executable):raise ValueError('请选择已安装的NAPS2.Console.exe')
    if not profile.strip():raise ValueError('请先在NAPS2建立单面扫描配置并填写配置名称')
    args=[str(executable),'-p',profile,'-o',str(output),'--pagesize',f'{paper[0]}x{paper[1]}mm']
    source_mode=source or ('duplex' if duplex else 'profile')
    if source_mode=='flatbed':source_mode='glass'
    if source_mode!='profile':args.extend(["--source",source_mode])
    from core.scan_control import console
    result=console(args,cancel,text=True,timeout=600,**subprocess_window_kwargs())
    if result.returncode or not os.path.exists(output):raise ValueError('扫描未完成，检查设备/纸张/NAPS2配置。'+(result.stderr or result.stdout)[-800:])
    return str(output)

def _print_pdf_macos(executable,printer,pdf,paper,mode):
    lp=str(executable).strip() if executable else (shutil.which('lp') or '/usr/bin/lp')
    if not os.path.isfile(lp) or not printer.strip():
        raise ValueError('请先选择本机 macOS 打印机（需要系统 CUPS lp 命令）')
    media='A4' if tuple(paper)==(210,297) else f'Custom.{paper[0]:g}x{paper[1]:g}mm'
    sides={'simplex':'one-sided','duplexlong':'two-sided-long-edge','duplexshort':'two-sided-short-edge'}[mode]
    args=[lp,'-d',printer.strip(),'-o','fit-to-page=false','-o',f'media={media}','-o',f'sides={sides}',str(pdf)]
    result=subprocess.run(args,capture_output=True,timeout=180)
    if result.returncode:raise ValueError('打印桥接返回错误；先查看打印队列，避免重复打印')

def print_pdf(executable,printer,pdf,paper,mode='simplex'):
    if mode not in ('simplex','duplexlong','duplexshort'):raise ValueError('打印方式无效')
    if os.name!='nt':
        if sys.platform=='darwin':
            _print_pdf_macos(executable,printer,pdf,paper,mode)
            return
        raise ValueError('自动打印桥接仅支持 Windows 或 macOS')
    if not executable or not os.path.isfile(executable) or not printer.strip():raise ValueError('请先设置SumatraPDF.exe路径和Windows打印机名称')
    sheet='A4' if tuple(paper)==(210,297) else f'{paper[0]:g}mm x {paper[1]:g}mm'
    settings=f'noscale,{mode},color,disable-auto-rotation,paper={sheet}'
    result=subprocess.run([str(executable),'-print-to',printer,'-print-settings',settings,str(pdf)],capture_output=True,timeout=180,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    if result.returncode:raise ValueError('打印桥接返回错误；先查看打印队列，避免重复打印')
