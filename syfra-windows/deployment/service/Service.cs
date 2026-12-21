using System;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.ServiceProcess;

// Built with the .NET Framework x64 compiler included with Windows Server.
// A job ties the process tree's lifetime to this SCM instance, including unexpected exits.
internal sealed class SyfraHost : ServiceBase
{
    [StructLayout(LayoutKind.Sequential)]
    private struct BasicLimits
    {
        public long ProcessTime, JobTime;
        public uint Flags;
        public UIntPtr MinWorkingSet, MaxWorkingSet;
        public uint ActiveProcesses;
        public UIntPtr Affinity;
        public uint Priority, Scheduling;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct Limits
    {
        public BasicLimits Basic;
        public ulong ReadOperations, WriteOperations, OtherOperations;
        public ulong ReadBytes, WriteBytes, OtherBytes;
        public UIntPtr ProcessMemory, JobMemory, PeakProcessMemory, PeakJobMemory;
    }

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern IntPtr CreateJobObject(IntPtr attributes, string name);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool SetInformationJobObject(IntPtr job, int type, ref Limits info, uint size);

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool AssignProcessToJobObject(IntPtr job, IntPtr process);

    private readonly string[] settings;
    private Process child;
    private volatile bool stopping;

    private SyfraHost(string[] settings)
    {
        this.settings = settings;
        ServiceName = settings[0];
        CanShutdown = true;
        AutoLog = false;
    }

    private static void Main(string[] args)
    {
        if (args.Length != 4) throw new ArgumentException("Expected service, release, Python and home.");
        Run(new SyfraHost(args));
    }

    protected override void OnStart(string[] args)
    {
        IntPtr job = CreateJobObject(IntPtr.Zero, null);
        Limits limits = new Limits();
        bool supervisor = ServiceName == "SyfraSupervisor";
        if (!supervisor && ServiceName != "SyfraWindowsTerminal") throw new ArgumentException("Unknown unit");
        string home = settings[3];
        string[] config = File.ReadAllLines(Path.Combine(home, @"config\limits.txt"));
        int workers = int.Parse(config[0]), memory = int.Parse(config[1]), processes = int.Parse(config[2]);
        if (workers < 1 || workers > 8 || memory < 1 || memory > 12 || processes < 8 || processes > 128)
            throw new ArgumentException("Invalid limits");
        limits.Basic.ActiveProcesses = (uint)processes;
        limits.JobMemory = new UIntPtr((ulong)(supervisor ? memory : 2) << 30);
        limits.Basic.Flags = 0x2000 | 0x200 | 0x8; // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if (job == IntPtr.Zero || !SetInformationJobObject(job, 9, ref limits, (uint)Marshal.SizeOf(typeof(Limits)))
            || !AssignProcessToJobObject(job, Process.GetCurrentProcess().Handle))
            throw new Win32Exception(Marshal.GetLastWin32Error());
        // The process owns the only job handle. Windows closes it on service host exit.
        string release = settings[1], python = settings[2];
        string runtime = Path.Combine(release, "runtime");
        string service = Path.Combine(release, @"deployment\service");
        string common = Path.Combine(runtime, "syfra");
        string worker = Path.Combine(runtime, "zustmme");
        string command = supervisor ? Path.Combine(service, "supervisor.py") : Path.Combine(release, @"bundle\server.mjs");
        ProcessStartInfo start = new ProcessStartInfo(supervisor ? python : Path.Combine(runtime, @"node\node.exe"),
            (supervisor ? "-B " : "") + "\"" + command + "\"");
        start.WorkingDirectory = common;
        start.UseShellExecute = false;
        start.CreateNoWindow = true;
        var env = start.EnvironmentVariables;
        env.Clear();
        foreach (string key in new string[] { "SystemRoot", "WINDIR", "ComSpec", "PATHEXT", "ProgramData",
            "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "SystemDrive", "COMPUTERNAME",
            "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS", "USERNAME", "USERDOMAIN" })
        {
            string value = Environment.GetEnvironmentVariable(key);
            if (value != null) env[key] = value;
        }
        env["PATH"] = String.Join(";", Path.GetDirectoryName(python), Path.Combine(runtime, "node"),
            Environment.SystemDirectory, Environment.GetEnvironmentVariable("SystemRoot"));
        env["SYFRA_HOME"] = home;
        env["SYFRA_RUNTIME"] = worker;
        env["SYFRA_STATE"] = Path.Combine(home, "state");
        env["SYFRA_CAMPAIGN_SCOPE"] = "paper";
        env["SYFRA_EXECUTION_DIR"] = Path.Combine(home, @"state\live");
        env["SYFRA_FACTORY_WORKERS"] = workers.ToString();
        env["SYFRA_FREE_GIB"] = int.Parse(config[3]).ToString();
        env["ALGOMAKER_PYTHON"] = python;
        env["QUANTINSIGHT_ROOT"] = Path.Combine(runtime, "quantinsight");
        env["PYTHONPATH"] = String.Join(";", service, Path.Combine(release, "engine"), common, worker,
            Path.Combine(runtime, @"quantinsight\src"));
        env["PYTHONUTF8"] = env["PYTHONDONTWRITEBYTECODE"] = env["PYTHONNOUSERSITE"] = "1";
        env["OMP_NUM_THREADS"] = env["OPENBLAS_NUM_THREADS"] = env["MKL_NUM_THREADS"] = env["NUMEXPR_NUM_THREADS"] = "1";
        env["USERPROFILE"] = env["HOME"] = Path.Combine(home, "profile");
        env["MM_DATA_HOME"] = Path.Combine(home, @"profile\AlgoMaker");
        env["LOCALAPPDATA"] = Path.Combine(home, @"profile\AppData\Local");
        env["APPDATA"] = Path.Combine(home, @"profile\AppData\Roaming");
        env["TEMP"] = env["TMP"] = Path.Combine(home, "temp");
        child = new Process();
        child.StartInfo = start;
        child.EnableRaisingEvents = true;
        child.Exited += delegate { if (!stopping) Environment.Exit(1); };
        child.Start();
    }

    protected override void OnStop()
    {
        stopping = true;
        try
        {
            if (child != null && !child.HasExited) { child.Kill(); child.WaitForExit(5000); }
        }
        catch (InvalidOperationException) { /* Node stopped concurrently. */ }
    }

    protected override void OnShutdown() { OnStop(); }
}
