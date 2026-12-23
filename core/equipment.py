"""Local hardware preferences independent of assignment data."""
import re
from pathlib import Path

OPTIONS = [('phone','手机'), ('computer','电脑'), ('mfp','打印扫描一体机'),
           ('scanner','独立扫描仪'), ('printer','独立彩印机')]
PAPERS = {'A4 · 210 × 297 mm':[210,297], '16K · 195 × 270 mm':[195,270],
          'A3 · 297 × 420 mm':[297,420], 'A5 · 148 × 210 mm':[148,210], 'B5 · 176 × 250 mm':[176,250]}


def paper_mm(value):
    for label,size in PAPERS.items():
        if value in (label,label.split()[0]):return size[:]
    parts=re.split('[,，xX×]',value)
    if len(parts)!=2 or not all(re.fullmatch(r'[0-9]+(?:\.[0-9]{1,2})?',s.strip()) and 70<=float(s)<=600 for s in parts):
        raise ValueError('请选择纸型或输入宽×高，例如 190×260，单位毫米，范围 70–600。')
    return [int(x) if x.is_integer() else x for x in map(float,parts)]


def paper_label(size):
    return next((label for label,dims in PAPERS.items() if dims==size),'×'.join(f'{n:g}' for n in size))


def paper_picker(parent,size):
    """Return a validated size reader. Do not mutate project dimensions while typing."""
    import tkinter as tk
    from tkinter import ttk
    custom='自定义大小（毫米）'
    label=paper_label(size)
    selected=tk.StringVar(parent,value=label if label in PAPERS else custom)
    combo=ttk.Combobox(parent,textvariable=selected,state='readonly',values=[*PAPERS,custom],width=26)
    combo.pack(fill='x',pady=4)
    fields=ttk.Frame(parent)
    inputs=[]
    for name,value in zip(('宽','高'),size):
        ttk.Label(fields,text=name).pack(side='left')
        v=tk.StringVar(parent,value=f'{value:g}')
        inputs.append(v)
        ttk.Entry(fields,textvariable=v,width=8).pack(side='left',padx=5)
        ttk.Label(fields,text='mm').pack(side='left',padx=(0,10))
    def update(*_):
        if selected.get()==custom:fields.pack(anchor='w',pady=4)
        else:fields.pack_forget()
    selected.trace_add('write',update)
    update()
    return lambda:paper_mm('×'.join(v.get() for v in inputs) if selected.get()==custom else selected.get())



def preferences(local):
    saved=local.equipment()
    items=['computer']
    if 'scanner_profile' in local.devices:items.append('scanner')
    if 'printer_name' in local.devices:items.append('printer')
    if saved:items=[key for key,_ in OPTIONS if key in saved['items']]
    size=(saved or {}).get('paper')
    try:size=paper_mm('×'.join(map(str,size)))
    except (ValueError,TypeError):size=[210,297]
    return dict(items=items,paper=size)


def can_scan(config):
    return bool({'scanner','mfp'}.intersection(config['items']))


def can_print(config):
    return bool({'printer','mfp'}.intersection(config['items']))


def input_actions(config):
    actions=[]
    if can_scan(config):actions.append(('开始整叠扫描',True))
    if 'phone' in config['items']:actions.append(('手机扫码上传','mobile'))
    actions.extend([('导入整叠 PDF',False),('导入电脑中的照片或图片','photos')])
    return actions


def photo_order(files):
    def key(path):
        return [int(s) if s.isdigit() else s.casefold() for s in re.split(r'([0-9]+)',Path(path).name)]
    return sorted(files,key=key)


def read_photos(files,paper=None):
    import base64
    from PIL import Image,ImageOps
    from core.image_store import encode_jpeg
    import numpy as np
    pages=[]
    for i,path in enumerate(files,1):
        with Image.open(path) as image:
            if image.width*image.height>64_000_000:raise ValueError(f'第 {i} 张照片过大，请降低分辨率。')
            image.thumbnail((3600,3600))
            rgb=ImageOps.exif_transpose(image).convert('RGB')
            from core.mobile import correct_photo
            pixels=correct_photo(np.asarray(rgb),paper) if paper else np.asarray(rgb)
            pages.append({'name':f'照片 {i}','image':base64.b64encode(encode_jpeg(pixels)).decode(),'pdf_mm':None})
    return pages


def update_actions(app):
    if not hasattr(app,'equipment'):return
    config=app.equipment
    label='整叠扫描或导入' if can_scan(config) else (
        '手机上传或导入文件' if 'phone' in config['items'] else '导入 PDF 或图片')
    app.stack_button.configure(text=label)
    if hasattr(app,'output_hint'):
        app.output_hint.configure(text='套印请选择实际大小 100% 和单面。首次套印先试印一张。'
            if can_print(config) else '不用连接打印机。点击「导出带原卷的批改 PDF」即可查看电子批改卷。')
        app.digital_export.configure(style='TButton' if can_print(config) else 'Primary.TButton')
    for check in getattr(app,'feed_options',[]):
        if can_print(config):
            if not check.winfo_manager():check.pack(anchor='w',pady=(8,0))
        else:check.pack_forget()
    for _,_,button,pdf in getattr(app,'print_faces',{}).values():
        if can_print(config):
            if not button.winfo_manager():button.pack(side='left',before=pdf,padx=(0,6))
        else:button.pack_forget()


def show(app):
    from core import dialog_ui
    import tkinter as tk
    from tkinter import ttk,messagebox
    dialog=tk.Toplevel(app.root)
    dialog.title('设备与纸张')
    dialog.transient(app.root)
    body=dialog_ui.form(dialog,14)
    ttk.Label(body,text='选择已有设备，可随时修改',style='Title.TLabel').pack(anchor='w')
    from core.platform_utils import is_macos
    platform_note='在 macOS 电脑上运行。已有 PDF 或图片就能试用。' if is_macos() else '在 Windows 电脑上运行。已有 PDF 或图片就能试用。'
    ttk.Label(body,text=platform_note,style='Muted.TLabel').pack(anchor='w',pady=4)
    values={}
    grid=ttk.Frame(body)
    grid.pack(fill='x')
    for i,(key,label) in enumerate(OPTIONS):
        values[key]=tk.BooleanVar(dialog,value=key in app.equipment['items'])
        ttk.Checkbutton(grid,text=label,variable=values[key]).grid(row=i//2,column=i%2,sticky='w',pady=3,padx=(0,20))
    ttk.Label(body,text='常用纸型').pack(anchor='w',pady=(12,4))
    paper=ttk.Frame(body);paper.pack(fill='x')
    read_size=paper_picker(paper,app.equipment['paper'])
    from core.discovery import picker
    save_devices=picker(app,body,values)
    hint=tk.StringVar(dialog)
    def preview(*_):
        config=dict(items=[k for k,v in values.items() if v.get()])
        modes=['PDF / 图片导入']
        if 'phone' in config['items']:modes.append('手机扫码')
        if can_scan(config):modes.append('整叠扫描')
        if can_print(config):modes.append('原卷套印')
        modes.append('PDF 导出')
        hint.set(' · '.join(modes))
    for v in values.values():v.trace_add('write',preview)
    preview()
    ttk.Label(body,textvariable=hint,wraplength=350,style='Muted.TLabel').pack(anchor='w',pady=12)
    def save():
        try:
            size=read_size()
            notices=save_devices()
            items=[k for k,v in values.items() if v.get()]
            app.local_preferences.save_equipment(items,size)
        except (OSError,ValueError) as exc:
            messagebox.showerror('无法保存设备',str(exc),parent=dialog)
            return
        app.equipment=dict(items=items,paper=size[:])
        if not app.path and not app.project['blank'] and not app.project['submissions']:
            app.paper.set(','.join(map(str,size)))
        update_actions(app)
        if hasattr(app,'update_print_status'):app.update_print_status()
        if notices:messagebox.showinfo('偏好已保存，设备尚未直连','\n'.join(notices),parent=dialog)
        dialog.destroy()
    from core.device_help import show as help_devices
    buttons=dialog_ui.action_bar(dialog)
    ttk.Button(buttons,text='设备连不上？',command=lambda:help_devices(dialog)).pack(side='left')
    ttk.Button(buttons,text='保存并使用',command=save,style='Primary.TButton').pack(side='right')
    dialog.grab_set()
