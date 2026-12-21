using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;

[assembly: AssemblyTitle("syfra")]
[assembly: AssemblyProduct("syfra")]
[assembly: AssemblyDescription("Terminal quantitativo para Windows")]
[assembly: AssemblyVersion("0.1.0.6")]
[assembly: AssemblyFileVersion("0.1.0.6")]
[assembly: AssemblyInformationalVersion("0.1.0-preview.6")]

namespace SyfraDesktop {
    internal static class Launcher {
        [STAThread]
        private static void Main(string[] args) {
            string view = PortablePackage.LaunchView(args);
            if (view == null) return;
            Application.EnableVisualStyles();
            Application.SetCompatibleTextRenderingDefault(false);
            try {
                if (PortablePackage.StartIfBundled(args)) return;
                string release = AppDomain.CurrentDomain.BaseDirectory;
                RequireDistribution(release);
                Application.Run(new DesktopForm(release, view));
            }
            catch (Exception ex) { MessageBox.Show(ex.Message, "syfra", MessageBoxButtons.OK, MessageBoxIcon.Error); }
        }

        private static void RequireDistribution(string release) {
            foreach (string name in new[] { "release.json", "MANIFEST.sha256", @"terminal\desktop-terminal.mjs",
                                            @"bundle\bridges.mjs", @"bundle\dist\index.html" }) {
                if (!File.Exists(Path.Combine(release, name)))
                    throw new FileNotFoundException("Esta pasta contém apenas parte do syfra. Abra o executável portátil ou extraia o ZIP completo da distribuição.");
            }
        }

        internal static string BundledNode(string release) {
            return Path.Combine(release, "runtime", "node", "node.exe");
        }

        internal static string PortableNode(string release) {
            var descriptor = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(
                File.ReadAllText(Path.Combine(release, "release.json")));
            var node = BundledNode(release);
            if (!File.Exists(node))
                node = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "nodejs", "node.exe");
            if (!File.Exists(node)) throw new FileNotFoundException("O runtime incluído no pacote está ausente. Extraia novamente o pacote completo.");
            var info = FileVersionInfo.GetVersionInfo(node);
            string actual = String.Format("{0}.{1}.{2}", info.FileMajorPart, info.FileMinorPart, info.FileBuildPart);
            if (actual != (string)descriptor["nodeVersion"]) throw new InvalidDataException("Versão do runtime incompatível com este pacote.");
            using (var stream = File.OpenRead(node))
            using (var hash = SHA256.Create()) {
                string digest = BitConverter.ToString(hash.ComputeHash(stream)).Replace("-", "");
                if (!String.Equals(digest, (string)descriptor["windowsNodeExecutableSha256"], StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException("O runtime difere do executável Windows x64 do pacote. Extraia uma nova cópia.");
            }
            return node;
        }

        internal static bool IsInstalledRelease(string release) {
            string record = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData),
                "Syfra", "installation.json");
            if (!File.Exists(record)) return false;
            var config = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(File.ReadAllText(record));
            object installed;
            if (config == null || !config.TryGetValue("release", out installed) || !(installed is string)) return false;
            var installedDirectory = Path.GetFullPath((string)installed).TrimEnd(Path.DirectorySeparatorChar);
            if (String.Equals(installedDirectory, Path.GetFullPath(release).TrimEnd(Path.DirectorySeparatorChar),
                StringComparison.OrdinalIgnoreCase)) return true;
            // The installed release directory is named by the SHA-256 of its manifest.
            using (var stream = File.OpenRead(Path.Combine(release, "MANIFEST.sha256")))
            using (var hash = SHA256.Create()) {
                string manifest = BitConverter.ToString(hash.ComputeHash(stream)).Replace("-", "");
                return String.Equals(manifest, Path.GetFileName(installedDirectory), StringComparison.OrdinalIgnoreCase);
            }
        }

        // Encode a Windows argv element. The fixed executable is launched without a shell.
        internal static string Arg(string value) {
            if (value == null || value.IndexOf('\0') >= 0) throw new ArgumentException("Argumento inválido.");
            var text = new StringBuilder("\"");
            int slashes = 0;
            foreach (char c in value) {
                if (c == '\\') { ++slashes; continue; }
                text.Append('\\', c == '"' ? 2 * slashes + 1 : slashes);
                text.Append(c);
                slashes = 0;
            }
            return text.Append('\\', 2 * slashes).Append('"').ToString();
        }
    }

    internal sealed class DesktopForm : Form {
        private readonly string release;
        private readonly Button terminal;
        private readonly Button monitor;
        private readonly Label target;
        private Process portable;
        private Uri portableAddress;
        private bool closing;

        internal DesktopForm(string releaseDirectory, string initialView) {
            release = Path.GetFullPath(releaseDirectory);
            Text = "syfra";
            Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
            BackColor = Color.FromArgb(16, 20, 25);
            ForeColor = Color.FromArgb(216, 222, 233);
            Font = new Font("Consolas", 10);
            AutoScaleMode = AutoScaleMode.Dpi;
            StartPosition = FormStartPosition.CenterScreen;
            ClientSize = new Size(558, 306);
            MinimumSize = new Size(470, 330);

            var layout = new TableLayoutPanel {
                Dock = DockStyle.Fill, Padding = new Padding(18), ColumnCount = 2, RowCount = 5
            };
            layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 50));
            layout.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 50));
            foreach (int height in new int[] {54, 20, 56, 56})
                layout.RowStyles.Add(new RowStyle(SizeType.Absolute, height));
            layout.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
            var header = new FlowLayoutPanel { Dock=DockStyle.Fill, WrapContents=false };
            var mark = new PictureBox {
                Image=Icon.ToBitmap(), SizeMode=PictureBoxSizeMode.Zoom, Size=new Size(42,42),
                Margin=new Padding(0, 2, 8, 0)
            };
            header.Controls.Add(mark);
            header.Controls.Add(new Label {
                Text="syfra", Font=new Font(Font.FontFamily, 22, FontStyle.Bold),
                ForeColor=Color.FromArgb(237,141,73), AutoSize=true
            });
            layout.Controls.Add(header,0,0);
            layout.SetColumnSpan(header,2);
            var section = new Label { Text="WORKSPACE", AutoSize=true, ForeColor=Color.FromArgb(116,191,201) };
            layout.Controls.Add(section,0,1);

            terminal = ActionButton("Terminal · observação");
            terminal.Click += async delegate { await LaunchTerminal(); };
            var settings = ActionButton("Configurações");
            settings.Click += delegate {
                try { OperatorSettingsForm.ShowFor(this, release); }
                catch (Exception ex) { DisplayError(ex); }
                RefreshTarget();
            };
            var campaign = ActionButton("/pesquisa · Campanha Paper");
            campaign.Click += delegate {
                try { PaperCampaign.Open(this, release); }
                catch (Exception ex) { DisplayError(ex); }
                RefreshTarget();
            };
            monitor = ActionButton("Abrir 3:flow");
            monitor.Click += async delegate { await OpenMonitor(); };
            layout.Controls.Add(monitor,0,2);
            layout.Controls.Add(settings,1,2);
            layout.Controls.Add(campaign,0,3);
            layout.Controls.Add(terminal,1,3);
            target = new Label {
                Dock=DockStyle.Fill, ForeColor=Color.FromArgb(166,183,195),
                TextAlign=ContentAlignment.MiddleLeft
            };
            layout.Controls.Add(target,0,4);
            layout.SetColumnSpan(target,2);
            Controls.Add(layout);
            AcceptButton = monitor;
            RefreshTarget();
            if (initialView == "pesquisa") Shown += delegate { campaign.PerformClick(); };
            else if (initialView == "flow") Shown += delegate { monitor.PerformClick(); };
        }

        private static Button ActionButton(string label) {
            var button = new Button {
                Text=label, FlatStyle=FlatStyle.Flat, Dock=DockStyle.Fill,
                Margin=new Padding(0,3,7,6), BackColor=Color.FromArgb(29,35,41),
                ForeColor=Color.FromArgb(216,222,233), TextAlign=ContentAlignment.MiddleCenter,
                UseVisualStyleBackColor=false
            };
            button.FlatAppearance.BorderColor=Color.FromArgb(68,80,91);
            return button;
        }

        private void RefreshTarget() {
            try { target.Text="Destino do Flow  ·  " + OperatorStore.Load().SelectedScope; }
            catch { target.Text="Abra Configurações para verificar o perfil deste usuário."; }
        }

        private void DisplayError(Exception ex) {
            if (!closing) MessageBox.Show(this, ex.Message, "syfra", MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }

        private async Task OpenMonitor() {
            monitor.Enabled=false;
            try {
                var profile=OperatorStore.Load();
                if (String.IsNullOrWhiteSpace(profile.PythonPath) || String.IsNullOrWhiteSpace(profile.StateDirectory))
                    throw new InvalidOperationException("Informe o Python do motor e a pasta de estado em Configurações.");
                // The Monitor window has its own authenticated operator session.
                // Leave its PowerShell console accessible so the operator can close it.
                await RunLauncherScript(true, new string[] {"-MonitorScope", profile.SelectedScope,
                    "-StateDirectory", profile.StateDirectory, "-PythonPath", profile.PythonPath});
            } catch (Exception ex) { DisplayError(ex); }
            finally { if (!closing) monitor.Enabled=true; }
        }

        private async Task LaunchTerminal() {
            terminal.Enabled=false;
            try {
                if (Launcher.IsInstalledRelease(release)) await RunLauncherScript(false, new string[0]);
                else {
                    Uri address = await PortableTerminal();
                    if (!closing) OpenBrowser(address);
                }
            } catch (Exception ex) { DisplayError(ex); }
            finally { if (!closing) terminal.Enabled=true; }
        }

        private async Task RunLauncherScript(bool interactive, IEnumerable<string> arguments) {
            string executable=Path.Combine(Environment.SystemDirectory,"WindowsPowerShell","v1.0","powershell.exe");
            var command=new StringBuilder("-NoLogo -NoProfile -File ");
            command.Append(Launcher.Arg(Path.Combine(release,"Open-Syfra.ps1")));
            foreach (var argument in arguments) command.Append(' ').Append(Launcher.Arg(argument));
            var start=new ProcessStartInfo(executable,command.ToString()) {
                UseShellExecute=false, WorkingDirectory=release, CreateNoWindow=!interactive,
                RedirectStandardError=!interactive, RedirectStandardOutput=!interactive
            };
            using (var child=Process.Start(start)) {
                if (interactive) return;
                var output=child.StandardOutput.ReadToEndAsync();
                var errors=child.StandardError.ReadToEndAsync();
                await Task.WhenAll(output,errors,Task.Run((Action)child.WaitForExit));
                if (child.ExitCode!=0) {
                    string detail=errors.Result.Trim();
                    if (detail.Length>600) detail=detail.Substring(0,600);
                    throw new InvalidOperationException("Falha ao abrir o serviço do terminal. " + detail);
                }
            }
        }

        private static void OpenBrowser(Uri address) {
            string chrome=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles),
                "Google","Chrome","Application","chrome.exe");
            if (File.Exists(chrome)) Process.Start(new ProcessStartInfo(chrome, Launcher.Arg(address.AbsoluteUri)){UseShellExecute=false});
            else Process.Start(new ProcessStartInfo(address.AbsoluteUri){UseShellExecute=true});
        }

        private async Task<Uri> PortableTerminal() {
            if (portable!=null && !portable.HasExited && portableAddress!=null) return portableAddress;
            ClosePortable();
            string node=await Task.Run(() => Launcher.PortableNode(release));
            if (closing) throw new OperationCanceledException();
            string entry=Path.Combine(release,"terminal","desktop-terminal.mjs");
            portable=Process.Start(new ProcessStartInfo(node,Launcher.Arg(entry)) {
                WorkingDirectory=release,UseShellExecute=false,CreateNoWindow=true,
                RedirectStandardInput=true,RedirectStandardOutput=true,RedirectStandardError=true
            });
            try {
                // The child owns an ephemeral loopback listener and returns its address over stdout.
                portable.BeginErrorReadLine();
                var line=portable.StandardOutput.ReadLineAsync();
                if (await Task.WhenAny(line,Task.Delay(12000))!=line)
                    throw new InvalidOperationException("O terminal demorou para iniciar.");
                Uri url;
                if (!Uri.TryCreate(await line,UriKind.Absolute,out url) || url.Scheme!="http" ||
                    url.Host!="127.0.0.1" || url.Port<1 || url.AbsolutePath!="/" ||
                    url.UserInfo.Length!=0 || url.Query.Length!=0 || url.Fragment.Length!=0)
                    throw new InvalidOperationException("O processo do terminal local não respondeu. Confira a integridade da distribuição.");
                portableAddress=url;
                return url;
            } catch { ClosePortable(); throw; }
        }

        private void ClosePortable() {
            if (portable==null) return;
            try { portable.StandardInput.Close(); } catch (InvalidOperationException) {}
            catch (IOException) {}
            portable.Dispose();
            portable=null;
            portableAddress=null;
        }

        protected override void OnFormClosed(FormClosedEventArgs args) {
            closing=true;
            ClosePortable();
            base.OnFormClosed(args);
        }
    }
}
