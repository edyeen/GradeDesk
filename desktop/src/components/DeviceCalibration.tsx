import { useScanProgress } from '../useScanProgress';
import { useEffect, useState } from 'react';
import { api, pickOpenFile, pickSaveFile } from '../api';

type Props = { size:string; printer:string; platform?:string; scanHint?:string; scanCapabilities?:{flatbed:boolean;feeder:boolean;feeder_duplex:boolean}; setBusy:(busy:boolean)=>void };
type Status = { length:number; calibrated:boolean; shifts?:number[]|null; source?:string; rotated?:number };

export function DeviceCalibration({size,printer,platform,scanHint,scanCapabilities,setBusy}:Props) {
  const [status,setStatus]=useState<Status>();
  const [checked,setChecked]=useState(false);
  const [action,setAction]=useState('');
  const {setScanning, scanMessage, stopScan, stopping} = useScanProgress();
  const [message,setMessage]=useState('');
  const [error,setError]=useState('');
  const [manual,setManual]=useState<[string,string,string,string]>(['0','0','0','0']);
  const isMac=platform==='macos';

  useEffect(()=>{
    let active=true;
    setChecked(false);
    setMessage('');
    setError('');
    setAction('');
    setManual(['0','0','0','0']);
    const timer=setTimeout(()=>api.deviceSheet('status',size,printer)
      .then(res=>{
        if(!active)return;
        setStatus(res);
        if(res.shifts && res.shifts.length>=4){
          setManual([0,1,2,3].map(i=>String(res.shifts![i])) as [string,string,string,string]);
        }
      })
      .catch(e=>{if(active)setError(e.message);}),200);
    return ()=>{active=false;clearTimeout(timer);};
  },[size,printer]);

  async function run(kind:string,scanMode?:'flatbed'|'feeder') {
    setAction(kind);setBusy(true);setError('');setMessage('');
    try {
      let path:string|null=null;
      let shifts:[number,number,number,number]|null=null;
      if(kind==='export') path=await pickSaveFile('导出校准纸','纸羽校准纸_'+size+'.pdf',['pdf']);
      if(kind==='import') {
        const exts=isMac?['pdf','png','jpg','jpeg','heic','heif','webp']:['pdf','png','jpg','jpeg','webp'];
        path=await pickOpenFile('导入扫描件或手机拍照测试纸',exts);
      }
      if(!path && (kind==='import'||kind==='export'))return;
      if(kind==='manual') {
        if(manual.some(v=>!v.trim())) throw new Error('请填全四项偏移，没有偏移的项填 0。');
        const parsed=manual.map(v=>Number(v.trim()));
        if(parsed.some(v=>!Number.isFinite(v))) throw new Error('请输入有效的毫米数字（范围 −25 到 25）。');
        shifts=parsed as [number,number,number,number];
      }
      const res=await api.deviceSheet(kind,size,printer,path,checked,shifts,scanMode,setScanning(kind==='scan'));
      setStatus(res);
      if(res.shifts && res.shifts.length>=4){
        setManual([0,1,2,3].map(i=>String(res.shifts![i])) as [string,string,string,string]);
      }
      if(kind==='import'||kind==='scan') setChecked(false);
      if(kind==='clear') {
        setManual(['0','0','0','0']);
        setMessage('已清除当前设备与纸型的校准记录。');
      } else if(res.shifts && (kind==='import'||kind==='scan'||kind==='manual')) {
        const prefix=res.source==='photo'
          ? '已自动识别拍照件四边并拉正，已保存（正反面共用）。'
          : res.source==='manual'
            ? '已保存手动偏移（正反面共用）。'
            : res.rotated
              ? '已自动纠正方向并保存（正反面共用）。'
              : '已保存，正反面共用。';
        setMessage(prefix+'上、下两处的横纵偏差（毫米）为 '+res.shifts.slice(0,4).join('、')+'。请保存设备设置。');
      } else {
        setMessage(kind==='print'?'已提交打印，请测量纸上的两条线。':'已导出。请选相同纸型，按实际大小打印。');
      }
    } catch(e) {setError((e as Error).message);}
    finally {setScanning(false);setAction('');setBusy(false);}
  }

  const btn='rounded-lg border bg-white px-3 py-2 text-sm disabled:opacity-40';
  const primary='rounded-lg bg-teal-700 px-3 py-2 text-sm text-white disabled:opacity-40';

  return <section className="space-y-3 rounded-xl border border-teal-200 bg-teal-50 p-4 text-sm">
    <div className="flex flex-wrap items-center justify-between gap-2 font-semibold">
      <span>纸张校准 · {size} mm</span>
      <span className="flex items-center gap-2">
        <span className={status?.calibrated?'text-teal-700':'text-amber-700'}>
          {status ? status.calibrated?'已校准 · 正反面共用':'首次套印请校准一次':''}
        </span>
        {status?.calibrated && (
          <button type="button" disabled={!!action} onClick={()=>void run('clear')}
            className="rounded border border-teal-300 bg-white px-2 py-0.5 text-xs font-normal text-slate-600 hover:bg-slate-50 disabled:opacity-40">
            清除校准
          </button>
        )}
      </span>
    </div>
    {status?.calibrated && status.shifts && status.shifts.length>=4 && (
      <p className="rounded-lg bg-white/80 px-3 py-1.5 text-xs text-teal-900">
        当前偏差（mm）：上方 X {status.shifts[0]} / Y {status.shifts[1]} · 下方 X {status.shifts[2]} / Y {status.shifts[3]}
      </p>
    )}
    {status && <>
      <p>① 同一张纸完成测距和五点校准。按实际大小 100% 打印，关闭适应页面。</p>
      <div className="flex flex-wrap gap-2">
        <button type="button" disabled={!!action||!printer} className={btn} onClick={()=>void run('print')}>直接打印测试纸</button>
        <button type="button" disabled={!!action} className={btn} onClick={()=>void run('export')}>导出测试纸 PDF</button>
      </div>
      <p>② 用尺量中央十字的横线和竖线，两端刻度之间都应为 {status.length} 毫米。若不符，请检查纸型与缩放后重印。</p>
      <label className="flex gap-2 font-semibold">
        <input disabled={!!action} type="checkbox" checked={checked} onChange={e=>setChecked(e.target.checked)}/>
        已确认两条线的长度正确
      </label>
      <p>
        {isMac
          ? '③ 一张校准纸正面朝下放到稿台，点「稿台扫描并校准」；若走输稿器，把纸放入进纸盒点「输稿器扫描并校准」。也可导入扫描件或手机拍照图（支持 PDF / JPG / PNG / HEIC）。手机拍照请平放在深色或木色桌面、拍全四个纸角且勿裁切，系统会自动拉正并纠偏方向；请勿直接导入原始测试 PDF。'
          : '③ 双点朝左上，只扫正面：一张纸放稿台点「稿台扫描并校准」，放输稿器点「输稿器扫描并校准」。也可导入扫描件或手机拍照图（手机拍照请平放在深色或木色桌面、拍全四个纸角，系统会自动拉正）。请勿直接导入原始测试 PDF。'}
      </p>
      {scanHint && <p className="rounded-lg bg-white p-2 text-xs leading-5 text-teal-900">校准使用已保存的扫描仪。{scanHint}</p>}
      <div className="flex flex-wrap gap-2">
        {scanCapabilities?.flatbed !== false && (
          <button type="button" disabled={!checked||!!action} className={primary} onClick={()=>void run('scan','flatbed')}>
            稿台扫描并校准
          </button>
        )}
        {scanCapabilities?.feeder !== false && (
          <button type="button" disabled={!checked||!!action} className={scanCapabilities?.flatbed === false ? primary : btn} onClick={()=>void run('scan','feeder')}>
            输稿器扫描并校准
          </button>
        )}
        <button type="button" disabled={!checked||!!action} className={btn} onClick={()=>void run('import')}>
          导入照片或扫描件并校准
        </button>
        {action==='scan' && <button type="button" className={btn} disabled={stopping} onClick={stopScan}>停止扫描</button>}
      </div>
      {scanMessage && <p role="status">{scanMessage}</p>}
      <details className="rounded-lg border border-teal-200/80 bg-white/75 px-3 py-2 text-xs text-slate-700">
        <summary className="cursor-pointer font-medium text-teal-900">手动输入偏移（不想拍照或扫描时可直接填）</summary>
        <div className="mt-2.5 space-y-2">
          <p className="text-slate-600">
            填实测偏差（毫米，−25 到 25）：印偏右/下填正数，印偏左/上填负数。例如整体偏左 1.5 mm 时，上方 X 与下方 X 均填 −1.5。
          </p>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
            {(['上方 X','上方 Y','下方 X','下方 Y'] as const).map((label,i)=>(
              <label key={label} className="flex flex-col gap-1">
                <span className="text-slate-600">{label} (mm)</span>
                <input type="number" step="0.1" min={-25} max={25} disabled={!!action}
                  value={manual[i]}
                  onChange={e=>setManual(prev=>{const next=[...prev] as [string,string,string,string];next[i]=e.target.value;return next;})}
                  className="rounded border border-slate-200 bg-white px-2 py-1 text-sm outline-none focus:border-teal-500" />
              </label>
            ))}
          </div>
          <button type="button" disabled={!!action} onClick={()=>void run('manual')}
            className="rounded-lg border border-teal-600 bg-white px-3 py-1.5 text-xs font-medium text-teal-800 hover:bg-teal-50 disabled:opacity-40">
            保存手动偏移
          </button>
        </div>
      </details>
    </>}
    {action && <p>正在处理，请稍候…</p>}
    {message && <p className="text-teal-900">{message}</p>}
    {error && <p className="text-red-700 whitespace-pre-line break-words">{error}</p>}
  </section>;
}
