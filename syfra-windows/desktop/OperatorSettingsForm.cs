using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Text;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;

namespace SyfraDesktop
{
    internal sealed class OperatorSettingsForm : Form
    {
        private readonly string releaseRoot;
        private readonly OperatorSettings settings;
        private readonly TabControl tabs = new TabControl();
        private readonly Label status = new Label();
        private readonly FlowLayoutPanel buttons = new FlowLayoutPanel();
        private readonly Color surface = Color.FromArgb(24,28,32);
        private TextBox python, state, wheel, proof, license, model, agentKey, mcpUrl, tools, mcpToken, accountKey, accountSecret;
        private ComboBox scope, provider, mcpMode, venue;
        private Label cli;
        private Button checkMcp;
        private string agent, account;
        private bool busy;

        internal static void ShowFor(IWin32Window owner, string releaseRoot)
        {
            try {
                using (var form = new OperatorSettingsForm(releaseRoot, OperatorStore.Load())) form.ShowDialog(owner);
            } catch (Exception error) {
                if (!(error is IOException || error is UnauthorizedAccessException || error is System.Security.SecurityException)) throw;
                MessageBox.Show(owner, "Não foi possível ler o perfil protegido deste usuário Windows.", "syfra", MessageBoxButtons.OK, MessageBoxIcon.Warning);
            }
        }

        private OperatorSettingsForm(string root, OperatorSettings data)
        {
            releaseRoot = Path.GetFullPath(root);
            settings = data;
            Text = "syfra · configurações do operador";
            StartPosition = FormStartPosition.CenterParent;
            MinimumSize = new Size(620, 475);
            ClientSize = new Size(735, 510);
            Font = new Font("Segoe UI", 9.5f);
            BackColor = surface; ForeColor = Color.Gainsboro;
            AutoScaleMode = AutoScaleMode.Dpi;
            ShowInTaskbar = false;
            var layout = new TableLayoutPanel { ColumnCount = 1, RowCount = 3, Dock = DockStyle.Fill, Padding = new Padding(8) };
            layout.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
            layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            layout.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            Controls.Add(layout);
            tabs.Dock = DockStyle.Fill; layout.Controls.Add(tabs,0,0);
            status.AutoSize = true; status.MaximumSize = new Size(660,0);
            status.Padding = new Padding(5,6,5,2); status.ForeColor = Color.LightSkyBlue;
            layout.Controls.Add(status,0,1);
            buttons.Dock = DockStyle.Fill; buttons.AutoSize = true; buttons.FlowDirection = FlowDirection.RightToLeft;
            layout.Controls.Add(buttons,0,2);
            Button save = ActionButton("Salvar perfil", delegate {
                try {
                    Apply();
                    OperatorStore.Save(settings);
                    status.Text = "Perfil salvo para este usuário Windows.";
                } catch (ArgumentException ex) { status.Text = ex.Message; }
                catch (InvalidOperationException ex) { status.Text = ex.Message; }
                catch (Exception) { status.Text = "Falha ao gravar o perfil protegido. Confira a sessão e o acesso ao diretório do usuário."; }
            });
            buttons.Controls.Add(save);
            Button close = ActionButton("Fechar", delegate { Close(); });
            buttons.Controls.Add(close); CancelButton = close;

            var runtime = Page("Runtime");
            Actions(runtime).Controls.Add(ActionButton("Preparar ambiente Paper", async delegate { await PreparePaper(); }));
            python = PathRow(runtime, "Python do venv", data.PythonPath, "python.exe|python.exe", false);
            state = PathRow(runtime, "Estado das campanhas", data.StateDirectory, null, true);
            wheel = PathRow(runtime, "Wheel Windows do motor", data.WheelPath, "Wheel Python|*.whl", false);
            proof = PathRow(runtime, "Prova nativa do motor", data.ProofPath, "Relatório JSON|*.json", false);
            scope = Select(runtime, "Destino do Monitor", new[]{"paper"}.Concat(OperatorSettings.Venues.Select(OperatorSettings.Scope)).ToArray(), data.SelectedScope);
            Help(runtime, "Use o mesmo venv e diretório de estado do Monitor. O destino identifica uma conta ou carteira do runtime.");

            var licenseTab = Page("Licença");
            license = Field(licenseTab, "Licença AlgoMaker", data.LicenseKey, true, 16384);
            var licenseButtons = Actions(licenseTab);
            licenseButtons.Controls.Add(ActionButton("Consultar licença", async delegate { await Verify("license-status"); }));
            licenseButtons.Controls.Add(ActionButton("Ativar licença", async delegate {
                if (MessageBox.Show(this, "Ativar esta licença do AlgoMaker neste computador?", "Ativação", MessageBoxButtons.OKCancel,
                    MessageBoxIcon.Question, MessageBoxDefaultButton.Button2) == DialogResult.OK) await Verify("license-activate");
            }));
            Help(licenseTab, "A ativação é feita pelo motor instalado no venv indicado em Runtime.");

            var research = Page("Pesquisa");
            agent = data.Provider;
            provider = Select(research, "Agente", new[]{"codex","claude"}, agent);
            model = Field(research, "Modelo (opcional)", data.Model, false, 128);
            agentKey = Field(research, "API key do agente (opcional)", AgentKey(agent), true, 4096);
            cli = Help(research, "");
            provider.SelectedIndexChanged += delegate {
                SetAgentKey(agent, agentKey.Text.Trim());
                agent = Choice(provider); agentKey.Text = AgentKey(agent);
                model.Text = agent == data.Provider ? data.Model : "";
                CliStatus();
            };
            agentKey.TextChanged += delegate { CliStatus(); };
            CliStatus();
            mcpMode = Select(research, "Servidor MCP", new[]{"official","custom","none"}, data.McpMode);
            mcpUrl = Field(research, "URL do MCP", data.McpUrl, false, 2048);
            mcpToken = Field(research, "Token do MCP (opcional)", data.McpToken, true, 8192);
            tools = Field(research, "Ferramentas permitidas", String.Join(", ", data.McpTools), false, 8256);
            mcpUrl.TextChanged += delegate { mcpToken.Clear(); };
            checkMcp = ActionButton("Testar MCP", async delegate { await Verify("mcp-check"); });
            Actions(research).Controls.Add(checkMcp);
            mcpMode.SelectedIndexChanged += delegate { ToggleMcp(); }; ToggleMcp();
            Help(research, "A pesquisa em texto usa o agente deste perfil. official usa o MCP do AlgoMaker. Em custom, informe a URL e as ferramentas separadas por vírgulas. none desativa o MCP adicional.");

            var accounts = Page("Contas live");
            account = data.SelectedScope == "paper" ? "bybit/mainnet" : String.Join("/", data.SelectedScope.Split('/').Take(2));
            venue = Select(accounts, "Conta e ambiente", OperatorSettings.Venues, account);
            var initial = Credentials(account);
            accountKey = Field(accounts, "API key", initial.ApiKey, true, 512);
            accountSecret = Field(accounts, "API secret", initial.ApiSecret, true, 512);
            venue.SelectedIndexChanged += delegate {
                RememberAccount();
                account = Choice(venue);
                var next = Credentials(account);
                accountKey.Text = next.ApiKey; accountSecret.Text = next.ApiSecret;
                status.Text = "";
            };
            Actions(accounts).Controls.Add(ActionButton("Verificar conta (leitura)", async delegate { await Verify("account-check"); }));
            Help(accounts, "A verificação consulta a conta do ambiente selecionado. A autorização de entradas live pertence à campanha e ao executor.");
            FormClosing += delegate(object sender, FormClosingEventArgs ev) {
                if (busy && ev.CloseReason == CloseReason.UserClosing) ev.Cancel = true;
            };
        }

        private string AgentKey(string id) { return id == "codex" ? settings.CodexApiKey : settings.ClaudeApiKey; }
        private void SetAgentKey(string id, string value)
        {
            if (id == "codex") settings.CodexApiKey = value; else settings.ClaudeApiKey = value;
        }
        private AccountCredentials Credentials(string key)
        {
            string[] bits = key.Split('/'); return settings.Account(bits[0],bits[1]);
        }
        private void RememberAccount()
        {
            var creds = Credentials(account); creds.ApiKey = accountKey.Text.Trim(); creds.ApiSecret = accountSecret.Text.Trim();
        }

        private void Apply()
        {
            RememberAccount(); SetAgentKey(agent, agentKey.Text.Trim());
            settings.PythonPath = python.Text.Trim(); settings.StateDirectory = state.Text.Trim();
            settings.WheelPath = wheel.Text.Trim(); settings.ProofPath = proof.Text.Trim(); settings.SelectedScope = Choice(scope);
            settings.LicenseKey = license.Text.Trim(); settings.Provider = Choice(provider); settings.Model = model.Text.Trim();
            settings.McpMode = Choice(mcpMode); settings.McpUrl = mcpUrl.Text.Trim(); settings.McpToken = mcpToken.Text.Trim();
            settings.McpTools = ToolList();
        }
        private string[] ToolList()
        {
            return tools.Text.Split(new[]{',','\n'},StringSplitOptions.RemoveEmptyEntries)
                .Select(name => name.Trim()).Where(name => name.Length != 0).Distinct(StringComparer.Ordinal).ToArray();
        }
        private void CliStatus()
        {
            string home = Environment.GetFolderPath(Environment.SpecialFolder.UserProfile);
            string agentHome = Path.Combine(home, "." + agent);
            bool login = File.Exists(Path.Combine(agentHome, agent == "codex" ? "auth.json" : ".credentials.json"));
            string[] folders = (Environment.GetEnvironmentVariable("PATH") ?? "").Split(Path.PathSeparator)
                .Select(path => path.Trim().Trim('"')).Where(path => System.Text.RegularExpressions.Regex.IsMatch(path, @"\A[A-Za-z]:[\\/]")).ToArray();
            bool installed = folders.Any(path => File.Exists(Path.Combine(path, agent + ".exe")));
            if (!installed && agent == "codex" && (File.Exists(Launcher.BundledNode(releaseRoot)) ||
                File.Exists(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles), "nodejs", "node.exe"))))
                installed = folders.Any(path => File.Exists(Path.Combine(path, @"node_modules\@openai\codex\bin\codex.js")));
            bool credential = agentKey.Text.Trim().Length > 0;
            cli.Text = (installed ? "CLI encontrado no PATH" : "CLI ausente no PATH") + " · " +
                (credential ? "Chave de acesso informada" : login ? "Perfil de login local encontrado" : "Faça login no CLI ou informe a API key");
        }
        private void ToggleMcp()
        {
            bool custom = Choice(mcpMode) == "custom";
            mcpUrl.Enabled = custom; tools.Enabled = custom; mcpToken.Enabled = custom;
            checkMcp.Enabled = Choice(mcpMode) != "none";
        }

        private async Task PreparePaper()
        {
            if (busy) return;
            try {
                string installer = Path.Combine(releaseRoot, "Setup-SyfraPaperRuntime.ps1");
                if (!File.Exists(installer)) throw new InvalidOperationException("O pacote instalado não contém Setup-SyfraPaperRuntime.ps1.");
                string checkout;
                using (var picker = new FolderBrowserDialog {
                    Description = "Selecione sua cópia local autorizada do QuantInsight", ShowNewFolderButton = false
                }) {
                    if (picker.ShowDialog(this) != DialogResult.OK) return;
                    checkout = Path.GetFullPath(picker.SelectedPath);
                }
                string parent = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Syfra", "runtimes");
                string destination = Path.Combine(parent, "paper-" + Guid.NewGuid().ToString("N"));
                string confirm = "Preparar um novo venv Paper usando esta cópia do QuantInsight?\n" + checkout +
                    "\n\nO instalador baixará o wheel do AlgoMaker e as dependências Python para\n" + destination +
                    "\n\nVocê pode acompanhar a instalação na janela do PowerShell.";
                if (MessageBox.Show(this, confirm, "Preparar ambiente Paper", MessageBoxButtons.OKCancel,
                    MessageBoxIcon.Question, MessageBoxDefaultButton.Button2) != DialogResult.OK) return;

                Directory.CreateDirectory(parent);
                string program = Path.Combine(Environment.SystemDirectory, "WindowsPowerShell", "v1.0", "powershell.exe");
                string[] args = {"-NoLogo", "-NoProfile", "-NonInteractive", "-File", installer,
                                 "-QuantInsightDirectory", checkout, "-Destination", destination};
                var start = new ProcessStartInfo(program, String.Join(" ", args.Select(Launcher.Arg))) {
                    WorkingDirectory = releaseRoot, UseShellExecute = false, CreateNoWindow = false
                };
                busy = true; tabs.Enabled = false; buttons.Enabled = false;
                status.Text = "Preparando o ambiente Paper. Acompanhe a instalação no PowerShell.";
                using (var proc = Process.Start(start)) {
                    await Task.Run((Action)proc.WaitForExit);
                    if (proc.ExitCode != 0) {
                        status.Text = SetupError(proc.ExitCode) + " Pasta da tentativa: " + destination;
                        return;
                    }
                }
                string newPython = Path.Combine(destination, "venv", "Scripts", "python.exe");
                string newWheel = Path.Combine(destination, "mm_engine-0.0.223-cp311-cp311-win_amd64.whl");
                if (!File.Exists(newPython) || !File.Exists(newWheel))
                    throw new InvalidOperationException("Instalação incompleta. Confira o venv e o wheel em " + destination);
                python.Text = newPython; wheel.Text = newWheel; proof.Clear();
                status.Text = "Ambiente preparado. Salve o perfil e use Validar motor na janela Campanha Paper.";
            } catch (InvalidOperationException ex) { status.Text = ex.Message; }
            catch (Exception) { status.Text = "Falha ao iniciar a preparação. Confira o PowerShell e o acesso às pastas selecionadas."; }
            finally { busy = false; tabs.Enabled = true; buttons.Enabled = true; }
        }

        private static string SetupError(int code)
        {
            switch (code) {
                case 2: return "Pré-requisito ausente. Confira o Python 3.11 x64 e os requisitos do instalador.";
                case 3: return "Confira se a pasta selecionada contém o checkout esperado do QuantInsight.";
                case 4: return "Falha ao baixar ou verificar o SHA-256 do wheel oficial do AlgoMaker.";
                case 5: return "Falha ao criar o venv ou instalar as dependências.";
                case 6: return "O runtime instalado falhou na verificação dos componentes.";
                default: return "Instalação interrompida pelo PowerShell (código " + code + ").";
            }
        }

        private async Task Verify(string operation)
        {
            if (busy) return;
            try {
                string executable = python.Text.Trim();
                if (!System.Text.RegularExpressions.Regex.IsMatch(executable, @"\A[A-Za-z]:[\\/]") || !String.Equals(Path.GetFileName(executable),"python.exe",StringComparison.OrdinalIgnoreCase)
                    || !File.Exists(executable)) throw new ArgumentException("Selecione o python.exe do venv na aba Runtime.");
                var args = new Dictionary<string, object>();
                if (operation == "license-activate") {
                    if (String.IsNullOrWhiteSpace(license.Text)) throw new ArgumentException("Informe a licença do AlgoMaker.");
                    args.Add("licenseKey", license.Text.Trim());
                } else if (operation == "account-check") {
                    if (String.IsNullOrWhiteSpace(accountKey.Text) || String.IsNullOrWhiteSpace(accountSecret.Text))
                        throw new ArgumentException("Informe a API key e o secret desta conta.");
                    string[] target = account.Split('/');
                    args.Add("venue", target[0]); args.Add("environment", target[1]);
                    args.Add("apiKey", accountKey.Text.Trim()); args.Add("apiSecret", accountSecret.Text.Trim());
                } else if (operation == "mcp-check") {
                    bool custom = Choice(mcpMode) == "custom";
                    if (custom) OperatorSettings.ValidateMcp(mcpUrl.Text.Trim());
                    args.Add("mcpMode", Choice(mcpMode)); args.Add("mcpUrl", custom ? mcpUrl.Text.Trim() : "");
                    args.Add("mcpTools", custom ? ToolList() : new string[0]); args.Add("mcpToken", custom ? mcpToken.Text.Trim() : "");
                }
                string helper = Path.Combine(releaseRoot, "engine", "desktop_check.py");
                if (!File.Exists(helper)) throw new InvalidOperationException("Ferramenta de verificação ausente no pacote instalado.");
                busy = true; tabs.Enabled = false; buttons.Enabled = false; status.Text = "Verificando…";
                string message = await Task.Run(() => RunCheck(executable, helper, operation, args));
                status.Text = message;
            } catch (ArgumentException ex) { status.Text = ex.Message; }
            catch (Exception) { status.Text = "Não foi possível concluir a verificação. Confira o venv e o runtime instalado."; }
            finally { busy = false; tabs.Enabled = true; buttons.Enabled = true; }
        }
        private static string RunCheck(string python, string helper, string op, Dictionary<string,object> payload)
        {
            var json = new JavaScriptSerializer();
            var info = new ProcessStartInfo {
                FileName = python, Arguments = "-I -B \"" + helper + "\" " + op, WorkingDirectory = Path.GetDirectoryName(helper),
                UseShellExecute = false, CreateNoWindow = true, RedirectStandardInput = true, RedirectStandardOutput = true,
                RedirectStandardError = true, StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8
            };
            using (var proc = Process.Start(info)) {
                proc.ErrorDataReceived += delegate { }; proc.BeginErrorReadLine();
                var response = proc.StandardOutput.ReadToEndAsync();
                byte[] bytes = Encoding.UTF8.GetBytes(json.Serialize(payload));
                try {
                    proc.StandardInput.BaseStream.Write(bytes, 0, bytes.Length);
                    proc.StandardInput.BaseStream.Flush();
                } finally { Array.Clear(bytes, 0, bytes.Length); proc.StandardInput.BaseStream.Close(); }
                if (!proc.WaitForExit(55000)) {
                    try { proc.Kill(); } catch (InvalidOperationException) { }
                    return "O runtime excedeu o prazo de verificação.";
                }
                if (!response.Wait(2000) || response.Result.Length > 8192) return "Resposta indisponível no runtime.";
                var reply = json.Deserialize<Dictionary<string,object>>(response.Result);
                object flag, text;
                if (reply == null || !reply.TryGetValue("ok", out flag) || !(flag is bool) ||
                    !reply.TryGetValue("message", out text) || !(text is string))
                    return "Resposta inválida do runtime.";
                return ((bool)flag ? "Confirmado · " : "Pendente · ") + (string)text;
            }
        }

        private TableLayoutPanel Page(string name)
        {
            var tab = new TabPage(name) { BackColor = surface, ForeColor = ForeColor, AutoScroll = true, Padding = new Padding(8) };
            var grid = new TableLayoutPanel { ColumnCount = 2, Dock = DockStyle.Top, AutoSize = true };
            grid.ColumnStyles.Add(new ColumnStyle(SizeType.Absolute, 195));
            grid.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
            tab.Controls.Add(grid); tabs.TabPages.Add(tab); return grid;
        }
        private static void Row(TableLayoutPanel grid, string label, Control input)
        {
            int row = grid.RowCount++; grid.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            grid.Controls.Add(new Label { Text = label, AutoSize = true, Anchor = AnchorStyles.Left, Margin = new Padding(4,7,4,7) },0,row);
            input.Anchor = AnchorStyles.Left | AnchorStyles.Right; grid.Controls.Add(input,1,row);
        }
        private static Label Help(TableLayoutPanel grid, string text)
        {
            var label = new Label { Text = text, AutoSize = true, MaximumSize = new Size(570,0), ForeColor = Color.Silver,
                Margin = new Padding(4,8,4,8) };
            int row = grid.RowCount++; grid.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            grid.Controls.Add(label,0,row); grid.SetColumnSpan(label,2); return label;
        }
        private static TextBox Input(string value, bool secret, int max)
        {
            return new TextBox { Text = value ?? "", UseSystemPasswordChar = secret, MaxLength = max,
                BackColor = Color.FromArgb(15,19,23), ForeColor = Color.Gainsboro, BorderStyle = BorderStyle.FixedSingle };
        }
        private static TextBox Field(TableLayoutPanel grid, string label, string value, bool secret, int max)
        {
            var input = Input(value,secret,max); Row(grid,label,input); return input;
        }
        private static TextBox PathRow(TableLayoutPanel grid, string label, string current, string filter, bool folder)
        {
            var panel = new TableLayoutPanel {ColumnCount=2,AutoSize=true,Margin=new Padding(0)};
            panel.ColumnStyles.Add(new ColumnStyle(SizeType.Percent,100)); panel.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            var input = Input(current,false,2048); input.Anchor = AnchorStyles.Left | AnchorStyles.Right;
            var browse = ActionButton("…", delegate {
                if (folder) {
                    using (var d = new FolderBrowserDialog {SelectedPath=input.Text, Description=label}) {
                        if (d.ShowDialog(grid.FindForm()) == DialogResult.OK) input.Text = d.SelectedPath;
                    }
                } else {
                    using (var d = new OpenFileDialog {CheckFileExists=true,Filter=filter,Title=label}) {
                        if (d.ShowDialog(grid.FindForm()) == DialogResult.OK) input.Text=d.FileName;
                    }
                }
            });
            browse.AccessibleName = "Selecionar " + label;
            panel.Controls.Add(input,0,0); panel.Controls.Add(browse,1,0); Row(grid,label,panel); return input;
        }
        private static ComboBox Select(TableLayoutPanel grid, string label, string[] items, string selected)
        {
            var input = new ComboBox {DropDownStyle=ComboBoxStyle.DropDownList, BackColor=Color.FromArgb(15,19,23), ForeColor=Color.Gainsboro};
            input.Items.AddRange(items); input.SelectedItem=selected; Row(grid,label,input); return input;
        }
        private static string Choice(ComboBox input) { return Convert.ToString(input.SelectedItem); }
        private static FlowLayoutPanel Actions(TableLayoutPanel grid)
        {
            var panel=new FlowLayoutPanel {AutoSize=true,Margin=new Padding(0)};
            int row=grid.RowCount++; grid.RowStyles.Add(new RowStyle(SizeType.AutoSize));
            grid.Controls.Add(panel,0,row); grid.SetColumnSpan(panel,2); return panel;
        }
        private static Button ActionButton(string text, EventHandler click)
        {
            var button=new Button {Text=text,AutoSize=true,FlatStyle=FlatStyle.Flat, ForeColor=Color.Gainsboro,
                BackColor=Color.FromArgb(35,40,45),Margin=new Padding(4)};
            button.Click+=click; return button;
        }
    }
}
