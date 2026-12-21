import Foundation
import Darwin
import ImageCaptureCore

var jsonMode = false

func log(_ text: String) {
    let data = (text + "\n").data(using: .utf8) ?? Data()
    if jsonMode {
        FileHandle.standardError.write(data)
    } else {
        FileHandle.standardOutput.write(data)
    }
}

func emitJSON(_ object: [String: Any]) {
    guard let data = try? JSONSerialization.data(withJSONObject: object, options: [.sortedKeys]),
          let text = String(data: data, encoding: .utf8) else { return }
    FileHandle.standardOutput.write((text + "\n").data(using: .utf8) ?? Data())
}

enum ProbeCommand: String {
    case list
    case probe
    case scan
}

enum DuplexMode: String {
    case auto
    case on
    case off
}

enum ScanUnit: String {
    case flatbed
    case feeder
}

struct Options {
    var command: ProbeCommand = .list
    var scannerIndex = 0
    var scannerName = ""
    var outputDir = FileManager.default.temporaryDirectory.appendingPathComponent("gradedesk-scan-probe").path
    var dpi = 300
    var duplex: DuplexMode = .auto
    var unit: ScanUnit = .feeder
    var waitSeconds = 3.0
    var settleSeconds = 3.0
    var jsonOutput = false
    var paperWidth = 210.0
    var paperHeight = 297.0

    static func usage() -> String {
        """
        用法:
          mac_scanner_helper list [--json] [--wait 秒]
          mac_scanner_helper probe [--name 名称 | --index 序号] [--unit flatbed|feeder] [--wait 秒] [--settle 秒] [--json]
          mac_scanner_helper scan --output 目录 [--name 名称 | --index 序号] [--unit flatbed|feeder] [--dpi 300] [--width 毫米] [--height 毫米] [--duplex auto|on|off] [--wait 秒] [--settle 秒] [--json]

        示例:
          mac_scanner_helper list --json
          mac_scanner_helper scan --output /tmp/scan-test --name "Canon MF750C Series" --unit feeder --dpi 300 --width 210 --height 297 --duplex on --json
        """
    }

    static func parse(_ argv: [String]) throws -> Options {
        guard let first = argv.first, let command = ProbeCommand(rawValue: first) else {
            throw ParseError.message(usage())
        }
        var options = Options()
        options.command = command
        var i = 1
        while i < argv.count {
            let key = argv[i]
            if key == "--json" {
                options.jsonOutput = true
                i += 1
                continue
            }
            guard i + 1 < argv.count else { throw ParseError.message("缺少 \(key) 的值\n\n\(usage())") }
            let value = argv[i + 1]
            switch key {
            case "--index":
                guard let n = Int(value), n >= 0 else { throw ParseError.message("--index 必须是非负整数") }
                options.scannerIndex = n
            case "--name":
                options.scannerName = value
            case "--width":
                guard let n = Double(value), n.isFinite, n > 0 else { throw ParseError.message("--width 必须是正数") }
                options.paperWidth = n
            case "--height":
                guard let n = Double(value), n.isFinite, n > 0 else { throw ParseError.message("--height 必须是正数") }
                options.paperHeight = n
            case "--output":
                options.outputDir = value
            case "--dpi":
                guard let n = Int(value), n > 0 else { throw ParseError.message("--dpi 必须是正整数") }
                options.dpi = n
            case "--duplex":
                guard let mode = DuplexMode(rawValue: value.lowercased()) else {
                    throw ParseError.message("--duplex 只能是 auto、on 或 off")
                }
                options.duplex = mode
            case "--unit":
                guard let unit = ScanUnit(rawValue: value.lowercased()) else {
                    throw ParseError.message("--unit 只能是 flatbed 或 feeder")
                }
                options.unit = unit
            case "--wait":
                guard let seconds = Double(value), seconds > 0 else { throw ParseError.message("--wait 必须是正数") }
                options.waitSeconds = seconds
            case "--settle":
                guard let seconds = Double(value), seconds >= 0 else { throw ParseError.message("--settle 不能为负数") }
                options.settleSeconds = seconds
            default:
                throw ParseError.message("未知参数 \(key)\n\n\(usage())")
            }
            i += 2
        }
        return options
    }
}

enum ParseError: Error {
    case message(String)
}

func indexValues(_ set: IndexSet?) -> [Int] {
    guard let set else { return [] }
    return Array(set)
}

func errorDetail(_ error: Error?) -> String {
    guard let error else { return "<无>" }
    let ns = error as NSError
    return "\(ns.domain) code=\(ns.code) \(error.localizedDescription)"
}

func unitTypeName(_ raw: Int) -> String {
    switch raw {
    case 0: return "Flatbed"
    case 1: return "PositiveTransparency"
    case 2: return "NegativeTransparency"
    case 3: return "DocumentFeeder"
    default: return "Unknown(\(raw))"
    }
}

func documentTypeName(_ raw: Int) -> String {
    switch raw {
    case 0: return "Default"
    case 1: return "A4"
    case 2: return "B5"
    case 3: return "USLetter"
    case 4: return "USLegal"
    case 5: return "A5"
    case 11: return "A3"
    default: return "raw(\(raw))"
    }
}

final class ScannerProbe: NSObject, ICDeviceBrowserDelegate, ICDeviceDelegate, ICScannerDeviceDelegate {
    let options: Options
    var browser: ICDeviceBrowser!
    var scanners: [ICScannerDevice] = []
    var currentScanner: ICScannerDevice?
    var currentUnit: ICScannerFunctionalUnit?

    var localEnumerationDone = false
    var sessionOpened = false
    var sessionOpenError: Error?
    var sessionClosed = false
    var unitSelected = false
    var unitSelectError: Error?
    var scanFinished = false
    var scanError: Error?
    var scannedFiles: [String] = []
    var lastPageTime: TimeInterval = 0
    var cancelled = false

    init(options: Options) {
        self.options = options
    }

    func run() -> Int32 {
        browser = ICDeviceBrowser()
        browser.delegate = self
        browser.browsedDeviceTypeMask = ICDeviceTypeMask(rawValue:
            (1 << 1) | (1 << 8) | (1 << 9) | (1 << 10) | (1 << 11)
        )!
        browser.start()

        _ = pump(until: { self.localEnumerationDone }, timeout: options.waitSeconds)
        _ = pump(until: { false }, timeout: 0.25)

        let code: Int32
        switch options.command {
        case .list:
            code = runList()
        case .probe:
            code = runProbe()
        case .scan:
            code = runScan()
        }

        browser.stop()
        return code
    }

    func pump(until done: () -> Bool, timeout: TimeInterval) -> Bool {
        let deadline = Date().addingTimeInterval(timeout)
        while !done() && Date() < deadline {
            RunLoop.main.run(mode: .default, before: Date().addingTimeInterval(0.05))
        }
        return done()
    }

    func runList() -> Int32 {
        log("ImageCaptureCore 扫描仪枚举结果：\(scanners.count) 台")
        if options.jsonOutput {
            let items: [[String: Any]] = scanners.enumerated().map { i, scanner in
                let transport = scanner.transportType ?? ""
                let note = transport.contains("TCPIP") || transport.contains("Bonjour") ? "ImageCaptureCore · 共享/网络扫描仪" : "ImageCaptureCore · 本机扫描仪"
                return [
                    "name": scanner.name ?? "<未命名>",
                    "transport": transport,
                    "product": scanner.productKind ?? "Scanner",
                    "note": note,
                    "index": i,
                ]
            }
            emitJSON(["ok": true, "scanners": items])
            return 0
        }
        if scanners.isEmpty {
            log("未发现扫描仪。请确认设备已连接，并在“图像捕捉”中可见。")
            return 0
        }
        for (i, scanner) in scanners.enumerated() {
            printScanner(scanner, index: i)
        }
        return 0
    }

    func printScanner(_ scanner: ICScannerDevice, index: Int) {
        let name = scanner.name ?? "<未命名>"
        let product = scanner.productKind ?? "<未知类型>"
        let transport = scanner.transportType ?? "<未知接口>"
        let types = scanner.availableFunctionalUnitTypes.map { $0.intValue }.map(unitTypeName).joined(separator: ",")
        log("[\(index)] \(name)")
        log("    类型: \(product), 接口: \(transport)")
        log("    功能单元: \(types.isEmpty ? "<无>" : types)")
    }

    func selectedScanner() -> ICScannerDevice? {
        if !options.scannerName.isEmpty {
            if let found = scanners.first(where: { ($0.name ?? "") == options.scannerName }) {
                return found
            }
            if options.jsonOutput {
                emitJSON(["ok": false, "error": "找不到扫描仪：\(options.scannerName)"])
            }
            log("错误：找不到扫描仪：\(options.scannerName)")
            return nil
        }
        guard scanners.indices.contains(options.scannerIndex) else {
            if options.jsonOutput {
                emitJSON(["ok": false, "error": "扫描仪序号超出范围"])
            }
            log("错误：--index \(options.scannerIndex) 超出范围，当前只有 \(scanners.count) 台扫描仪。")
            return nil
        }
        return scanners[options.scannerIndex]
    }

    func openSession(_ scanner: ICScannerDevice) -> Bool {
        currentScanner = scanner
        scanner.delegate = self
        let outputURL = URL(fileURLWithPath: options.outputDir, isDirectory: true)
        do {
            try FileManager.default.createDirectory(at: outputURL, withIntermediateDirectories: true, attributes: nil)
        } catch {
            log("错误：无法创建扫描输出目录：\(error.localizedDescription)")
            return false
        }
        scanner.downloadsDirectory = outputURL
        sessionOpened = false
        sessionOpenError = nil
        scanner.requestOpenSession()
        guard pump(until: { self.sessionOpened || self.sessionOpenError != nil }, timeout: 10) else {
            log("错误：等待打开扫描仪会话超时。")
            return false
        }
        if let error = sessionOpenError {
            log("错误：打开扫描仪会话失败：\(errorDetail(error))")
            return false
        }
        let settleStart = Date()
        var types = scanner.availableFunctionalUnitTypes.map { $0.intValue }.map(unitTypeName)
        log("会话已打开")
        log("  +0.00 秒功能单元: \(types.isEmpty ? "<无>" : types.joined(separator: ","))")
        var loadedAfter: TimeInterval? = types.isEmpty ? nil : 0
        if options.settleSeconds > 0 {
            let deadline = settleStart.addingTimeInterval(options.settleSeconds)
            while Date() < deadline {
                _ = pump(until: { false }, timeout: 0.1)
                let next = scanner.availableFunctionalUnitTypes.map { $0.intValue }.map(unitTypeName)
                if next != types {
                    types = next
                    let elapsed = Date().timeIntervalSince(settleStart)
                    log("  +\(String(format: "%.2f", elapsed)) 秒功能单元: \(types.isEmpty ? "<无>" : types.joined(separator: ","))")
                    if !types.isEmpty && loadedAfter == nil { loadedAfter = elapsed }
                }
                if !types.isEmpty { break }
            }
        }
        let elapsed = Date().timeIntervalSince(settleStart)
        if !types.isEmpty {
            let value = loadedAfter ?? elapsed
            log("  最终功能单元: \(types.joined(separator: ","))，加载耗时 \(String(format: "%.2f", value)) 秒")
        } else {
            log("  最终功能单元: <无>，等待 \(String(format: "%.2f", elapsed)) 秒仍无结果")
        }
        return true
    }

    func closeSession(_ scanner: ICScannerDevice) {
        sessionClosed = false
        scanner.requestCloseSession()
        _ = pump(until: { self.sessionClosed }, timeout: 5)
        currentScanner = nil
    }

    func fail(_ message: String, scanner: ICScannerDevice? = nil) -> Int32 {
        if options.jsonOutput { emitJSON(["ok": false, "error": message]) }
        log("错误：\(message)")
        if let scanner = scanner { closeSession(scanner) }
        return 1
    }

    func selectFlatbed(_ scanner: ICScannerDevice) -> Bool {
        unitSelected = false
        unitSelectError = nil
        scanner.requestSelect(ICScannerFunctionalUnitType.flatbed)
        guard pump(until: { self.unitSelected || self.unitSelectError != nil }, timeout: 10) else {
            log("错误：等待选择平板超时。")
            return false
        }
        if let error = unitSelectError {
            log("错误：选择平板失败：\(errorDetail(error))")
            return false
        }
        guard let flatbed = currentUnit as? ICScannerFunctionalUnitFlatbed else {
            log("错误：设备没有返回平板功能单元。")
            return false
        }
        log("平板：已选中")
        log("  支持分辨率: \(indexValues(flatbed.supportedResolutions).prefix(12).map(String.init).joined(separator: ", ")) dpi")
        log("  支持纸张: \(indexValues(flatbed.supportedDocumentTypes).prefix(12).map(documentTypeName).joined(separator: ", "))")
        return true
    }

    func selectDocumentFeeder(_ scanner: ICScannerDevice) -> Bool {
        unitSelected = false
        unitSelectError = nil
        scanner.requestSelect(ICScannerFunctionalUnitType.documentFeeder)
        guard pump(until: { self.unitSelected || self.unitSelectError != nil }, timeout: 10) else {
            log("错误：等待选择输稿器超时。")
            return false
        }
        if let error = unitSelectError {
            log("错误：选择输稿器失败：\(errorDetail(error))")
            return false
        }
        guard let feeder = currentUnit as? ICScannerFunctionalUnitDocumentFeeder else {
            log("错误：设备没有返回输稿器功能单元。")
            return false
        }
        log("输稿器：已选中")
        log("  支持双面扫描: \(feeder.supportsDuplexScanning ? "是" : "否")")
        log("  当前启用双面: \(feeder.duplexScanningEnabled ? "是" : "否")")
        log("  检测到文稿: \(feeder.documentLoaded ? "是" : "否")")
        log("  支持分辨率: \(indexValues(feeder.supportedResolutions).prefix(12).map(String.init).joined(separator: ", ")) dpi")
        log("  支持纸张: \(indexValues(feeder.supportedDocumentTypes).prefix(12).map(documentTypeName).joined(separator: ", "))")
        return true
    }

    func runProbe() -> Int32 {
        guard let scanner = selectedScanner() else { return 1 }
        printScanner(scanner, index: options.scannerIndex)
        guard openSession(scanner) else { return 1 }
        let ok = options.unit == .flatbed ? selectFlatbed(scanner) : selectDocumentFeeder(scanner)
        closeSession(scanner)
        return ok ? 0 : 1
    }

    func setPaperArea(_ unit: ICScannerFunctionalUnit) -> Bool {
        // ICScannerMeasurementUnit uses TWAIN units. The requested size is in mm.
        let unitsPerInch: Double
        switch unit.measurementUnit.rawValue {
        case 0: unitsPerInch = 1
        case 1: unitsPerInch = 2.54
        case 2: unitsPerInch = 6
        case 3: unitsPerInch = 72
        case 4: unitsPerInch = 1440
        case 5: unitsPerInch = Double(unit.resolution)
        case 6: unitsPerInch = 25.4
        default: return false
        }
        guard unitsPerInch > 0 else { return false }
        let scale = unitsPerInch / 25.4
        let width = options.paperWidth * scale
        let height = options.paperHeight * scale
        guard width.isFinite, height.isFinite else { return false }
        unit.scanArea = NSRect(x: 0, y: 0, width: width, height: height)
        let area = unit.scanArea
        // Drivers may round to the nearest pixel or silently clamp to a preset.
        return abs(Double(area.width) - width) <= 0.5 * scale
            && abs(Double(area.height) - height) <= 0.5 * scale
    }

    func runScan() -> Int32 {
        guard let scanner = selectedScanner() else { return 1 }
        signal(SIGTERM, SIG_IGN)
        let stop = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
        stop.setEventHandler { self.cancelled = true }
        stop.resume()
        defer { stop.cancel() }
        guard openSession(scanner) else {
            return fail("无法打开扫描仪会话，请确认扫描仪未被其他程序占用。")
        }

        var actualDuplex = false
        if options.unit == .flatbed {
            guard options.duplex != .on else {
                return fail("稿台仅支持单面扫描。", scanner: scanner)
            }
            guard selectFlatbed(scanner) else {
                return fail("无法选择稿台，请检查扫描仪是否支持稿台扫描。", scanner: scanner)
            }
            guard let flatbed = currentUnit as? ICScannerFunctionalUnitFlatbed else {
                return fail("扫描仪没有返回稿台功能单元。", scanner: scanner)
            }
            let resolutions = indexValues(flatbed.supportedResolutions)
            if let chosen = resolutions.min(by: { abs($0 - options.dpi) < abs($1 - options.dpi) }) {
                flatbed.resolution = chosen
                log("设置分辨率: \(chosen) dpi（请求 \(options.dpi) dpi）")
            } else {
                log("警告：设备未报告支持分辨率，仍请求 \(options.dpi) dpi")
                flatbed.resolution = options.dpi
            }

            flatbed.pixelDataType = .RGB
            guard setPaperArea(flatbed) else {
                return fail("稿台无法按所选纸型扫描，请核对纸张尺寸或导入扫描件。", scanner: scanner)
            }
        } else {
            guard selectDocumentFeeder(scanner) else {
                return fail("无法选择输稿器，请检查扫描仪是否支持输稿器扫描。", scanner: scanner)
            }
            guard let feeder = currentUnit as? ICScannerFunctionalUnitDocumentFeeder else {
                return fail("扫描仪没有返回输稿器功能单元。", scanner: scanner)
            }
            if !feeder.documentLoaded {
                return fail("输稿器没有检测到纸张。请把纸张全部放入输稿器后重试；只扫描一张请点「稿台单面扫描」。", scanner: scanner)
            }

            let shouldDuplex: Bool
            switch options.duplex {
            case .on:
                guard feeder.supportsDuplexScanning else {
                    return fail("此输稿器不支持双面扫描，不能点击「输稿器双面全部」。", scanner: scanner)
                }
                shouldDuplex = true
            case .off:
                shouldDuplex = false
            case .auto:
                shouldDuplex = feeder.supportsDuplexScanning
            }

            feeder.duplexScanningEnabled = shouldDuplex

            let resolutions = indexValues(feeder.supportedResolutions)
            if let chosen = resolutions.min(by: { abs($0 - options.dpi) < abs($1 - options.dpi) }) {
                feeder.resolution = chosen
                log("设置分辨率: \(chosen) dpi（请求 \(options.dpi) dpi）")
            } else {
                log("警告：设备未报告支持分辨率，仍请求 \(options.dpi) dpi")
                feeder.resolution = options.dpi
            }
            guard setPaperArea(feeder) else {
                return fail("输稿器无法按所选纸型扫描，请核对纸张尺寸或导入扫描件。", scanner: scanner)
            }
            actualDuplex = feeder.duplexScanningEnabled
            guard actualDuplex == shouldDuplex else {
                return fail("扫描仪未接受所选的单双面设置。", scanner: scanner)
            }
            log("双面扫描: \(actualDuplex ? "开启" : "关闭")")
        }

        let outputURL = URL(fileURLWithPath: options.outputDir, isDirectory: true)
        do {
            try FileManager.default.createDirectory(at: outputURL, withIntermediateDirectories: true, attributes: nil)
        } catch {
            return fail("无法创建扫描输出目录：\(error.localizedDescription)", scanner: scanner)
        }

        let stamp = Int(Date().timeIntervalSince1970)
        scanner.downloadsDirectory = outputURL
        scanner.documentName = "gradedesk-probe-\(stamp)"
        scanner.documentUTI = "public.jpeg"
        scanner.transferMode = ICScannerTransferMode(rawValue: 0)!

        scannedFiles = []
        scanFinished = false
        scanError = nil
        guard !cancelled else { return fail("扫描已取消。", scanner: scanner) }
        lastPageTime = ProcessInfo.processInfo.systemUptime
        scanner.requestScan()

        while !scanFinished && !cancelled && currentScanner === scanner
            && ProcessInfo.processInfo.systemUptime - lastPageTime < 180 {
            _ = RunLoop.main.run(mode: .default, before: Date().addingTimeInterval(0.05))
        }
        guard currentScanner === scanner else { return fail("扫描仪已断开，未导入本批次。") }
        guard scanFinished && !cancelled else {
            scanner.cancelScan()
            return fail(cancelled ? "扫描已取消。" : "长时间未收到新页面，请检查进纸或扫描仪状态。", scanner: scanner)
        }
        if let error = scanError {
            return fail("扫描失败：\(errorDetail(error))", scanner: scanner)
        }

        closeSession(scanner)
        guard !scannedFiles.isEmpty, Set(scannedFiles).count == scannedFiles.count else {
            return fail("扫描页面为空或重复，请核对原稿后重扫。")
        }
        guard !actualDuplex || scannedFiles.count.isMultiple(of: 2) else {
            return fail("双面扫描缺少正面或背面，请核对原稿后重扫。")
        }
        if options.jsonOutput {
            emitJSON([
                "ok": true,
                "files": scannedFiles,
                "pages": scannedFiles.count,
                "dpi": options.dpi,
                "unit": options.unit.rawValue,
                "duplex": actualDuplex ? "on" : "off",
            ])
        } else {
            log("扫描完成，共 \(scannedFiles.count) 页：")
            for file in scannedFiles {
                log("  \(file)")
            }
        }
        return 0
    }

    // MARK: - ICDeviceBrowserDelegate

    func deviceBrowser(_ browser: ICDeviceBrowser, didAdd device: ICDevice, moreComing: Bool) {
        guard let scanner = device as? ICScannerDevice else { return }
        scanners.append(scanner)
        log("发现扫描仪: \(scanner.name ?? "<未命名>")")
    }

    func deviceBrowser(_ browser: ICDeviceBrowser, didRemove device: ICDevice, moreGoing: Bool) {
        guard let scanner = device as? ICScannerDevice else { return }
        scanners.removeAll { $0 === scanner }
        if currentScanner === scanner {
            currentScanner = nil
        }
    }

    func deviceBrowserDidEnumerateLocalDevices(_ browser: ICDeviceBrowser) {
        localEnumerationDone = true
    }

    // MARK: - ICDeviceDelegate

    func device(_ device: ICDevice, didOpenSessionWithError error: Error?) {
        if device === currentScanner {
            sessionOpenError = error
            sessionOpened = true
        }
    }

    func device(_ device: ICDevice, didCloseSessionWithError error: Error?) {
        if device === currentScanner {
            sessionClosed = true
        }
    }

    func didRemove(_ device: ICDevice) {
        if device === currentScanner {
            currentScanner = nil
        }
    }

    // MARK: - ICScannerDeviceDelegate

    func scannerDevice(_ scannerDevice: ICScannerDevice, didSelect functionalUnit: ICScannerFunctionalUnit, error: Error?) {
        currentUnit = functionalUnit
        unitSelectError = error
        unitSelected = true
    }

    func scannerDevice(_ scannerDevice: ICScannerDevice, didScanTo url: URL) {
        guard scannerDevice === currentScanner, !cancelled else { return }
        lastPageTime = ProcessInfo.processInfo.systemUptime
        scannedFiles.append(url.path)
        log("收到第 \(scannedFiles.count) 面")
    }

    func scannerDevice(_ scannerDevice: ICScannerDevice, didCompleteScanWithError error: Error?) {
        scanError = error
        scanFinished = true
    }
}

do {
    let args = Array(CommandLine.arguments.dropFirst())
    guard !args.isEmpty else {
        log(Options.usage())
        exit(2)
    }
    do {
        let options = try Options.parse(args)
        jsonMode = options.jsonOutput
        exit(ScannerProbe(options: options).run())
    } catch let error as ParseError {
        switch error {
        case .message(let text): log(text)
        }
        exit(2)
    }
} catch {
    log("未预期错误：\(error)")
    exit(1)
}
