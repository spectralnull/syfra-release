using System;
using System.Diagnostics;
using System.ServiceProcess;
using System.IO;

sealed class Observer : ServiceBase {
    readonly string python;
    Process reader;
    volatile bool stopping;

    Observer(string executable) {
        ServiceName = "SyfraPositionAlerts";
        CanShutdown = true;
        python = executable;
    }
    protected override void OnStart(string[] args) {
        string dir = AppDomain.CurrentDomain.BaseDirectory;
        var info = new ProcessStartInfo(python, "-I -B \"" + Path.Combine(dir, "runner.py") + "\" watch") {
            WorkingDirectory = dir, UseShellExecute = false, CreateNoWindow = true,
            RedirectStandardInput = true
        };
        stopping = false;
        reader = Process.Start(info);
        reader.Exited += delegate { if (!stopping) Environment.Exit(1); };
        reader.EnableRaisingEvents = true;
    }
    protected override void OnStop() {
        stopping = true;
        if (!reader.HasExited) {
            reader.StandardInput.Close();
            reader.WaitForExit(15000);
        }
        reader.Dispose();
    }
    protected override void OnShutdown() { OnStop(); }
    static void Main(string[] args) { ServiceBase.Run(new Observer(args[0])); }
}
