using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using System.Web.Script.Serialization;
using System.Windows.Forms;

namespace SyfraDesktop
{
    internal sealed class PaperCampaign : Form
    {
        readonly string release;
        readonly OperatorSettings settings;
        readonly TextBox thesis, hash, source;
        readonly NumericUpDown capital;
        readonly Label status;
        readonly Button interpret, verify, start, resume, browse, preset;
        string acceptedPath, acceptedText, presetTimeframe;

        internal static void Open(IWin32Window owner, string releaseDirectory)
        {
            using (var dialog = new PaperCampaign(releaseDirectory)) dialog.ShowDialog(owner);
        }

        PaperCampaign(string releaseDirectory)
        {
            release = releaseDirectory;
            settings = OperatorStore.Load();
            Text = "syfra  /pesquisa  ·  Paper";
            Font = new Font("Consolas", 9);
            AutoScaleMode = AutoScaleMode.Dpi;
            StartPosition = FormStartPosition.CenterParent;
            MinimumSize = new Size(540, 590);
            ClientSize = new Size(670, 625);
            BackColor = Color.FromArgb(16,20,25);
            ForeColor = Color.FromArgb(216,222,233);
            var panel = new TableLayoutPanel { Dock=DockStyle.Fill, Padding=new Padding(12),
                ColumnCount=1, RowCount=12, AutoScroll=true };
            Controls.Add(panel);
            panel.ColumnStyles.Add(new ColumnStyle(SizeType.Percent,100));
            LabelRow(panel, "/pesquisa  ·  Factory + Monitor Paper");
            LabelRow(panel, "Tese da campanha · o agente e o MCP são os selecionados em Configurações");
            thesis = Field();
            thesis.Multiline = true; thesis.AcceptsReturn = true; thesis.ScrollBars = ScrollBars.Vertical;
            Row(panel, thesis, 115);
            var pick = Buttons();
            interpret = Action(pick,"Interpretar tese");
            browse = Action(pick,"Usar JSON exportado");
            preset = Action(pick,"Usar preset");
            Row(panel,pick,37);
            source = Field();
            source.ReadOnly=true; source.Multiline=true; source.ScrollBars=ScrollBars.Vertical;
            source.Text="Escolha uma tese, um JSON Paper ou o preset Liquidity Sweep.";
            Row(panel,source,100);
            LabelRow(panel,"Capital inicial da primeira carteira Paper (USDT) · carteiras existentes usam o saldo gravado");
            capital = new NumericUpDown { Minimum=0.00000001M, Maximum=999999999999M, Value=1000M,
                DecimalPlaces=8, Dock=DockStyle.Fill, BackColor=thesis.BackColor, ForeColor=ForeColor };
            Row(panel,capital,31);
            LabelRow(panel,"Prova do motor · SHA-256 oficial do wheel Windows (uma vez por instalação)");
            hash=Field();
            Row(panel,hash,30);
            var actions=Buttons();
            verify=Action(actions,"Validar motor");
            start=Action(actions,"Iniciar Paper");
            resume=Action(actions,"Retomar supervisão");
            Row(panel,actions,39);
            status=new Label { Dock=DockStyle.Fill, ForeColor=Color.FromArgb(116,191,201), AutoEllipsis=true };
            Row(panel,status,65);
            status.Text="Com a campanha em execução, use Abrir 3:flow no launcher para acompanhar a carteira.";
            start.Enabled=false;
            interpret.Click += async delegate { await Interpret(); };
            verify.Click += async delegate { await Verify(); };
            thesis.TextChanged += delegate {
                if (acceptedText!=null && acceptedText!=thesis.Text) {
                    acceptedPath=null; acceptedText=null; presetTimeframe=null; source.Clear(); start.Enabled=false;
                }
            };
            browse.Click += delegate { ChooseExport(); };
            var presetChoices = new ContextMenuStrip { Font=Font, BackColor=BackColor, ForeColor=ForeColor };
            foreach (string timeframe in new[] { "15m", "2h" }) {
                string selected = timeframe;
                presetChoices.Items.Add("Liquidity Sweep · " + selected, null, delegate {
                    acceptedPath=null; acceptedText=thesis.Text; presetTimeframe=selected;
                    source.Text="Liquidity Sweep · Bybit USDT " + selected + " · saída 8/16 barras · 30 dias OOS · PF > 1,20 · DD ≤ 20%. "
                               +"Entrada em até 30 s · backtest 1.000 USDT · nominal 250 USDT · 3 núcleos.";
                    start.Enabled=true;
                });
            }
            preset.Click += delegate { presetChoices.Show(preset, new Point(0, preset.Height)); };
            Disposed += delegate { presetChoices.Dispose(); };
            start.Click += delegate { Launch(false); };
            resume.Click += delegate { Launch(true); };
        }

        static FlowLayoutPanel Buttons() { return new FlowLayoutPanel { Dock=DockStyle.Fill, WrapContents=false }; }
        static Button Action(FlowLayoutPanel panel,string text)
        {
            var b = new Button { AutoSize=true, Text=text, FlatStyle=FlatStyle.Flat, Height=28,
                Margin=new Padding(0,3,7,2), ForeColor=Color.Gainsboro };
            panel.Controls.Add(b); return b;
        }
        TextBox Field() { return new TextBox { Dock=DockStyle.Fill, BackColor=Color.FromArgb(23,28,33),
            ForeColor=ForeColor, BorderStyle=BorderStyle.FixedSingle }; }
        static void Row(TableLayoutPanel p,Control control,int height)
        {
            int idx=p.RowStyles.Count;
            p.RowStyles.Add(new RowStyle(SizeType.Absolute,height));
            p.Controls.Add(control,0,idx);
        }
        void LabelRow(TableLayoutPanel p,string text)
        {
            Row(p,new Label { Text=text, Dock=DockStyle.Fill, TextAlign=ContentAlignment.MiddleLeft },30);
        }
        void Busy(bool yes)
        {
            interpret.Enabled=browse.Enabled=preset.Enabled=resume.Enabled=verify.Enabled=!yes;
            thesis.ReadOnly=yes;
            start.Enabled=!yes && !String.IsNullOrEmpty(source.Text) &&
                (acceptedPath!=null || presetTimeframe!=null);
            ControlBox=!yes;
        }
        static JavaScriptSerializer Json() { return new JavaScriptSerializer { MaxJsonLength=1024*1024, RecursionLimit=64 }; }
        static string ProfileDir()
        {
            string p=Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"Syfra","research");
            Directory.CreateDirectory(p); return p;
        }
        void PythonReady()
        {
            if (!File.Exists(settings.PythonPath) || !Path.GetFileName(settings.PythonPath).Equals("python.exe",StringComparison.OrdinalIgnoreCase))
                throw new InvalidOperationException("Em Configurações selecione python.exe do venv Windows 3.11 x64 do AlgoMaker.");
        }
        void PaperOnly()
        {
            if (settings.SelectedScope!="paper")
                throw new InvalidOperationException("Selecione o destino Paper nas Configurações para iniciar esta pesquisa.");
        }
        ProcessStartInfo ProcessInfo(string[] args)
        {
            return new ProcessStartInfo(settings.PythonPath,String.Join(" ",args.Select(Launcher.Arg))) {
                UseShellExecute=false, WorkingDirectory=release
            };
        }
        async Task<string> RunCheck(string helper,string input,string[] extra,int timeout)
        {
            PythonReady();
            var args=new List<string> {"-I","-B","-X","utf8",Path.Combine(release,"engine",helper)};
            args.AddRange(extra);
            var info=ProcessInfo(args.ToArray());
            info.CreateNoWindow=true; info.RedirectStandardInput=true; info.RedirectStandardOutput=true; info.RedirectStandardError=true;
            info.StandardOutputEncoding=new UTF8Encoding(false);
            using (var process=new Process { StartInfo=info }) {
                if (!process.Start()) throw new InvalidOperationException("O Python não iniciou.");
                // Agent output is bounded at source. Drain diagnostics without retaining vendor messages or credentials.
                var stdout=process.StandardOutput.ReadToEndAsync();
                var stderr=process.StandardError.BaseStream.CopyToAsync(Stream.Null);
                try {
                    if (input!=null) {
                        byte[] body=new UTF8Encoding(false).GetBytes(input);
                        try { await process.StandardInput.BaseStream.WriteAsync(body,0,body.Length); }
                        finally { Array.Clear(body,0,body.Length); }
                    }
                    process.StandardInput.BaseStream.Close();
                    bool done=await Task.Run(()=>process.WaitForExit(timeout));
                    if (!done) throw new TimeoutException("A verificação excedeu o prazo. Confira o motor e o provedor configurados.");
                    await Task.WhenAll(stdout,stderr);
                    string reply=stdout.Result.Trim();
                    if (reply.Length>1024*1024 || reply.Length==0)
                        throw new InvalidOperationException("O runtime Python não retornou uma resposta válida.");
                    return reply;
                } finally { if(!process.HasExited) { process.Kill(); process.WaitForExit(5000); } }
            }
        }
        void SelectExport(string path,string description,string request)
        {
            acceptedPath=path; acceptedText=request; presetTimeframe=null; source.Text=description; start.Enabled=true;
        }
        static string Preview(Dictionary<string,object> doc)
        {
            var target=doc.ContainsKey("target")?doc["target"] as Dictionary<string,object>:null;
            var profile=doc.ContainsKey("profile")?doc["profile"] as Dictionary<string,object>:null;
            if(target==null||!target.ContainsKey("venue")||!Equals(target["venue"],"paper")||profile==null||
               !doc.ContainsKey("kind")||!Equals(doc["kind"],"syfra.campaign")||!doc.ContainsKey("schemaVersion")||
               !Equals(doc["schemaVersion"],1)) throw new InvalidDataException("Selecione um JSON de campanha Paper do syfra.");
            object value;
            string wallet=target.TryGetValue("accountId",out value)&&value!=null?Convert.ToString(value):"selecionada";
            Func<string,string> field=k=>profile.ContainsKey(k)?Convert.ToString(profile[k],CultureInfo.CurrentCulture):"herdado";
            var lines = new List<string> {
                "Carteira Paper · "+wallet+" · candles fechados "+(profile.ContainsKey("timeframe") ? field("timeframe") : "15m"),
                "Fora da amostra "+field("oosDays")+" dias UTC · entrada até "+field("entryWindowSeconds")+" s · "+
                    field("factoryCpuCores")+" núcleos",
                "PF líquido > "+field("minProfitFactorExclusive")+" · drawdown "+
                    (field("drawdownComparison")=="lt"?"< ":"≤ ")+field("maxDrawdownPctInclusive")+"%", ""
            };
            lines.AddRange(profile.Select(kv=>kv.Key+" = "+Json().Serialize(kv.Value)));
            return String.Join(Environment.NewLine,lines);
        }
        string CacheProposal(Dictionary<string,object> doc)
        {
            var profile=new Dictionary<string,object>();
            foreach(string key in new[]{"kind","schemaVersion","target","profile","model"})
                if(doc.ContainsKey(key)) profile.Add(key,doc[key]);
            string name=Path.Combine(ProfileDir(),"proposal-"+Guid.NewGuid().ToString("N")+".json");
            File.WriteAllText(name,Json().Serialize(profile),new UTF8Encoding(false));
            return name;
        }
        void ChooseExport()
        {
            using(var file=new OpenFileDialog { Filter="Campanha syfra Paper|*.json", CheckFileExists=true }) {
                if(file.ShowDialog(this)!=DialogResult.OK) return;
                acceptedPath=null; acceptedText=null; presetTimeframe=null; source.Clear(); start.Enabled=false;
                try {
                    var f=new FileInfo(file.FileName);
                    if(f.Length>32*1024*1024) throw new InvalidDataException("Exportação maior que 32 MiB.");
                    var parser=new JavaScriptSerializer { MaxJsonLength=32*1024*1024,RecursionLimit=80 };
                    var doc=parser.Deserialize<Dictionary<string,object>>(File.ReadAllText(f.FullName,Encoding.UTF8));
                    string preview=Preview(doc);
                    SelectExport(CacheProposal(doc),preview,thesis.Text);
                    status.Text="Revise o perfil importado e confirme Iniciar Paper.";
                } catch(Exception e) { status.Text=e.Message; }
            }
        }
        async Task Interpret()
        {
            try {
                PaperOnly();
                string request=thesis.Text.Trim();
                if(request.Length==0) throw new InvalidOperationException("Descreva a tese Paper que deseja pesquisar.");
                acceptedPath=null; acceptedText=null; presetTimeframe=null; source.Clear(); Busy(true);
                status.Text="Consultando o agente e o MCP selecionados…";
                var payload=new Dictionary<string,object> {
                    {"text",request},{"target",new Dictionary<string,object>{{"venue","paper"},{"accountId",null}}},
                    {"agentConfig",settings.AgentConfig()},{"apiKey",settings.Provider=="codex"?settings.CodexApiKey:settings.ClaudeApiKey},
                    {"mcpToken",settings.McpMode=="custom"?settings.McpToken:""}
                };
                string wire=await RunCheck("desktop_research.py",Json().Serialize(payload),new string[0],360000);
                var reply=Json().Deserialize<Dictionary<string,object>>(wire);
                object ok, suggestion, note, profile;
                string message=reply.TryGetValue("message",out note)?Convert.ToString(note):"Resposta do agente inválida.";
                if(!reply.TryGetValue("ok",out ok)||!(ok is bool)||!(bool)ok)
                    throw new InvalidOperationException(message);
                var doc=reply.TryGetValue("campaign_export",out suggestion)?suggestion as Dictionary<string,object>:null;
                if(doc==null||!doc.TryGetValue("profile",out profile)||!(profile is Dictionary<string,object>))
                    throw new InvalidOperationException("A proposta não contém perfil executável.");
                string preview=Preview(doc);
                SelectExport(CacheProposal(doc),preview,thesis.Text);
                status.Text=message+"  Revise o perfil e selecione Iniciar Paper.";
            } catch(Exception e) { status.Text=e.Message; } finally { Busy(false); }
        }
        async Task Verify()
        {
            try {
                PythonReady();
                if(!File.Exists(settings.WheelPath)) throw new InvalidOperationException("Selecione o wheel Windows em Configurações.");
                string sha=hash.Text.Trim();
                if(!Regex.IsMatch(sha,@"\A[0-9A-Fa-f]{64}\z")) throw new InvalidOperationException("Informe os 64 dígitos do SHA-256 fornecido pelo distribuidor.");
                Busy(true); status.Text="Verificando wheel, runtime, replay e MCP local…";
                string report=Path.Combine(ProfileDir(),"engine-"+Guid.NewGuid().ToString("N")+".json");
                string raw=await RunCheck("paper_campaign.py",null,new[]{"_probe","--wheel",settings.WheelPath,
                    "--sha256",sha,"--report",report},150000);
                var check=Json().Deserialize<Dictionary<string,object>>(raw);
                if(!check.ContainsKey("status")||!Equals(check["status"],"passed")) {
                    string details=check.ContainsKey("reason")?Convert.ToString(check["reason"]):"Verifique a instalação.";
                    throw new InvalidOperationException("Prova bloqueada. "+details);
                }
                settings.ProofPath=report; OperatorStore.Save(settings); status.Text="Motor Windows validado. Prova salva no perfil deste usuário.";
            } catch(Exception e) { status.Text=e.Message; } finally { Busy(false); }
        }
        void Launch(bool attach)
        {
            try {
                PaperOnly(); PythonReady();
                if(!File.Exists(settings.WheelPath)) throw new InvalidOperationException("Selecione o wheel do AlgoMaker em Configurações.");
                if(!File.Exists(settings.ProofPath)) throw new InvalidOperationException("Use Validar motor ou selecione uma prova existente em Configurações.");
                var args=new List<string> {"-I","-B","-X","utf8",Path.Combine(release,"engine","paper_campaign.py"),
                    attach?"resume":"start","--state-dir",settings.StateDirectory,"--wheel",settings.WheelPath,
                    "--proof",settings.ProofPath,"--interactive"};
                if(!attach) {
                    if(acceptedPath!=null) { args.Add("--profile"); args.Add(acceptedPath); }
                    else if(presetTimeframe!=null) { args.Add("--preset-timeframe"); args.Add(presetTimeframe); }
                    args.Add("--wallet-capital"); args.Add(capital.Value.ToString("0.########",CultureInfo.InvariantCulture));
                }
                string confirm=attach?"Retomar o supervisor da campanha Paper selecionada mantendo a carteira e a política?":
                    "Iniciar Factory e Monitor Paper com o perfil escolhido? A primeira carteira usará "+
                    capital.Value.ToString("0.########",CultureInfo.CurrentCulture)+" USDT. Uma carteira existente usará seu saldo gravado.";
                if(MessageBox.Show(this,confirm,Text,MessageBoxButtons.OKCancel,MessageBoxIcon.Question)!=DialogResult.OK) return;
                using(var process=Process.Start(ProcessInfo(args.ToArray()))) {
                    if(process==null) throw new InvalidOperationException("O supervisor não iniciou.");
                }
                status.Text="Consulte o estado na janela do supervisor. O botão Abrir 3:flow acompanha a campanha.";
            } catch(Exception e) { status.Text=e.Message; }
        }
    }
}
