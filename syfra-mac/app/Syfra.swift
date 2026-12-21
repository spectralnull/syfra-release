import AppKit
import Foundation
import WebKit

// A native window around the installed terminal. Closing it leaves the user's jobs running.
private struct Session: Decodable {
    let port: Int
    let secret: String
}

final class SyfraApp: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate {
    private var window: NSWindow!
    private var view: WKWebView!
    private let origin = "http://127.0.0.1:18474"

    func applicationDidFinishLaunching(_ notification: Notification) {
        let main = NSMenu()
        func menu(_ title: String) -> NSMenu {
            let item = NSMenuItem()
            let submenu = NSMenu(title: title)
            main.addItem(item)
            item.submenu = submenu
            return submenu
        }
        let app = menu("Syfra")
        app.addItem(withTitle: "Sobre o Syfra", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        app.addItem(withTitle: "Abrir dados e logs", action: #selector(showFolder), keyEquivalent: "").target = self
        app.addItem(.separator())
        app.addItem(withTitle: "Fechar janela e manter serviços", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        let edit = menu("Editar")
        for (label, selector, key) in [("Desfazer", "undo:", "z"), ("Recortar", "cut:", "x"),
                                        ("Copiar", "copy:", "c"), ("Colar", "paste:", "v"),
                                        ("Selecionar tudo", "selectAll:", "a")] {
            edit.addItem(withTitle: label, action: NSSelectorFromString(selector), keyEquivalent: key)
        }
        let win = menu("Janela")
        win.addItem(withTitle: "Reconectar ao painel", action: #selector(connect), keyEquivalent: "r").target = self
        win.addItem(withTitle: "Minimizar", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        win.addItem(withTitle: "Fechar", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        NSApp.mainMenu = main
        NSApp.windowsMenu = win
        window = NSWindow(contentRect: NSRect(x:0, y:0, width:1280, height:800),
                          styleMask: [.titled, .closable, .resizable, .miniaturizable],
                          backing: .buffered, defer: false)
        window.title = "Syfra"
        window.isReleasedWhenClosed = false
        window.minSize = NSSize(width:760, height:540)
        window.appearance = NSAppearance(named: .darkAqua)
        window.center()
        window.setFrameAutosaveName("Syfra")
        view = WKWebView(frame: .zero, configuration: WKWebViewConfiguration())
        view.navigationDelegate = self
        view.uiDelegate = self
        view.underPageBackgroundColor = NSColor(calibratedWhite:0.055, alpha:1)
        window.contentView = view
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps:true)
        connect()
    }

    private var support: URL {
        FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Library/Application Support/Syfra")
    }

    @objc private func showFolder() { NSWorkspace.shared.open(support) }

    @objc private func connect() {
        guard let id = Bundle.main.object(forInfoDictionaryKey:"SyfraRelease") as? String,
              id.range(of:"^[0-9a-f]{16}$", options:.regularExpression) != nil else {
            fail()
            return
        }
        let release = support.appendingPathComponent("releases/" + id)
        window.title = "Syfra · Conectando…"
        DispatchQueue.global(qos:.userInitiated).async {
            let launcher = Process()
            let output = Pipe()
            launcher.currentDirectoryURL = release.appendingPathComponent("runtime")
            launcher.executableURL = release.appendingPathComponent("venv/bin/python3")
            launcher.arguments = ["-E", "-s", "-B", "-m", "syfra_mac.launch"]
            launcher.standardOutput = output
            launcher.standardError = FileHandle.nullDevice
            do {
                try launcher.run()
                let data = output.fileHandleForReading.readDataToEndOfFile()
                launcher.waitUntilExit()
                let session = try JSONDecoder().decode(Session.self, from:data)
                guard launcher.terminationStatus == 0, session.port == 18474,
                      session.secret.count == 64 else { throw CocoaError(.fileReadCorruptFile) }
                DispatchQueue.main.async { self.load(session.secret) }
            } catch { DispatchQueue.main.async { self.fail() } }
        }
    }

    private func fail() {
        let alert = NSAlert()
        alert.messageText = "O painel do Syfra não respondeu."
        alert.informativeText = "Confira a porta 18474 e logs/terminal.log em Abrir dados e logs. Para tentar de novo, use Janela → Reconectar ao painel."
        alert.runModal()
    }

    private func load(_ value: String) {
        guard let cookie = HTTPCookie(properties: [
            .domain:"127.0.0.1", .path:"/", .name:"syfra_mac", .value:value,
            .discard:"TRUE", HTTPCookiePropertyKey(rawValue: "HttpOnly"):"TRUE"
        ]), let address = URL(string:origin + "/#research/actions") else {
            fail()
            return
        }
        view.configuration.websiteDataStore.httpCookieStore.setCookie(cookie) {
            self.window.title = "Syfra"
            self.view.load(URLRequest(url:address))
        }
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = action.request.url else { decisionHandler(.cancel); return }
        let local = url.scheme == "http" && url.host == "127.0.0.1" && url.port == 18474 && url.user == nil
        if action.shouldPerformDownload && (local || url.absoluteString.hasPrefix("blob:" + origin + "/")) {
            decisionHandler(.download)
        } else if local {
            decisionHandler(.allow)
        } else {
            decisionHandler(.cancel)
            if url.scheme == "https" && action.navigationType == .linkActivated { NSWorkspace.shared.open(url) }
        }
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse,
                  suggestedFilename: String, completionHandler: @escaping (URL?) -> Void) {
        let panel = NSSavePanel()
        panel.nameFieldStringValue = (suggestedFilename as NSString).lastPathComponent
        panel.beginSheetModal(for:window) { answer in completionHandler(answer == .OK ? panel.url : nil) }
    }

    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        let panel = NSOpenPanel()
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.canChooseDirectories = false
        panel.beginSheetModal(for:window) { answer in completionHandler(answer == .OK ? panel.urls : nil) }
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        let alert = NSAlert()
        alert.messageText = message
        alert.addButton(withTitle:"Confirmar")
        alert.addButton(withTitle:"Cancelar")
        alert.beginSheetModal(for:window) { answer in completionHandler(answer == .alertFirstButtonReturn) }
    }
}

let app = NSApplication.shared
let delegate = SyfraApp()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
