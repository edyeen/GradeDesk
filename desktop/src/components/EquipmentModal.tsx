import { useEffect, useRef, useState, type MouseEvent } from 'react';
import { ExternalLink, RefreshCw } from 'lucide-react';
import { api, isStandaloneWebRuntime, pickOpenFile, TOOL_DOWNLOAD_URLS, type ToolDownloadTarget } from '../api';
import type { DeviceDetection, MarkOptions, MarkPreviewGeometry, SystemInfo } from '../types';
import { driverReference, twainProfile, webScanProfile } from '../hanvon';
import { windowsScannerEdit } from '../windowsEquipment';
import { DeviceCalibration } from './DeviceCalibration';
import { Modal } from './Modal';

interface EquipmentModalProps {
  open: boolean;
  info: SystemInfo;
  onClose: () => void;
  onSaved: () => Promise<void>;
  onNotify: (msg: string) => void;
}

export function EquipmentModal({ open, info, onClose, onSaved, onNotify }: EquipmentModalProps) {
  const [tab, setTab] = useState<'equipment' | 'marks'>('equipment');
  const [items, setItems] = useState<string[]>(['computer']);
  const [paperPreset, setPaperPreset] = useState<string>('A4 · 210 × 297 mm');
  const [customW, setCustomW] = useState('210');
  const [customH, setCustomH] = useState('297');
  const [printerName, setPrinterName] = useState('');
  const [scannerProfile, setScannerProfile] = useState('');
  const [quality, setQuality] = useState('driver');
  const [scannerExe, setScannerExe] = useState('');
  const [printExe, setPrintExe] = useState('');
  const [scanDpi, setScanDpi] = useState('300');
  const [detected, setDetected] = useState<DeviceDetection | null>(null);
  const [detecting, setDetecting] = useState(false);
  const [savedDevices, setSavedDevices] = useState<Record<string, string> | null>(null);
  const printerInput = useRef<HTMLInputElement>(null);
  const exeInput = useRef<HTMLInputElement>(null);
  const profileInput = useRef<HTMLInputElement>(null);
  const windows = info.platform === 'windows';
  const scan = windowsScannerEdit(savedDevices ?? {}, scannerExe, scannerProfile, quality);
  const needsFix = windows && scan.changed && !!(scan.exeError || scan.profileError);

  const [marks, setMarks] = useState<MarkOptions>({ wrong: 'circle', hide_correct: false });
  const [markPreview, setMarkPreview] = useState<MarkPreviewGeometry | null>(null);
  const [calBusy,setCalBusy] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const errorBox = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (error) errorBox.current?.scrollIntoView({ block: 'nearest' });
  }, [error]);

  function restoreScanner(devices: Record<string, string>) {
    setScannerProfile(devices.scanner_profile ?? '');
    setScannerExe(devices.scanner_exe ?? '');
    setQuality(devices.hanvon_quality === 'software' ? 'software' : 'driver');
    setPrintExe(devices.print_exe ?? '');
    setScanDpi(devices.scan_dpi ?? '300');
    setError(null);
  }

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setSavedDevices(null);
    setDetected(null);
    setTab('equipment');
    setError(null);
    Promise.all([api.getEquipmentSettings(), api.getMarkSettings()])
      .then(([eqRes, markRes]) => {
        if (cancelled) return;
        setItems(eqRes.equipment.items);
        const [w, h] = eqRes.equipment.paper;
        setCustomW(String(w));
        setCustomH(String(h));
        const matched = Object.entries(info.papers).find(([, dims]) => dims[0] === w && dims[1] === h);
        setPaperPreset(matched ? matched[0] : '__custom__');
        setPrinterName(eqRes.devices.printer_name ?? '');
        setSavedDevices(eqRes.devices);
        restoreScanner(eqRes.devices);
        setMarks(markRes);
      })
      .catch((e) => { if (!cancelled) setError((e as Error).message); });
    return () => { cancelled = true; };
  }, [open, info.papers]);

  useEffect(() => {
    if (!open || tab !== 'marks') return;
    let cancelled=false;
    api.markPreview(marks).then((res) => { if (!cancelled) setMarkPreview(res.geometry); })
      .catch((e: unknown) => { if (!cancelled) setError((e as Error).message); });
    return () => { cancelled=true; };
  }, [open, tab, marks]);

  function toggleItem(key: string) {
    setItems((prev) => (prev.includes(key) ? prev.filter((k) => k !== key) : [...prev, key]));
  }

  function openDownloadLink(e: MouseEvent<HTMLAnchorElement>, target: ToolDownloadTarget) {
    if (isStandaloneWebRuntime()) return;
    e.preventDefault();
    void api.openDownloadPage(target).catch((err: unknown) => setError((err as Error).message));
  }

  async function handleDetect() {
    setDetecting(true);
    setError(null);
    try {
      const res = await api.detectDevices();
      setDetected(res);
      if (res.printers.length > 0) {
        setPrinterName(prev => prev || res.printers[0].name);
      }
      if (!scannerProfile && res.scanners.length > 0 && info.platform === 'macos') {
        setScannerProfile(res.scanners[0].name);
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setDetecting(false);
    }
  }

  async function handleSave() {
    if (!savedDevices) return;
    if (needsFix) {
      setTab('equipment');
      requestAnimationFrame(() => (scan.exeError ? exeInput : profileInput).current?.focus());
      return;
    }
    setSaving(true);
    setError(null);
    try {
      const paperVal: [number, number] | string =
        paperPreset === '__custom__' ? `${customW}x${customH}` : info.papers[paperPreset];
      const deviceUpdates: Record<string, string> = {};
      if (printerName.trim()) {
        deviceUpdates.printer_name = printerName.trim();
        if (info.platform === 'macos') {
          deviceUpdates.print_exe = '/usr/bin/lp';
        }
      }
      if (windows && printExe.trim()) {
        deviceUpdates.print_exe = printExe.trim();
      }
      if (windows) {
        Object.assign(deviceUpdates, scan.updates);
      } else if (scannerProfile.trim()) {
        deviceUpdates.scanner_profile = scannerProfile.trim();
        if (info.platform !== 'macos' && scannerExe.trim()) deviceUpdates.scanner_exe = scannerExe.trim();
      }
      if (deviceUpdates.scanner_profile) {
        deviceUpdates.scan_dpi = String(Math.max(50, Math.min(600, Number(scanDpi) || 300)));
      }
      const saved = await api.saveEquipmentSettings(items, paperVal, Object.keys(deviceUpdates).length ? deviceUpdates : undefined);
      setSavedDevices(saved.devices);
      await api.saveMarkSettings(marks);
      await onSaved();
      onNotify(windows && saved.devices.printer_name && !saved.devices.print_exe
        ? '设置已保存。直接打印还需要 SumatraPDF，安装后请重新保存打印机。也可以先导出 PDF。'
        : '已保存设备、纸张与批注样式');
      onClose();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSaving(false);
    }
  }

  return (
    <Modal
      open={open}
      title="设备、纸张与批注样式"
      subtitle={`当前系统：${info.platform === 'macos' ? 'macOS（原生 CUPS 打印支持）' : windows ? 'Windows' : info.platform}`}
      widthClass="max-w-2xl"
      onClose={()=>{if(!calBusy && !saving)onClose();}}
      footer={
        <>
          <button
            type="button"
            onClick={() => void api.openPrintSettings().catch((e) => setError((e as Error).message))}
            aria-label="打开系统打印设置"
            className="mr-auto inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-xs font-medium text-slate-600 hover:bg-slate-50"
          >
            <ExternalLink className="h-3.5 w-3.5" />
            <span className="hidden sm:inline">打开系统打印设置</span>
          </button>
          <button
            type="button"
            disabled={calBusy || saving} onClick={onClose}
            className="shrink-0 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50"
          >
            取消
          </button>
          <button
            type="button"
            disabled={!savedDevices || saving || calBusy}
            onClick={() => void handleSave()}
            className="shrink-0 rounded-lg bg-[#0D9488] px-3 py-1.5 text-sm font-medium text-white hover:bg-[#0F766E] disabled:opacity-50"
          >
            {saving ? '保存中…' : needsFix ? '检查扫描设置' : '保存设置'}
          </button>
        </>
      }
    >
      {error && (
        <div ref={errorBox} role="alert" className="mb-4 break-words rounded-lg border border-red-200 bg-red-50 px-3.5 py-2.5 text-sm text-red-700">
          {error}
        </div>
      )}

      <div className="mb-5 flex gap-2 border-b border-slate-200">
        {[
          ['equipment', '设备与纸型'],
          ['marks', '批注符号样式'],
        ].map(([id, label]) => (
          <button
            key={id}
            type="button"
            disabled={calBusy} onClick={() => setTab(id as 'equipment' | 'marks')}
            className={`border-b-2 px-3 pb-2.5 text-sm font-medium transition ${
              tab === id
                ? 'border-[#0D9488] text-[#0D9488]'
                : 'border-transparent text-slate-500 hover:text-slate-800'
            }`}
          >
            {label}
          </button>
        ))}
      </div>

      {tab === 'equipment' ? (
        <div className="space-y-5"><fieldset disabled={calBusy || saving || !savedDevices} className="min-w-0 space-y-5">
          {windows && (
            <section aria-label="Windows 首次使用" className="space-y-2 rounded-xl border border-teal-200 bg-teal-50 p-3 text-xs leading-5 text-teal-950">
              <p className="text-sm font-semibold">导入 PDF 或照片、导出 PDF，无需额外工具，可跳过设备连接。</p>
              <div className="flex items-start gap-3">
                <button type="button" className="shrink-0 font-semibold underline underline-offset-2" onClick={() => exeInput.current?.focus()}>连接扫描仪</button>
                <p className="min-w-0 break-words">WIA / TWAIN 直连需要 NAPS2.Console.exe。安装 NAPS2 后，检测并选择扫描仪。</p>
              </div>
              <div className="flex items-start gap-3">
                <button type="button" className="shrink-0 font-semibold underline underline-offset-2" onClick={() => printerInput.current?.focus()}>直接打印</button>
                <p>安装 SumatraPDF，选择 Windows 打印机后点「保存设置」。也可导出 PDF，用阅读器打印。</p>
              </div>
            </section>
          )}
          <div>
            <div className="mb-2 text-sm font-medium text-slate-700">手头已有设备</div>
            <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3">
              {info.equipment_options.map((opt) => {
                const checked = items.includes(opt.key);
                return (
                  <label
                    key={opt.key}
                    className={`flex cursor-pointer items-center gap-2 rounded-lg border px-3 py-2 text-sm transition ${
                      checked
                        ? 'border-teal-400 bg-teal-50/70 text-teal-900'
                        : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-50'
                    }`}
                  >
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() => toggleItem(opt.key)}
                      className="accent-[#0D9488]"
                    />
                    <span>{opt.label}</span>
                  </label>
                );
              })}
            </div>
          </div>

          <div>
            <label className="mb-1.5 block text-sm font-medium text-slate-700">常用纸型</label>
            <select
              value={paperPreset}
              onChange={(e) => setPaperPreset(e.target.value)}
              className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm outline-none focus:border-teal-500"
            >
              {Object.keys(info.papers).map((label) => (
                <option key={label} value={label}>
                  {label}
                </option>
              ))}
              <option value="__custom__">自定义大小（毫米）</option>
            </select>
            {paperPreset === '__custom__' && (
              <div className="mt-2.5 flex items-center gap-2 text-sm">
                <input
                  type="number"
                  value={customW}
                  onChange={(e) => setCustomW(e.target.value)}
                  className="w-24 rounded-lg border border-slate-200 px-2.5 py-1.5 outline-none focus:border-teal-500"
                />
                <span className="text-slate-400">×</span>
                <input
                  type="number"
                  value={customH}
                  onChange={(e) => setCustomH(e.target.value)}
                  className="w-24 rounded-lg border border-slate-200 px-2.5 py-1.5 outline-none focus:border-teal-500"
                />
                <span className="text-xs text-slate-500">mm（范围 70–600）</span>
              </div>
            )}
          </div>

          {info.platform === 'windows' && (scannerProfile === webScanProfile || scannerProfile === twainProfile) && (
            <div className="space-y-2 rounded-xl border border-teal-200 bg-teal-50/50 p-4">
              <label className="block text-sm font-medium text-teal-950">
                汉王 HW-3125 · 扫描画质
                <select
                  className="mt-2 w-full rounded-lg border border-teal-200 bg-white px-3 py-2 text-sm"
                  value={scannerProfile === twainProfile ? 'driver' : quality}
                  onChange={(e) => {
                    if (e.target.value === 'software') setScannerProfile(webScanProfile);
                    setQuality(e.target.value);
                  }}
                >
                  <option value="driver">汉王 TWAIN 调图（推荐）</option>
                  <option value="software">纸羽自动增强（不弹窗）</option>
                </select>
              </label>
              {scannerProfile === twainProfile || quality === 'driver' ? (
                <p className="text-xs leading-5 text-teal-900">
                  保存后，每批扫描会打开汉王窗口。首次请调好亮度、对比度并在驱动中保存。{driverReference}
                  每次核对彩色、300 DPI、纸型和单双面，关闭跳过空白页，保留完整纸边。纸羽直接使用驱动图像。
                </p>
              ) : (
                <p className="text-xs leading-5 text-teal-900">纸羽控制单双面，采集 300 DPI 彩色图像并自动增强，同时保留原图。</p>
              )}
            </div>
          )}

          <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-sm font-medium text-slate-700">本机打印机与扫描仪</span>
              <button
                type="button"
                disabled={detecting}
                onClick={() => void handleDetect()}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
              >
                <RefreshCw className={`h-3.5 w-3.5 ${detecting ? 'animate-spin' : ''}`} />
                {detecting ? '正在检测…' : '检测本机设备'}
              </button>
            </div>
            <div className="mt-3">
              <label htmlFor="equipment-printer" className="mb-1 block text-xs text-slate-500">默认打印机队列名</label>
              <input
                id="equipment-printer"
                ref={printerInput}
                type="text"
                value={printerName}
                onChange={(e) => setPrinterName(e.target.value)}
                placeholder={info.platform === 'macos' ? '例如 EPSON_L3250_Series' : '填写 Windows 打印机名称'}
                className="w-full rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm outline-none focus:border-teal-500"
              />
            </div>
            {detected && (
              <div className="mt-3 space-y-1.5 text-xs">
                <div className="font-medium text-slate-600">打印机</div>
                {detected.printers.length === 0 ? (
                  <p className="text-slate-400">未检测到本机打印机，仍可导出批注 PDF 打印。</p>
                ) : (
                  detected.printers.map((p) => (
                    <button
                      key={p.name}
                      type="button"
                      onClick={() => setPrinterName(p.name)}
                      className={`flex w-full items-center justify-between gap-2 rounded-lg border px-3 py-1.5 text-left transition ${
                        printerName === p.name
                          ? 'border-teal-400 bg-teal-50 text-teal-900'
                          : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-50'
                      }`}
                    >
                      <span className="min-w-0 break-all font-mono font-medium">{p.name}</span>
                      <span className="ml-2 max-w-[45%] shrink-0 text-right text-slate-500">{p.note}</span>
                    </button>
                  ))
                )}
              </div>
            )}
            <div className="mt-4">
              <label className="mb-1.5 block text-xs font-medium text-slate-600">默认扫描设备配置名称</label>
              <input
                type="text"
                value={scannerProfile}
                onChange={(e) => setScannerProfile(e.target.value)}
                placeholder={info.platform === 'macos' ? 'mac-ic:扫描仪名，或从下方检测结果选择' : 'wia:扫描仪名 / twain:扫描仪名 / NAPS2 配置名 / 汉王通道'}
                className="w-full rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm outline-none focus:border-teal-500"
              />
              {info.platform === 'macos' && (
                <label className="mt-2 flex items-center gap-2 text-xs text-slate-500">
                  分辨率 DPI
                  <input
                    type="number"
                    min={50}
                    max={600}
                    value={scanDpi}
                    onChange={(e) => setScanDpi(e.target.value)}
                    className="w-24 rounded-lg border border-slate-200 bg-white px-2 py-1 text-sm outline-none focus:border-teal-500"
                  />
                </label>
              )}
            </div>
            {detected && (
              <div className="mt-3 space-y-1.5 text-xs">
                <div className="font-medium text-slate-600">扫描仪</div>
                {detected.scanners.length === 0 ? (
                  <p className="text-slate-400">未检测到扫描仪，仍可导入已扫描的 PDF 或图片。</p>
                ) : (
                  detected.scanners.map((s) => (
                    <button
                      key={s.name}
                      type="button"
                      onClick={() => setScannerProfile(s.name)}
                      className={`flex w-full items-center justify-between gap-2 rounded-lg border px-3 py-1.5 text-left transition ${
                        scannerProfile === s.name
                          ? 'border-teal-400 bg-teal-50 text-teal-900'
                          : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-50'
                      }`}
                    >
                      <span className="min-w-0 break-all">{s.name}</span>
                      <span className="ml-2 max-w-[45%] shrink-0 text-right text-slate-500">{s.note}</span>
                    </button>
                  ))
                )}
                {scannerProfile && info.platform === 'macos' && (
                  <div className="pt-1">
                    <p className="mb-1 text-xs text-slate-400">扫描入口由页面上的三个扫描按钮决定，这里只需选择扫描仪与 DPI。</p>
                    <label className="block text-xs text-slate-500">
                      分辨率 DPI
                      <input
                        type="number"
                        min={50}
                        max={600}
                        value={scanDpi}
                        onChange={(e) => setScanDpi(e.target.value)}
                        className="mt-1 w-full rounded-lg border border-slate-200 px-2 py-1.5 text-sm outline-none focus:border-teal-500"
                      />
                    </label>
                  </div>
                )}
              </div>
            )}
            {windows && (
              <div className="mt-4 space-y-2 border-t border-slate-200 pt-3 text-xs leading-5 text-slate-600">
                <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
                  <label htmlFor="equipment-console" className="font-medium text-slate-800">扫描程序 · NAPS2.Console.exe</label>
                  <a
                    href={TOOL_DOWNLOAD_URLS.naps2}
                    target="_blank"
                    rel="noopener noreferrer"
                    onClick={(e) => openDownloadLink(e, 'naps2')}
                    className="inline-flex items-center gap-1 text-xs font-medium text-teal-700 hover:text-teal-900 hover:underline"
                  >
                    <ExternalLink className="h-3 w-3" />
                    下载并打开网页（NAPS2）
                  </a>
                </div>
                <div className="flex gap-2">
                  <input
                    ref={exeInput} id="equipment-console" type="text" value={scannerExe}
                    aria-invalid={!!scan.exeError} aria-describedby="equipment-console-help"
                    onChange={e => setScannerExe(e.target.value)}
                    placeholder="C:\Program Files\NAPS2\NAPS2.Console.exe"
                    className="min-w-0 flex-1 rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-sm outline-none focus:border-teal-500 aria-invalid:border-amber-600"
                  />
                  <button
                    type="button"
                    onClick={() => void pickOpenFile('选择 NAPS2.Console.exe', ['exe'])
                      .then(path => { if (path) setScannerExe(path); })
                      .catch((e: unknown) => setError((e as Error).message))}
                    className="shrink-0 rounded-lg border border-slate-200 bg-white px-3 py-1.5 hover:bg-slate-50"
                  >选择程序</button>
                </div>
                <p id="equipment-console-help" aria-live="polite" className={scan.exeError ? 'text-amber-900' : ''}>
                  {scan.exeError || '首次使用默认安装位置可留空。汉王 WebScan 专用通道无需填写。'}
                </p>
                <label htmlFor="equipment-profile" className="block pt-1 font-medium text-slate-800">扫描设备或已有的 NAPS2 配置名</label>
                <input
                  ref={profileInput} id="equipment-profile" type="text" value={scannerProfile}
                  aria-invalid={!!scan.profileError} aria-describedby="equipment-profile-help"
                  onChange={e => setScannerProfile(e.target.value)}
                  placeholder="从检测结果中选择，或填写配置名"
                  className="w-full rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-sm outline-none focus:border-teal-500 aria-invalid:border-amber-600"
                />
                <p id="equipment-profile-help" aria-live="polite" className={scan.profileError ? 'text-amber-900' : ''}>
                  {scan.profileError || (scannerProfile === webScanProfile || scannerProfile === twainProfile
                    ? '汉王 WebScan 请用输稿器，按实际设备选择单面或双面。'
                    : '配置名要与 NAPS2 中保存的名称一致。检测使用已保存的程序，更换程序后请先保存设置再检测。')}
                </p>
                {scan.changed && savedDevices ? (
                  <div className="flex flex-wrap items-center justify-between gap-1 rounded-lg bg-white p-2">
                    <span>扫描设置尚未保存，恢复时会保留其他修改。</span>
                    <button type="button" className="font-medium text-teal-800 underline underline-offset-2"
                      onClick={() => restoreScanner(savedDevices)}>恢复原扫描设置</button>
                  </div>
                ) : (scan.exeError || scan.profileError) && (
                  <p className="text-amber-900">原扫描设置已保留。可以先保存纸型、打印机和批注，再修正扫描设置。</p>
                )}
              </div>
            )}
            {windows && (
              <div className="mt-4 space-y-2 border-t border-slate-200 pt-3 text-xs leading-5 text-slate-600">
                <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
                  <label htmlFor="equipment-sumatra" className="font-medium text-slate-800">打印程序 · SumatraPDF.exe</label>
                  <a
                    href={TOOL_DOWNLOAD_URLS.sumatra}
                    target="_blank"
                    rel="noopener noreferrer"
                    onClick={(e) => openDownloadLink(e, 'sumatra')}
                    className="inline-flex items-center gap-1 text-xs font-medium text-teal-700 hover:text-teal-900 hover:underline"
                  >
                    <ExternalLink className="h-3 w-3" />
                    下载并打开网页（SumatraPDF）
                  </a>
                </div>
                <div className="flex gap-2">
                  <input
                    id="equipment-sumatra" type="text" value={printExe}
                    onChange={e => setPrintExe(e.target.value)}
                    placeholder="C:\Program Files\SumatraPDF\SumatraPDF.exe"
                    className="min-w-0 flex-1 rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-sm outline-none focus:border-teal-500"
                  />
                  <button
                    type="button"
                    onClick={() => void pickOpenFile('选择 SumatraPDF.exe', ['exe'])
                      .then(path => { if (path) setPrintExe(path); })
                      .catch((e: unknown) => setError((e as Error).message))}
                    className="shrink-0 rounded-lg border border-slate-200 bg-white px-3 py-1.5 hover:bg-slate-50"
                  >选择程序</button>
                </div>
              </div>
            )}
          </div>
          </fieldset>
          <DeviceCalibration
            key={JSON.stringify([printerName.trim(), paperPreset, customW, customH])}
            size={paperPreset==='__custom__' ? customW+'x'+customH : info.papers[paperPreset]?.join('x') || ''}
            printer={printerName.trim()} platform={info.platform} scanCapabilities={info.scan_capabilities} setBusy={setCalBusy} />
        </div>
      ) : (
        <div className="space-y-4">
          <div className="grid grid-cols-2 items-center gap-4">
            <div>
              <label className="mb-1.5 block text-sm font-medium text-slate-700">正确标记样式</label>
              <div className="flex gap-3">
                {[
                  [false, '留痕'],
                  [true, '不留痕'],
                ].map(([val, label]) => (
                  <label
                    key={String(val)}
                    className={`flex cursor-pointer items-center gap-2 rounded-lg border px-4 py-2 text-sm ${
                      marks.hide_correct === val
                        ? 'border-teal-400 bg-teal-50/70 text-teal-900'
                        : 'border-slate-200 bg-white text-slate-700'
                    }`}
                  >
                    <input
                      type="radio"
                      name="correct-trace"
                      checked={marks.hide_correct === val}
                      onChange={() => setMarks((m) => ({ ...m, hide_correct: val as boolean }))}
                      className="accent-[#0D9488]"
                    />
                    {label}
                  </label>
                ))}
              </div>
            </div>

            <div>
              <label className="mb-1.5 block text-sm font-medium text-slate-700">错误标记样式</label>
              <div className="flex gap-3">
                {[
                  ['circle', '红圈（○）'],
                  ['cross', '红叉（×）'],
                ].map(([val, label]) => (
                  <label
                    key={val}
                    className={`flex cursor-pointer items-center gap-2 rounded-lg border px-4 py-2 text-sm ${
                      marks.wrong === val
                        ? 'border-teal-400 bg-teal-50/70 text-teal-900'
                        : 'border-slate-200 bg-white text-slate-700'
                    }`}
                  >
                    <input
                      type="radio"
                      name="wrong-style"
                      checked={marks.wrong === val}
                      onChange={() => setMarks((m) => ({ ...m, wrong: val as 'circle' | 'cross' }))}
                      className="accent-[#0D9488]"
                    />
                    {label}
                  </label>
                ))}
              </div>
            </div>
          </div>

          <div>
            <label className="mb-1.5 block text-sm font-medium text-slate-700">正确与半对勾形</label>
            <select
              value={marks.tick ?? ''}
              onChange={(e) =>
                setMarks((m) => {
                  const next = { ...m };
                  if (e.target.value) next.tick = e.target.value;
                  else delete next.tick;
                  return next;
                })
              }
              className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm outline-none focus:border-teal-500"
            >
              <option value="">沿用原勾形</option>
              {info.check_styles.map((style) => (
                <option key={style} value={style}>
                  {style}
                </option>
              ))}
            </select>
          </div>
          <div className="grid grid-cols-2 gap-3">
            <label className="block text-sm text-slate-700">
              批注位置
              <select className="mt-1 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm outline-none focus:border-teal-500" value={marks.placement ?? ''} onChange={e=>setMarks({...marks,placement:e.target.value})}>
                <option value="">原批注位置</option>
                <option value="write_br">书写区右下角</option><option value="write_center">书写区中心</option>
                <option value="question_br">题框右下角</option><option value="question_center">题框中心</option>
              </select>
            </label>
            <label className="block text-sm text-slate-700">
              基准大小
              <select className="mt-1 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm outline-none focus:border-teal-500" value={marks.sizing ?? ''} onChange={e=>setMarks({...marks,sizing:e.target.value})}>
                <option value="">原批注大小</option><option value="fixed">固定 6 × 4.5 mm</option>
                <option value="write">匹配书写区</option><option value="question">匹配题框</option>
              </select>
            </label>
            <p className="col-span-2 text-xs text-slate-500">保存后同步到本次已批作业和以后打开的作业，保留手动定位。已导出的 PDF 需重新导出。</p>
            <label className="block text-sm text-slate-700">
              勾和半对大小（%）
              <select
                value={marks.check_pct ?? 100}
                onChange={(e) => setMarks((m) => ({ ...m, check_pct: Number(e.target.value) }))}
                className="mt-1 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm outline-none focus:border-teal-500"
              >
                {Array.from({ length: 56 }, (_, i) => 25 + i * 5).map((v) => (
                  <option key={v} value={v}>{v}</option>
                ))}
              </select>
            </label>
            <label className="block text-sm text-slate-700">
              错题符号大小（%）
              <select
                value={marks.wrong_pct ?? 100}
                onChange={(e) => setMarks((m) => ({ ...m, wrong_pct: Number(e.target.value) }))}
                className="mt-1 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm outline-none focus:border-teal-500"
              >
                {Array.from({ length: 56 }, (_, i) => 25 + i * 5).map((v) => (
                  <option key={v} value={v}>{v}</option>
                ))}
              </select>
            </label>
          </div>
          <p className="text-xs text-slate-500">100% 时错题画圈贴合整个答题框；对勾与错题打叉大小固定、位于答题框右下角。</p>
          {markPreview && (
            <svg viewBox="0 0 360 90" className="w-full rounded-xl border border-slate-200 bg-white">
              {(['correct', 'partial', 'incorrect'] as const).map((key) => {
                const item = markPreview[key];
                return (
                  <g key={key}>
                    {item.outline && (
                      <rect
                        x={item.outline[0]} y={item.outline[1]}
                        width={item.outline[2] - item.outline[0]} height={item.outline[3] - item.outline[1]}
                        fill="none" stroke="#cbd5e1" strokeDasharray="3,2"
                      />
                    )}
                    {item.hide ? (
                      <text x={item.center} y={30} textAnchor="middle" fontSize="12" fill="#334155">不留痕</text>
                    ) : item.strokes.map((stroke, i) => {
                      if (stroke[0] === 'ellipse') {
                        return <ellipse key={i} cx={stroke[1]} cy={stroke[2]} rx={stroke[3]} ry={stroke[4]}
                          fill="none" stroke="#dc2626" strokeWidth="2" />;
                      }
                      if (stroke[0] === 'line') {
                        return <line key={i} x1={stroke[1]} y1={stroke[2]} x2={stroke[3]} y2={stroke[4]}
                          stroke="#dc2626" strokeWidth="2" strokeLinecap="round" />;
                      }
                      return <polyline key={i} points={stroke[1].map(([x, y]) => `${x},${y}`).join(' ')}
                        fill="none" stroke="#dc2626" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />;
                    })}
                    <text x={item.center} y={74} textAnchor="middle" fontSize="12" fill="#334155">
                      {{ correct: '正确', partial: '半对', incorrect: '错误' }[key]}
                    </text>
                  </g>
                );
              })}
            </svg>
          )}
          <p className="text-xs text-slate-500">已导出的 PDF 不会改变，请重新导出。若正确题不留痕，套印时请关闭打印机的「跳过空白页」。</p>
        </div>
      )}
    </Modal>
  );
}
