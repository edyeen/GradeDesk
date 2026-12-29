"""Local printer and scanner inventory. Run off the Tk thread."""
import json
import os
import shutil
import subprocess
import sys
import threading
import queue
from pathlib import Path
from core.hanvon_stack import DEFAULT_CONSOLE
from core.platform_utils import subprocess_window_kwargs

SCRIPT = r"""
[Console]::OutputEncoding=[Text.Encoding]::UTF8
Add-Type -AssemblyName System.Drawing
foreach($name in [Drawing.Printing.PrinterSettings]::InstalledPrinters){
 $p=New-Object Drawing.Printing.PrinterSettings
 $p.PrinterName=$name
 if($p.IsValid){[pscustomobject]@{kind='print';name=$name;color=$p.SupportsColor;duplex=$p.CanDuplex}|ConvertTo-Json -Compress}
}
$manager=New-Object -ComObject WIA.DeviceManager
foreach($info in $manager.DeviceInfos){
 if($info.Type -ne 1){continue}
 $flags=$null
 try{$flags=($info.Connect().Properties | Where-Object PropertyID -eq 3086).Value}catch{}
 [pscustomobject]@{kind='wia';name=($info.Properties | Where-Object PropertyID -eq 7).Value;flags=$flags}|ConvertTo-Json -Compress
}
"""


def _detect_macos():
    env={**os.environ,'LC_ALL':'C','LANG':'C'}
    def lines(args):
        try:
            result=subprocess.run(args,capture_output=True,timeout=10,env=env)
            return result.stdout.decode('utf-8',errors='replace').splitlines()
        except (OSError,subprocess.TimeoutExpired):
            return []
    printers=[]
    for name in [line.strip() for line in lines(['lpstat','-e']) if line.strip()]:
        opts=lines(['lpoptions','-p',name,'-l'])
        color=True
        duplex=False
        for line in opts:
            low=line.lower()
            if low.startswith('colormodel') or '/color' in low:
                vals=line.split(':',1)[1].lower() if ':' in line else ''
                color=any(tok in vals for tok in ('rgb','color','cmyk'))
            if low.startswith('duplex'):
                vals=line.split(':',1)[1].lower() if ':' in line else ''
                duplex='duplexnotumble' in vals or 'duplextumble' in vals
        note=('彩色' if color else '黑白')+(' · 可翻面，默认单面' if duplex and 'ST313W' not in name.upper() else ' · 单面')
        printers.append((name,note))
    return [],printers


def detect(exe):
    if os.name!='nt':
        if sys.platform=='darwin':
            from core.mac_scanner import detect as detect_mac
            try:scanners=detect_mac(exe)
            except Exception:scanners=[]
            _,printers=_detect_macos()
            return scanners,printers
        return [],[]
    def lines(args):
        try:
            result=subprocess.run(args,capture_output=True,timeout=18,**subprocess_window_kwargs())
            try:return result.stdout.decode('utf-8-sig').splitlines()
            except UnicodeDecodeError:return result.stdout.decode('mbcs',errors='replace').splitlines()
        except (OSError,subprocess.TimeoutExpired):return []
    printers=[]
    scanners=[]
    for line in lines(['powershell.exe','-NoProfile','-NonInteractive','-Command',SCRIPT]):
        try:item=json.loads(line)
        except ValueError:continue
        if item['kind']=='print':
            printers.append((item['name'],('彩色' if item['color'] else '黑白')+(' · 可翻面，默认单面' if item['duplex'] and 'ST313W' not in item['name'].upper() else ' · 单面')))
        else:
            if not item.get('name'):continue
            flags=item['flags']
            note='进纸能力未知' if flags is None else ('输稿器' if flags&1 else '平板')+(' · 双面' if flags&4 else ' · 单面')
            scanners.append(('wia:'+item['name'],note))
    if Path(exe).is_file():
        for name in lines([exe,'--listdevices','--driver','twain']):
            if name.strip():scanners.append(('twain:'+name.strip(),'进纸能力请核对驱动'))
        for name in lines([exe,'--listdevices','--driver','wia']):
            entry='wia:'+name.strip()
            if name.strip() and not any(k==entry for k,_ in scanners):
                scanners.append((entry,'进纸能力未知'))
    from core.hanvon_webscan import PROFILE, webscanner_executable
    if (webscan:=webscanner_executable()) and webscan.is_file():
        scanners.append((PROFILE,'输稿器 · 免调图'))
    return scanners,printers


def picker(app,parent,values):
    from tkinter import ttk
    devices=app.local_preferences.devices
    exe=devices.get('scanner_exe',DEFAULT_CONSOLE)
    box=ttk.Frame(parent)
    box.pack(fill='x')
    choices=[]
    result=queue.Queue()
    def poll():
        if result.empty():
            parent.after(200,poll)
            return
        for old in box.winfo_children():
            if old is not button:old.destroy()
        choices.clear()
        for label,items in zip(('扫描仪','打印机'),result.get()):
            if not items:continue
            combo=ttk.Combobox(box,state='readonly',width=45,values=[label+' · 沿用设置']+[f'{n} · {note}' for n,note in items])
            combo.current(0)
            combo.pack(pady=2)
            def choose(event,kind='scanner' if label=='扫描仪' else 'printer'):
                if event.widget.current()>0 and not values['mfp'].get():values[kind].set(True)
            combo.bind('<<ComboboxSelected>>',choose)
            choices.append((label,combo,items))
        button.configure(state='normal',text='重新检测本机设备' if choices else '未发现设备，点此重试或直接使用文件')
    def discover():
        try:result.put(detect(exe))
        except Exception:result.put(([],[]))
    def start():
        button.configure(text='正在检测…',state='disabled')
        threading.Thread(target=discover,daemon=True).start()
        poll()
    button=ttk.Button(box,text='检测并选择本机设备',command=start)
    button.pack()
    def save():
        import os
        selected={}
        notices=[]
        for label,combo,items in choices:
            if combo.current()<1:continue
            if not (values['mfp'].get() or values['scanner' if label=='扫描仪' else 'printer'].get()):continue
            name=items[combo.current()-1][0]
            if label=='扫描仪':
                from core.hanvon_webscan import PROFILE
                if name!=PROFILE and not Path(exe).is_file():
                    notices.append('需要 NAPS2 才能直连扫描仪。可先用厂商软件扫描，再导入 PDF 或图片。')
                    continue
                selected.update(scanner_profile=name,scanner_exe=exe)
            else:
                if os.name!='nt' and sys.platform=='darwin':
                    lp=shutil.which('lp') or '/usr/bin/lp'
                    if not Path(lp).is_file():
                        notices.append('未找到 macOS 系统打印命令 lp，可先导出批注 PDF 再用预览应用按 100% 打印。')
                        continue
                    selected.update(printer_name=name,print_exe=lp)
                    continue
                paths=[Path(devices.get('print_exe',''))]+[Path(os.environ.get(k,''))/'SumatraPDF/SumatraPDF.exe' for k in ('LOCALAPPDATA','ProgramFiles')]
                path=next((p for p in paths if p.is_file()),None)
                if not path:
                    notices.append('需要 SumatraPDF 才能直接打印。可先导出批注 PDF，用阅读器按实际大小打印。')
                    continue
                selected.update(printer_name=name,print_exe=str(path))
        if selected:app.local_preferences.save_devices(selected)
        return notices
    return save
