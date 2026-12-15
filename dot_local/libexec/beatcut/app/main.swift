// main.swift
// BeatCut のメニューバーのアプリ（~/Applications/BeatCut.app）。画面に出す名前は BeatCut、コマンドは beatcut。
//
// ビルド: chezmoi apply 時に run_onchange_after_52-beatcut-app が swiftc -O main.swift で実行ファイルを作り、
//         Info.plist（LSUIElement）と合わせて BeatCut.app を組み立てる（要 Xcode CLT）
//
// 起動すると 127.0.0.1:8765 を見分ける。
//   beatcut のサーバーが居る    → 借りる（終了してもサーバーは止めない）
//   古い beatcut / ほかのもの    → アラートを出して終わる
//   誰も居ない                  → ログインシェル経由で `beatcut serve --app -p 8765` を子として起動して所有する
// 所有しているサーバーとは標準入出力の JSON の行でやり取りし、ファイルの選択ダイアログ（NSOpenPanel）を
// アプリが出す。標準エラーは ~/Library/Logs/beatcut/server.log に書き、最後の 40 行を手元に持つ。
// 終了は、解析・分離が動いていれば確かめてから、サーバーのプロセスグループへ SIGTERM、12 秒で終わらなければ SIGKILL。

import AppKit
import Foundation
import UniformTypeIdentifiers

let port = 8765
let origin = "http://127.0.0.1:\(port)"
// サーバーは作業プロセスごとに最大 5 秒待って止めるので、その 2 倍に余裕を足した時間だけ待つ
let quitDeadline: TimeInterval = 12
let tailLimit = 40
let alertTailLines = 15
let logURL = FileManager.default.homeDirectoryForCurrentUser
    .appendingPathComponent("Library/Logs/beatcut/server.log")

// MARK: - ポートの見分け

struct ServerStatus {
    let instance: String
    let working: Bool  // 待ち行列に待っている・動いている作業がある
}

enum Probe {
    case beatcut(ServerStatus)
    case old    // beatcut だが api の版が違う、または /api/status の無い古いサーバー
    case other  // 答えるが beatcut ではない
    case busy   // 繋がるが時間内に答えない
    case none   // 誰も待ち受けていない
}

/// 127.0.0.1:8765 へ直接繋ぎ、リダイレクトを追わずに /api/status を尋ねる。結果はメインスレッドで返す.
final class StatusProber: NSObject, URLSessionTaskDelegate {
    private enum Reply { case json(Any?), refused, silent }

    private lazy var session: URLSession = {
        let c = URLSessionConfiguration.ephemeral
        c.timeoutIntervalForRequest = 1
        c.timeoutIntervalForResource = 2
        c.connectionProxyDictionary = [:]
        c.requestCachePolicy = .reloadIgnoringLocalCacheData
        return URLSession(configuration: c, delegate: self, delegateQueue: nil)
    }()

    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
                    completionHandler: @escaping @Sendable (URLRequest?) -> Void) {
        completionHandler(nil)
    }

    /// 200 で JSON なら中身（JSON でなければ nil）、繋がらなければ refused、答えなければ silent.
    private func get(_ path: String, _ done: @escaping (Reply) -> Void) {
        let task = session.dataTask(with: URL(string: origin + path)!) { data, response, error in
            if let e = error as? URLError {
                switch e.code {
                case .cannotConnectToHost, .cannotFindHost: done(.refused)
                case .timedOut: done(.silent)
                default: done(.json(nil))
                }
                return
            }
            guard (response as? HTTPURLResponse)?.statusCode == 200, let data = data else {
                done(.json(nil))
                return
            }
            done(.json(try? JSONSerialization.jsonObject(with: data)))
        }
        task.resume()
    }

    func probe(_ done: @escaping (Probe) -> Void) {
        let finish = { (p: Probe) in DispatchQueue.main.async { done(p) } }
        get("/api/status") { reply in
            switch reply {
            case .refused: finish(.none)
            case .silent: finish(.busy)
            case .json(let st):
                if let st = st as? [String: Any], let service = st["service"] {
                    guard service as? String == "beatcut" else { return finish(.other) }
                    // 1 は beatcut/server.py の API_VERSION と同じ値にする（上げるときは両方を変える）
                    guard (st["api"] as? Int) == 1 else { return finish(.old) }
                    let jobs = st["jobs"] as? [[String: Any]] ?? []
                    let working = jobs.contains { ["queued", "running"].contains($0["status"] as? String ?? "") }
                    return finish(.beatcut(ServerStatus(instance: st["instance"] as? String ?? "", working: working)))
                }
                self.get("/api/project") { reply in
                    switch reply {
                    case .refused: finish(.none)
                    case .silent: finish(.busy)
                    case .json(let project):
                        finish((project as? [String: Any])?["tabs"] != nil ? .old : .other)
                    }
                }
            }
        }
    }
}

// MARK: - サーバーのログ

/// 標準エラーをそのまま server.log に追記する。書けなくてもアプリは動かし続ける.
final class ServerLog {
    private let handle: FileHandle?

    init() {
        let fm = FileManager.default
        try? fm.createDirectory(at: logURL.deletingLastPathComponent(), withIntermediateDirectories: true)
        if !fm.fileExists(atPath: logURL.path) {
            fm.createFile(atPath: logURL.path, contents: nil)
        }
        handle = try? FileHandle(forWritingTo: logURL)
        _ = try? handle?.seekToEnd()
    }

    func write(_ data: Data) {
        try? handle?.write(contentsOf: data)
    }

    func note(_ text: String) {
        let f = DateFormatter()
        f.dateFormat = "yyyy-MM-dd HH:mm:ss"
        write(Data("--- \(f.string(from: Date())) \(text) ---\n".utf8))
    }
}

// MARK: - 子プロセス（サーバー）

/// 受け取ったバイト列を行に切る。最後の改行の後ろは次に回す.
final class LineSplitter {
    private var buffer = Data()

    func feed(_ data: Data) -> [Data] {
        buffer.append(data)
        var lines: [Data] = []
        while let nl = buffer.firstIndex(of: UInt8(ascii: "\n")) {
            lines.append(buffer[buffer.startIndex..<nl])
            buffer = buffer[buffer.index(after: nl)...]
        }
        return lines
    }

    func rest() -> Data? {
        defer { buffer = Data() }
        return buffer.isEmpty ? nil : buffer
    }
}

func shellQuote(_ s: String) -> String { "'" + s.replacingOccurrences(of: "'", with: "'\\''") + "'" }

/// `/bin/zsh -lc <script>` の終了コード（ログインシェルの PATH で動かす）.
func loginShell(_ script: String) -> Int32 {
    let p = Process()
    p.executableURL = URL(fileURLWithPath: "/bin/zsh")
    p.arguments = ["-lc", script]
    p.standardInput = FileHandle.nullDevice
    p.standardOutput = FileHandle.nullDevice
    p.standardError = FileHandle.nullDevice
    do { try p.run() } catch { return -1 }
    p.waitUntilExit()
    return p.terminationStatus
}

func describeWaitStatus(_ st: Int32) -> String {
    let sig = st & 0x7f
    return sig == 0 ? "終了コード \((st >> 8) & 0xff)" : "シグナル \(sig)"
}

/// `beatcut serve --app -p 8765` の子プロセス.
///
/// posix_spawn の POSIX_SPAWN_SETPGROUP（pgroup 0）で、子を自分を頭とする新しいプロセスグループに入れる。
/// beatcut は uv を経て Python のサーバーを起動するので、止めるときはプロセスの pid ではなくグループ（-pid）へ送る。
/// POSIX_SPAWN_CLOEXEC_DEFAULT で 0〜2 番以外の fd を子へ渡さず、SIGPIPE は既定の扱いに戻して渡す。
/// コールバック（onPick / onExit）はメインスレッドで呼ぶ。
final class ServerProcess {
    let pid: pid_t
    private(set) var tail: [String] = []
    private(set) var exited = false
    /// 子が待ち受けを始めたときに知らせた名乗り（/api/status の instance と同じ）
    private(set) var readyInstance: String?
    var onPick: ((Int, String) -> Void)?
    var onExit: ((Int32) -> Void)?

    private var stdinFD: Int32
    private let stdout: FileHandle
    private let stderr: FileHandle

    init(log: ServerLog) throws {
        var inPipe: [Int32] = [0, 0], outPipe: [Int32] = [0, 0], errPipe: [Int32] = [0, 0]
        guard pipe(&inPipe) == 0, pipe(&outPipe) == 0, pipe(&errPipe) == 0 else {
            throw POSIXError(POSIXErrorCode(rawValue: errno) ?? .EIO)
        }
        for fd in [inPipe[1], outPipe[0], errPipe[0]] {
            _ = fcntl(fd, F_SETFD, FD_CLOEXEC)
        }

        var attr: posix_spawnattr_t?
        posix_spawnattr_init(&attr)
        defer { posix_spawnattr_destroy(&attr) }
        posix_spawnattr_setflags(&attr, Int16(POSIX_SPAWN_SETPGROUP | POSIX_SPAWN_CLOEXEC_DEFAULT
                                              | POSIX_SPAWN_SETSIGDEF | POSIX_SPAWN_SETSIGMASK))
        posix_spawnattr_setpgroup(&attr, 0)
        var defaults = sigset_t(), mask = sigset_t()
        sigemptyset(&defaults)
        sigaddset(&defaults, SIGPIPE)
        sigemptyset(&mask)
        posix_spawnattr_setsigdefault(&attr, &defaults)
        posix_spawnattr_setsigmask(&attr, &mask)

        var actions: posix_spawn_file_actions_t?
        posix_spawn_file_actions_init(&actions)
        defer { posix_spawn_file_actions_destroy(&actions) }
        posix_spawn_file_actions_adddup2(&actions, inPipe[0], 0)
        posix_spawn_file_actions_adddup2(&actions, outPipe[1], 1)
        posix_spawn_file_actions_adddup2(&actions, errPipe[1], 2)

        let args = ["/bin/zsh", "-lc", "cd && exec \"$HOME/.local/bin/beatcut\" serve --app -p \(port)"]
        var argv: [UnsafeMutablePointer<CChar>?] = args.map { strdup($0) } + [nil]
        defer { argv.forEach { free($0) } }

        var child: pid_t = 0
        let rc = posix_spawn(&child, "/bin/zsh", &actions, &attr, &argv, environ)
        close(inPipe[0]); close(outPipe[1]); close(errPipe[1])
        guard rc == 0 else {
            close(inPipe[1]); close(outPipe[0]); close(errPipe[0])
            throw POSIXError(POSIXErrorCode(rawValue: rc) ?? .EIO)
        }
        pid = child
        stdinFD = inPipe[1]
        stdout = FileHandle(fileDescriptor: outPipe[0], closeOnDealloc: true)
        stderr = FileHandle(fileDescriptor: errPipe[0], closeOnDealloc: true)
        readStdout()
        readStderr(log)
        reap()
    }

    /// 標準出力はアプリとのやり取りの JSON の行だけ。ready の名乗りを覚え、pick の要求をメインスレッドへ渡す.
    private func readStdout() {
        let lines = LineSplitter()
        stdout.readabilityHandler = { [weak self] h in
            let data = h.availableData
            if data.isEmpty {
                h.readabilityHandler = nil
                return
            }
            for line in lines.feed(data) {
                guard let msg = (try? JSONSerialization.jsonObject(with: line)) as? [String: Any] else { continue }
                switch msg["op"] as? String {
                case "ready":
                    guard let instance = msg["instance"] as? String, !instance.isEmpty else { continue }
                    DispatchQueue.main.async { self?.readyInstance = instance }
                case "pick":
                    guard let n = msg["id"] as? NSNumber, CFGetTypeID(n) != CFBooleanGetTypeID() else { continue }
                    let kind = msg["kind"] as? String ?? ""
                    DispatchQueue.main.async { self?.onPick?(n.intValue, kind) }
                default:
                    continue
                }
            }
        }
    }

    /// 標準エラーは読み続ける（読まないとパイプが詰まってサーバーが止まる）。ログへ書き、最後の行を持つ.
    private func readStderr(_ log: ServerLog) {
        let lines = LineSplitter()
        stderr.readabilityHandler = { [weak self] h in
            let data = h.availableData
            var got: [Data]
            if data.isEmpty {
                h.readabilityHandler = nil
                got = lines.rest().map { [$0] } ?? []
            } else {
                log.write(data)
                got = lines.feed(data)
            }
            let text = got.map { String(decoding: $0, as: UTF8.self) }
            guard !text.isEmpty else { return }
            DispatchQueue.main.async {
                guard let self = self else { return }
                self.tail.append(contentsOf: text)
                if self.tail.count > tailLimit { self.tail.removeFirst(self.tail.count - tailLimit) }
            }
        }
    }

    private func reap() {
        let pid = self.pid
        DispatchQueue.global().async { [weak self] in
            var st: Int32 = 0
            while waitpid(pid, &st, 0) == -1 && errno == EINTR {}
            DispatchQueue.main.async {
                guard let self = self else { return }
                self.exited = true
                self.closeStdin()
                self.onExit?(st)
            }
        }
    }

    /// ダイアログの答えを 1 行の JSON で返す。path が nil なら取り消し.
    func reply(id: Int, path: String?) {
        guard stdinFD >= 0 else { return }
        var msg: [String: Any] = ["id": id]
        if let path = path { msg["path"] = path } else { msg["cancel"] = true }
        guard var data = try? JSONSerialization.data(withJSONObject: msg, options: [.withoutEscapingSlashes])
        else { return }
        data.append(UInt8(ascii: "\n"))
        data.withUnsafeBytes { buf in
            var off = 0
            while off < buf.count {
                let n = Darwin.write(stdinFD, buf.baseAddress! + off, buf.count - off)
                if n < 0 {
                    if errno == EINTR { continue }
                    return  // 子が終わった（EPIPE）。サーバー側は待っている要求を取り消しとして終える
                }
                off += n
            }
        }
    }

    private func closeStdin() {
        if stdinFD >= 0 {
            close(stdinFD)
            stdinFD = -1
        }
    }

    private var groupAlive: Bool { kill(-pid, 0) == 0 || errno == EPERM }

    /// グループへ SIGTERM を送り、quitDeadline 秒で消えなければ SIGKILL。グループが消えたら done.
    ///
    /// 見回りはメインキューで回す。終了の確定を待つ間（.terminateLater）AppKit は run loop を modal panel の
    /// モードで回すので、既定のモードだけの Timer は動かない。メインキューはどのモードでも処理される。
    func stop(_ done: @escaping () -> Void) {
        kill(-pid, SIGTERM)
        let start = Date()
        var killed = false
        func check() {
            let elapsed = Date().timeIntervalSince(start)
            if !groupAlive || (killed && elapsed >= quitDeadline + 3) {
                return done()
            }
            if !killed && elapsed >= quitDeadline {
                killed = true
                kill(-pid, SIGKILL)
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.2, execute: check)
        }
        check()
    }
}

// MARK: - ファイルの選択ダイアログ

/// サーバーの pick の要求に NSOpenPanel で答える。一度に 1 つだけ出す.
final class FilePicker {
    private var showing = false
    private static let songExtensions = ["flac", "wav", "mp3", "m4a", "aiff", "aif"]

    func pick(kind: String, _ done: @escaping (String?) -> Void) {
        guard !showing, kind == "song" || kind == "project" else { return done(nil) }
        showing = true
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = false
        panel.resolvesAliases = true
        if kind == "song" {
            panel.title = "曲を開く"
            panel.message = "曲を選んでください"
            panel.canChooseFiles = true
            panel.canChooseDirectories = false
            panel.allowedContentTypes = Self.songExtensions.compactMap { UTType(filenameExtension: $0) }
        } else {
            panel.title = "プロジェクトを開く"
            panel.message = "プロジェクト（.beatcut）を選んでください"
            panel.canChooseFiles = false
            panel.canChooseDirectories = true
        }
        NSApp.activate(ignoringOtherApps: true)
        panel.begin { [weak self] response in
            self?.showing = false
            done(response == .OK ? panel.url?.path : nil)
        }
    }
}

// MARK: - メニューと全体の流れ

enum ServerState {
    case probing
    case starting(ServerProcess)
    case owned(ServerProcess, instance: String)
    case borrowed
    case stopped
    case quitting
}

final class AppDelegate: NSObject, NSApplicationDelegate {
    private let statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
    private let prober = StatusProber()
    private let picker = FilePicker()
    private lazy var log = ServerLog()
    private var state: ServerState = .probing { didSet { rebuildMenu() } }

    func applicationDidFinishLaunching(_ notification: Notification) {
        let image = NSImage(systemSymbolName: "waveform", accessibilityDescription: "BeatCut")
        image?.isTemplate = true
        statusItem.button?.image = image
        statusItem.button?.toolTip = "BeatCut"
        start()
    }

    // MARK: メニュー

    private func rebuildMenu() {
        let menu = NSMenu()
        menu.autoenablesItems = false
        let label: String
        var canOpen = false
        var canRestart = false
        switch state {
        case .probing, .starting: label = "起動中…"
        case .owned: label = "サーバーを起動しました（127.0.0.1:\(port)）"; canOpen = true
        case .borrowed: label = "ほかで起動したサーバーを使用中"; canOpen = true
        case .stopped: label = "サーバーが止まりました"; canRestart = true
        case .quitting: label = "終了しています…"
        }
        let info = NSMenuItem(title: label, action: nil, keyEquivalent: "")
        info.isEnabled = false
        menu.addItem(info)
        menu.addItem(.separator())
        let open = NSMenuItem(title: "画面を開く", action: #selector(openPage), keyEquivalent: "o")
        open.target = self
        open.isEnabled = canOpen
        menu.addItem(open)
        if canRestart {
            let restart = NSMenuItem(title: "再起動", action: #selector(restart), keyEquivalent: "r")
            restart.target = self
            menu.addItem(restart)
        }
        menu.addItem(.separator())
        let quit = NSMenuItem(title: "終了", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        if case .quitting = state { quit.isEnabled = false }
        menu.addItem(quit)
        statusItem.menu = menu
    }

    @objc private func openPage() {
        NSWorkspace.shared.open(URL(string: origin + "/")!)
    }

    @objc private func restart() {
        start()
    }

    // MARK: 起動

    private func start() {
        state = .probing
        prober.probe { [self] result in
            switch result {
            case .beatcut:
                state = .borrowed
                openPage()
            case .old:
                fatal("ポート \(port) で古い BeatCut のサーバーが動いています",
                      "そのサーバーを止めてから、もう一度起動してください。")
            case .other:
                fatal("ポート \(port) を BeatCut ではないプログラムが使っています",
                      "そのプログラムを止めてから、もう一度起動してください。")
            case .busy:
                fatal("ポート \(port) のサーバーが応答しません",
                      "ポート \(port) を使っているプログラムを止めてから、もう一度起動してください。")
            case .none:
                checkToolsThenLaunch()
            }
        }
    }

    private func checkToolsThenLaunch() {
        DispatchQueue.global().async {
            let missing = ["uv", "ffmpeg"].filter { loginShell("command -v \(shellQuote($0))") != 0 }
            DispatchQueue.main.async { [self] in
                guard missing.isEmpty else {
                    return fatal("\(missing.joined(separator: " と ")) が見つかりません",
                                 "ログインシェル（zsh -l）の PATH で見つかりませんでした。"
                                 + "chezmoi apply で入れてから、もう一度起動してください。")
                }
                launch()
            }
        }
    }

    private func launch() {
        log.note("beatcut serve --app -p \(port) を起動")
        let server: ServerProcess
        do {
            server = try ServerProcess(log: log)
        } catch {
            alert("サーバーを起動できませんでした", "\(error.localizedDescription)")
            state = .stopped
            return
        }
        server.onPick = { [weak self, weak server] id, kind in
            guard let self = self, let server = server else { return }
            guard self.serving(server) else { return server.reply(id: id, path: nil) }
            self.picker.pick(kind: kind) { path in server.reply(id: id, path: path) }
        }
        server.onExit = { [weak self, weak server] status in
            guard let self = self, let server = server else { return }
            self.serverExited(server, status)
        }
        state = .starting(server)
        waitUntilListening(server)
    }

    /// server が所有中で、待ち受けを始めている（ダイアログの要求に答えてよい）.
    private func serving(_ server: ServerProcess) -> Bool {
        switch state {
        case .owned(let s, _): return s === server
        case .starting(let s): return s === server && server.readyInstance != nil
        default: return false
        }
    }

    /// 子が待ち受けるまで /api/status を見続ける。初回は uv が依存を取ってくるので数分かかることがある.
    ///
    /// 所有と決めるのは、/api/status の instance が子の知らせた名乗り（ready）と一致したときだけ。子がまだ
    /// 名乗っていなければ待ち続ける（ほかのサーバーが 8765 を持っていれば、子は bind に失敗して終わり、
    /// serverExited が借りる側に回す）。名乗りと違う beatcut が答えたら、そのサーバーを借り、子は止める。
    private func waitUntilListening(_ server: ServerProcess) {
        prober.probe { [self] result in
            guard case .starting(let current) = state, current === server, !server.exited else { return }
            if case .beatcut(let st) = result, let mine = server.readyInstance {
                if st.instance == mine {
                    state = .owned(server, instance: mine)
                } else {
                    state = .borrowed
                    server.stop {}
                }
                openPage()
                return
            }
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) { self.waitUntilListening(server) }
        }
    }

    /// 子が終わった。ほかのプロセスが先に 8765 を取っていた（子が bind に失敗した）なら借りる側に回る.
    private func serverExited(_ server: ServerProcess, _ status: Int32) {
        let wasReady: Bool
        switch state {
        case .starting(let s) where s === server: wasReady = false
        case .owned(let s, _) where s === server: wasReady = true
        default: return
        }
        prober.probe { [self] result in
            if case .beatcut = result {
                state = .borrowed
                if !wasReady { openPage() }
                return
            }
            state = .stopped
            if !wasReady {
                let lines = server.tail.suffix(alertTailLines).joined(separator: "\n")
                alert("サーバーを起動できませんでした",
                      "beatcut serve が終わりました（\(describeWaitStatus(status))）。\n\n\(lines)\n\n"
                      + "ログ: ~/Library/Logs/beatcut/server.log")
            }
        }
    }

    // MARK: 終了

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        switch state {
        case .owned(let server, let instance):
            state = .quitting
            prober.probe { [self] result in
                if case .beatcut(let st) = result, st.instance == instance, st.working,
                   !confirm("解析を中断して終了しますか", "動いている解析・分離を止めてから終了します。") {
                    state = server.exited ? .stopped : .owned(server, instance: instance)
                    return NSApp.reply(toApplicationShouldTerminate: false)
                }
                stopThenTerminate(server)
            }
            return .terminateLater
        case .starting(let server):
            state = .quitting
            stopThenTerminate(server)
            return .terminateLater
        case .quitting:
            return .terminateCancel
        case .probing, .borrowed, .stopped:
            return .terminateNow
        }
    }

    private func stopThenTerminate(_ server: ServerProcess) {
        server.stop { NSApp.reply(toApplicationShouldTerminate: true) }
    }

    // MARK: アラート

    private func fatal(_ message: String, _ info: String) {
        alert(message, info)
        state = .stopped
        NSApp.terminate(nil)
    }

    private func alert(_ message: String, _ info: String) {
        let a = NSAlert()
        a.messageText = message
        a.informativeText = info
        a.alertStyle = .warning
        NSApp.activate(ignoringOtherApps: true)
        a.runModal()
    }

    private func confirm(_ message: String, _ info: String) -> Bool {
        let a = NSAlert()
        a.messageText = message
        a.informativeText = info
        a.addButton(withTitle: "終了")
        a.addButton(withTitle: "キャンセル")
        NSApp.activate(ignoringOtherApps: true)
        return a.runModal() == .alertFirstButtonReturn
    }
}

signal(SIGPIPE, SIG_IGN)
let app = NSApplication.shared
app.setActivationPolicy(.accessory)
let delegate = AppDelegate()
app.delegate = delegate
app.run()
