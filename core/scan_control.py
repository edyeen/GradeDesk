"""One cancellation event per acquisition. Never reuse it for another feeder job."""
import subprocess
import time



class ScanStopped(Exception):
    def __init__(self, message=None):
        super().__init__(message or '本次扫描已取消，未导入这次的页面。请等进纸停止后整理整叠再扫。')


def check(cancel):
    if cancel is not None and cancel.is_set():
        raise ScanStopped()


def console(args, cancel, timeout, *, on_line=None, **kwargs):
    if cancel is None and on_line is None:
        return subprocess.run(args, capture_output=True, timeout=timeout, **kwargs)
    check(cancel)
    deadline=time.monotonic()+timeout
    if on_line is not None:
        import threading
        stdout_chunks=[]
        stderr_chunks=[]
        with subprocess.Popen(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE,**kwargs) as proc:
            def read_stdout():
                for line in proc.stdout:
                    stdout_chunks.append(line)
                    on_line(line.decode('utf-8',errors='replace').rstrip('\r\n'))
            def read_stderr():
                for chunk in iter(lambda:proc.stderr.read(4096),b''):
                    stderr_chunks.append(chunk)
            out_reader=threading.Thread(target=read_stdout,daemon=True)
            err_reader=threading.Thread(target=read_stderr,daemon=True)
            out_reader.start();err_reader.start()
            try:
                while proc.poll() is None:
                    check(cancel)
                    if time.monotonic()>=deadline:raise subprocess.TimeoutExpired(args,timeout)
                    time.sleep(.1)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:proc.kill()
                out_reader.join(timeout=2);err_reader.join(timeout=2)
            check(cancel)
            return subprocess.CompletedProcess(args,proc.returncode,b''.join(stdout_chunks),b''.join(stderr_chunks))
    with subprocess.Popen(args,stdout=subprocess.PIPE,stderr=subprocess.PIPE,**kwargs) as proc:
        try:
            while True:
                check(cancel)
                try:
                    out,err=proc.communicate(timeout=.2)
                    check(cancel)
                    return subprocess.CompletedProcess(args,proc.returncode,out,err)
                except subprocess.TimeoutExpired:
                    if time.monotonic()>=deadline:raise
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:proc.wait(timeout=2)
                except subprocess.TimeoutExpired:proc.kill()


def show_stop(app, event):
    import tkinter as tk
    from tkinter import ttk
    owner=app.root.grab_current() or app.root
    win=tk.Toplevel(owner)
    win.title('扫描中')
    win.transient(owner.winfo_toplevel())
    win.resizable(False,False)
    label=ttk.Label(win,text='发现多张一起进纸？请立即停止扫描。',padding=16)
    label.pack()
    def stop(*_):
        event.set()
        button.configure(state='disabled',text='正在停止…')
        label.configure(text='请等滚轮停下再整理纸张。')
        return 'break'
    button=ttk.Button(win,text='停止扫描（Esc）',command=stop)
    button.pack(fill='x',padx=16,pady=(0,16))
    actions=ttk.Frame(win)
    def wait_more():
        event.keep_waiting=True
        actions.pack_forget()
    def finish():
        from tkinter import messagebox
        snapshot=getattr(event,'scan_status',None)
        if not snapshot:return
        _,n,two=snapshot
        if messagebox.askyesno('确认扫描完整',f'已收到 {n} 面。请确认滚轮已停止、纸张数量正确、没有重张或缺页。结束接收并导入？',parent=win):
            event.finish_count=n
            actions.pack_forget()
    use=ttk.Button(actions,text='使用已扫描页面继续',command=finish)
    use.pack(side='left',padx=6)
    ttk.Button(actions,text='继续等待',command=wait_more).pack(side='left',padx=6)
    def refresh():
        status=getattr(event,'scan_status',None)
        if not status or status[0]<15 or event.is_set():
            actions.pack_forget()
            if not event.is_set():label.configure(text='扫描中 · 发现多张一起进纸请立即停止')
        else:
            idle,n,two=status
            label.configure(text=f'已收到 {n} 面 · 等待新数据 {idle} 秒')
            if idle>=30:
                use.configure(state='normal' if n and (not two or n%2==0) else 'disabled')
                if not actions.winfo_manager():actions.pack(pady=(0,12))
        win.after(400,refresh)
    refresh()
    win.protocol('WM_DELETE_WINDOW',stop)
    win.bind('<Escape>',stop)
    win.geometry(f'+{app.root.winfo_rootx()+60}+{app.root.winfo_rooty()+80}')
    win.lift()
    win.update_idletasks()
    win.grab_set()
    button.focus_set()
    def dismiss():
        if win.winfo_exists():win.destroy()
        if owner is not app.root and owner.winfo_exists():owner.grab_set()
    return dismiss
