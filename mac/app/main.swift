// DM Copilot — native macOS app.
//
// A real Cocoa app (own window, Dock icon, menus, ⌘Q) that shows the DM Copilot interface in a WebKit view
// and runs the Python engine as a child process. It is not a browser: no tabs, no address bar, no Chrome.
//
// Built on your Mac by mac/build_app.sh (swiftc, from Xcode Command Line Tools). The project folder it runs
// from is stored in Info.plist (DMCRepoPath) at build time.

import Cocoa
import WebKit

let port = 8765
let baseURL = URL(string: "http://127.0.0.1:\(port)/")!
let healthURL = URL(string: "http://127.0.0.1:\(port)/api/status")!

let repoPath: String = {
    if let p = Bundle.main.object(forInfoDictionaryKey: "DMCRepoPath") as? String, !p.isEmpty { return p }
    return FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("DM-Hub").path
}()
let logURL = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Logs/DM Copilot.log")

func log(_ s: String) {
    let line = "\(Date()) \(s)\n"
    if let h = try? FileHandle(forWritingTo: logURL) {
        h.seekToEndOfFile(); h.write(line.data(using: .utf8)!); try? h.close()
    } else {
        try? FileManager.default.createDirectory(at: logURL.deletingLastPathComponent(), withIntermediateDirectories: true)
        try? line.write(to: logURL, atomically: true, encoding: .utf8)
    }
}

let splashHTML = """
<!doctype html><html><head><meta charset="utf-8"><style>
html,body{height:100%;margin:0;background:#0f1115;color:#e9e9ec;font:16px -apple-system,system-ui,sans-serif}
.c{height:100%;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:18px}
.d{font-size:64px;animation:r 2.4s ease-in-out infinite}@keyframes r{50%{transform:rotate(20deg) scale(1.06)}}
h1{margin:0;font-size:26px;font-weight:700}#s{color:#9198a6;min-height:1.4em;text-align:center;max-width:70%}
#e{display:none;color:#e8a33d;text-align:center;max-width:70%;white-space:pre-wrap}
</style></head><body><div class="c"><div class="d">🎲</div><h1>DM Copilot</h1><div id="s">Starting…</div><div id="e"></div></div>
<script>function setStatus(t){document.getElementById('s').textContent=t}
function setError(t){var e=document.getElementById('e');e.style.display='block';e.textContent=t;document.querySelector('.d').style.animation='none'}</script>
</body></html>
"""

final class AppDelegate: NSObject, NSApplicationDelegate, WKUIDelegate, WKNavigationDelegate, WKDownloadDelegate {
    var window: NSWindow!
    var web: WKWebView!
    var server: Process?
    var loadedApp = false
    var quitting = false

    // MARK: launch
    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.appearance = NSAppearance(named: .darkAqua)
        buildMenu()
        buildWindow()
        web.loadHTMLString(splashHTML, baseURL: nil)
        DispatchQueue.global(qos: .userInitiated).async { self.start() }
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        window.makeKeyAndOrderFront(nil)
        return true
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }

    func applicationWillTerminate(_ notification: Notification) {
        quitting = true
        stopServer()
    }

    // MARK: window & menus
    func buildWindow() {
        let config = WKWebViewConfiguration()
        config.preferences.javaScriptCanOpenWindowsAutomatically = false
        config.mediaTypesRequiringUserActionForPlayback = []
        config.websiteDataStore = .default()
        // the screens change with every update: never show a saved copy of an older version
        WKWebsiteDataStore.default().removeData(ofTypes: [WKWebsiteDataTypeDiskCache, WKWebsiteDataTypeMemoryCache],
                                                modifiedSince: .distantPast) { log("web cache cleared") }
        web = WKWebView(frame: .zero, configuration: config)
        web.uiDelegate = self
        web.navigationDelegate = self
        if #available(macOS 13.3, *) { web.isInspectable = true }

        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1440, height: 900),
                          styleMask: [.titled, .closable, .miniaturizable, .resizable],
                          backing: .buffered, defer: false)
        window.title = "DM Copilot"
        window.titlebarAppearsTransparent = true
        window.appearance = NSAppearance(named: .darkAqua)
        window.backgroundColor = NSColor(red: 0.06, green: 0.067, blue: 0.082, alpha: 1)
        window.minSize = NSSize(width: 1000, height: 680)
        window.contentView = web
        window.isReleasedWhenClosed = false
        window.tabbingMode = .disallowed
        window.center()
        window.setFrameAutosaveName("DMCopilotMainWindow")
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
    }

    func buildMenu() {
        let main = NSMenu()
        func add(_ title: String, _ items: [NSMenuItem]) {
            let item = NSMenuItem(); let menu = NSMenu(title: title)
            items.forEach { menu.addItem($0) }
            item.submenu = menu; main.addItem(item)
        }
        func mi(_ t: String, _ a: Selector?, _ k: String = "", _ mods: NSEvent.ModifierFlags = [.command], target: AnyObject? = nil) -> NSMenuItem {
            let m = NSMenuItem(title: t, action: a, keyEquivalent: k); m.keyEquivalentModifierMask = mods; m.target = target; return m
        }
        add("DM Copilot", [
            mi("About DM Copilot", #selector(NSApplication.orderFrontStandardAboutPanel(_:))),
            .separator(),
            mi("Hide DM Copilot", #selector(NSApplication.hide(_:)), "h"),
            mi("Hide Others", #selector(NSApplication.hideOtherApplications(_:)), "h", [.command, .option]),
            mi("Show All", #selector(NSApplication.unhideAllApplications(_:))),
            .separator(),
            mi("Quit DM Copilot", #selector(NSApplication.terminate(_:)), "q"),
        ])
        // No Undo/Redo here on purpose: ⌘Z goes to DM Copilot's own undo (game state), not text editing.
        add("Edit", [
            mi("Cut", #selector(NSText.cut(_:)), "x"),
            mi("Copy", #selector(NSText.copy(_:)), "c"),
            mi("Paste", #selector(NSText.paste(_:)), "v"),
            mi("Select All", #selector(NSText.selectAll(_:)), "a"),
        ])
        add("View", [
            mi("Reload", #selector(reloadApp), "r", target: self),
            .separator(),
            mi("Actual Size", #selector(zoomReset), "0", target: self),
            mi("Zoom In", #selector(zoomIn), "+", target: self),
            mi("Zoom Out", #selector(zoomOut), "-", target: self),
            .separator(),
            mi("Enter Full Screen", #selector(NSWindow.toggleFullScreen(_:)), "f", [.command, .control]),
        ])
        add("Window", [
            mi("Minimize", #selector(NSWindow.performMiniaturize(_:)), "m"),
            mi("Zoom", #selector(NSWindow.performZoom(_:))),
            mi("Close Window", #selector(NSWindow.performClose(_:)), "w"),
            .separator(),
            mi("DM Copilot", #selector(showMain), "1", target: self),
            mi("Player Screen", #selector(openPlayerScreen), "2", target: self),
        ])
        add("Help", [
            mi("Open Log", #selector(openLog), target: self),
            mi("Open Data Folder", #selector(openData), target: self),
            mi("DM Copilot on GitHub", #selector(openGitHub), target: self),
        ])
        NSApp.mainMenu = main
    }

    @objc func reloadApp() { loadedApp ? web.load(URLRequest(url: baseURL)) : web.reload() }
    @objc func zoomIn() { web.pageZoom = min(2.0, web.pageZoom + 0.1) }
    @objc func zoomOut() { web.pageZoom = max(0.6, web.pageZoom - 0.1) }
    @objc func zoomReset() { web.pageZoom = 1.0 }
    @objc func showMain() { window.makeKeyAndOrderFront(nil) }

    /// A second window for the TV / second monitor facing the players: the map with only what they know,
    /// whose turn it is, how the party is doing. On a second display it opens there, full screen.
    var playerWindow: NSWindow?
    @objc func openPlayerScreen() {
        if let w = playerWindow { w.makeKeyAndOrderFront(nil); return }
        let cfg = WKWebViewConfiguration()
        cfg.websiteDataStore = .default()
        let pv = WKWebView(frame: .zero, configuration: cfg)
        let screens = NSScreen.screens
        let target = screens.count > 1 ? screens[1] : (NSScreen.main ?? screens[0])
        let size = NSSize(width: min(1280, target.visibleFrame.width), height: min(800, target.visibleFrame.height))
        let w = NSWindow(contentRect: NSRect(origin: .zero, size: size),
                         styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        w.title = "DM Copilot · Player screen"
        w.titlebarAppearsTransparent = true
        w.appearance = NSAppearance(named: .darkAqua)
        w.backgroundColor = NSColor(red: 0.03, green: 0.027, blue: 0.02, alpha: 1)
        w.contentView = pv
        w.isReleasedWhenClosed = false
        w.collectionBehavior = [.fullScreenPrimary]
        let vf = target.visibleFrame
        w.setFrameOrigin(NSPoint(x: vf.midX - size.width / 2, y: vf.midY - size.height / 2))
        NotificationCenter.default.addObserver(forName: NSWindow.willCloseNotification, object: w, queue: .main) { [weak self] _ in
            self?.playerWindow = nil
        }
        playerWindow = w
        pv.load(URLRequest(url: baseURL.appendingPathComponent("table"), cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 30))
        w.makeKeyAndOrderFront(nil)
        if screens.count > 1 { w.toggleFullScreen(nil) }
        log("player screen opened on \(screens.count > 1 ? "the second display" : "this display")")
    }
    @objc func openLog() { NSWorkspace.shared.open(logURL) }
    @objc func openData() { NSWorkspace.shared.open(URL(fileURLWithPath: repoPath).appendingPathComponent("data")) }
    @objc func openGitHub() { NSWorkspace.shared.open(URL(string: "https://github.com/BenSmollan/DM-Hub")!) }

    // MARK: engine
    func status(_ text: String) {
        DispatchQueue.main.async {
            let js = "setStatus(\(String(reflecting: text)))"
            self.web.evaluateJavaScript(js, completionHandler: nil)
        }
    }

    func fail(_ text: String) {
        log("ERROR: \(text)")
        DispatchQueue.main.async {
            self.web.evaluateJavaScript("setError(\(String(reflecting: text + "\n\nDetails: Help → Open Log")))", completionHandler: nil)
        }
    }

    func healthy() -> Bool {
        var req = URLRequest(url: healthURL); req.timeoutInterval = 1.5
        let sem = DispatchSemaphore(value: 0); var ok = false
        URLSession.shared.dataTask(with: req) { _, resp, _ in
            ok = (resp as? HTTPURLResponse)?.statusCode == 200; sem.signal()
        }.resume()
        _ = sem.wait(timeout: .now() + 2)
        return ok
    }

    func shellEnv() -> [String: String] {
        var env = ProcessInfo.processInfo.environment
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        env["PATH"] = "\(home)/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
        env["DMC_PORT"] = "\(port)"
        env["DMC_APP_PATH"] = Bundle.main.bundlePath
        return env
    }

    func start() {
        log("=== starting (repo \(repoPath))")
        guard FileManager.default.fileExists(atPath: repoPath + "/backend") else {
            fail("Can't find the DM Copilot folder at \(repoPath). Run “Install DM Copilot” again from the folder you downloaded.")
            return
        }
        // 0. never reuse an engine left running by an older version: it would skip the update and serve old code
        if healthy() {
            log("an engine is already running: stopping it so the current version starts")
            status("Stopping an old engine…")
            runShell(repoPath + "/mac/stop_engines.sh", ["\(port)"])
        }
        // 1. update + install what changed
        let prep = Process()
        prep.executableURL = URL(fileURLWithPath: "/bin/bash")
        prep.arguments = [repoPath + "/mac/prepare.sh"]
        prep.currentDirectoryURL = URL(fileURLWithPath: repoPath)
        prep.environment = shellEnv()
        let pipe = Pipe()
        prep.standardOutput = pipe; prep.standardError = pipe
        var buffer = Data()
        pipe.fileHandleForReading.readabilityHandler = { h in
            let d = h.availableData
            if d.isEmpty { return }
            buffer.append(d)
            while let nl = buffer.firstIndex(of: 0x0A) {
                let line = String(decoding: buffer[..<nl], as: UTF8.self)
                buffer.removeSubrange(...nl)
                log(line)
                if line.hasPrefix("STATUS: ") { self.status(String(line.dropFirst(8))) }
            }
        }
        do { try prep.run() } catch { fail("Couldn't run setup: \(error.localizedDescription)"); return }
        prep.waitUntilExit()
        pipe.fileHandleForReading.readabilityHandler = nil
        if prep.terminationStatus != 0 {
            fail("Setup didn't finish. If the log mentions Node.js, install it from nodejs.org and reopen DM Copilot.")
            return
        }
        // 2. the engine
        status("Starting the engine…")
        let p = Process()
        p.executableURL = URL(fileURLWithPath: repoPath + "/backend/.venv/bin/python")
        p.arguments = ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "\(port)"]
        p.currentDirectoryURL = URL(fileURLWithPath: repoPath + "/backend")
        p.environment = shellEnv()
        if let h = try? FileHandle(forWritingTo: logURL) { h.seekToEndOfFile(); p.standardOutput = h; p.standardError = h }
        p.terminationHandler = { proc in
            log("engine exited (\(proc.terminationStatus))")
            if !self.quitting { self.fail("The engine stopped unexpectedly. Reopen DM Copilot to start it again.") }
        }
        do { try p.run() } catch { fail("Couldn't start the engine: \(error.localizedDescription)"); return }
        server = p
        for _ in 0..<120 {
            if healthy() { loadApp(); return }
            if !p.isRunning { return }
            Thread.sleep(forTimeInterval: 0.5)
        }
        fail("The engine didn't answer within a minute.")
    }

    @discardableResult
    func runShell(_ script: String, _ args: [String]) -> Int32 {
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/bash")
        p.arguments = [script] + args
        p.environment = shellEnv()
        if let h = try? FileHandle(forWritingTo: logURL) { h.seekToEndOfFile(); p.standardOutput = h; p.standardError = h }
        do { try p.run() } catch { log("couldn't run \(script): \(error)"); return -1 }
        p.waitUntilExit()
        return p.terminationStatus
    }

    func loadApp() {
        DispatchQueue.main.async {
            self.loadedApp = true
            self.web.load(URLRequest(url: baseURL, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 30))
        }
    }

    func stopServer() {
        guard let p = server, p.isRunning else { return }
        p.terminate()                                    // SIGTERM: uvicorn shuts down cleanly
        let deadline = Date().addingTimeInterval(4)
        while p.isRunning && Date() < deadline { Thread.sleep(forTimeInterval: 0.1) }
        if p.isRunning { kill(p.processIdentifier, SIGKILL) }
    }

    // MARK: WKUIDelegate — microphone, dialogs, file pickers, new windows
    @available(macOS 12.0, *)
    func webView(_ webView: WKWebView, requestMediaCapturePermissionFor origin: WKSecurityOrigin,
                 initiatedByFrame frame: WKFrameInfo, type: WKMediaCaptureType,
                 decisionHandler: @escaping (WKPermissionDecision) -> Void) {
        // Our own local page only. macOS still asks the user once ("DM Copilot would like to access the microphone").
        decisionHandler(origin.host == "127.0.0.1" || origin.host == "localhost" ? .grant : .deny)
    }

    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        let a = NSAlert(); a.messageText = message; a.addButton(withTitle: "OK")
        a.beginSheetModal(for: window) { _ in completionHandler() }
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        let a = NSAlert(); a.messageText = message
        a.addButton(withTitle: "OK"); a.addButton(withTitle: "Cancel")
        a.beginSheetModal(for: window) { r in completionHandler(r == .alertFirstButtonReturn) }
    }

    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        let p = NSOpenPanel()
        p.allowsMultipleSelection = parameters.allowsMultipleSelection
        p.canChooseDirectories = false
        p.beginSheetModal(for: window) { r in completionHandler(r == .OK ? p.urls : nil) }
    }

    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration,
                 for navigationAction: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let u = navigationAction.request.url {
            if (u.host == "127.0.0.1" || u.host == "localhost") && u.path.hasPrefix("/table") {
                openPlayerScreen()                                           // our own player-screen window
            } else {
                NSWorkspace.shared.open(u)                                   // target=_blank → default browser
            }
        }
        return nil
    }

    // MARK: WKNavigationDelegate — keep the app on its own page, turn file responses into downloads
    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        if let u = navigationAction.request.url, let host = u.host, host != "127.0.0.1", host != "localhost",
           u.scheme == "http" || u.scheme == "https" {
            NSWorkspace.shared.open(u)
            decisionHandler(.cancel); return
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, decidePolicyFor navigationResponse: WKNavigationResponse,
                 decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        if let r = navigationResponse.response as? HTTPURLResponse,
           let cd = r.value(forHTTPHeaderField: "Content-Disposition"), cd.lowercased().contains("attachment") {
            decisionHandler(.download); return
        }
        decisionHandler(navigationResponse.canShowMIMEType ? .allow : .download)
    }

    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) {
        download.delegate = self
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        if loadedApp { log("load failed: \(error.localizedDescription)") }
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) {
        log("web content process ended; reloading")
        if loadedApp { web.load(URLRequest(url: baseURL)) }
    }

    // MARK: WKDownloadDelegate — save exports to ~/Downloads and show them in Finder
    var pendingDownload: URL?

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String,
                  completionHandler: @escaping (URL?) -> Void) {
        let dir = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask)[0]
        var dest = dir.appendingPathComponent(suggestedFilename)
        let base = dest.deletingPathExtension().lastPathComponent, ext = dest.pathExtension
        var n = 2
        while FileManager.default.fileExists(atPath: dest.path) {
            dest = dir.appendingPathComponent("\(base) \(n)").appendingPathExtension(ext); n += 1
        }
        pendingDownload = dest
        completionHandler(dest)
    }

    func downloadDidFinish(_ download: WKDownload) {
        if let d = pendingDownload { NSWorkspace.shared.activateFileViewerSelecting([d]) }
    }

    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        log("download failed: \(error.localizedDescription)")
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
