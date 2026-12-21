using System;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.ServiceProcess;

// Built with the .NET Framework x64 compiler included with Windows Server.
// A job ties Node's lifetime to this SCM instance, including unexpected exits.
internal sealed class TerminalService : ServiceBase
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
    private Process node;
    private volatile bool stopping;

    private TerminalService(string[] settings)
    {
        this.settings = settings;
        ServiceName = "SyfraWindowsTerminal";
        CanShutdown = true;
        AutoLog = false;
    }

    private static void Main(string[] args)
    {
        if (args.Length != 4) throw new ArgumentException("Expected node.exe, server, bundle and port.");
        Run(new TerminalService(args));
    }

    protected override void OnStart(string[] args)
    {
        IntPtr job = CreateJobObject(IntPtr.Zero, null);
        Limits limits = new Limits();
        limits.Basic.Flags = 0x2000; // JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if (job == IntPtr.Zero || !SetInformationJobObject(job, 9, ref limits, (uint)Marshal.SizeOf(typeof(Limits)))
            || !AssignProcessToJobObject(job, Process.GetCurrentProcess().Handle))
            throw new Win32Exception(Marshal.GetLastWin32Error());
        // The process owns the only job handle. Windows closes it on service host exit.
        ProcessStartInfo start = new ProcessStartInfo(settings[0],
            "\"" + settings[1] + "\" --bundle \"" + settings[2] + "\" --port " + settings[3]);
        start.WorkingDirectory = Path.GetDirectoryName(settings[1]);
        start.UseShellExecute = false;
        start.CreateNoWindow = true;
        node = new Process();
        node.StartInfo = start;
        node.EnableRaisingEvents = true;
        node.Exited += delegate { if (!stopping) Environment.Exit(1); };
        node.Start();
    }

    protected override void OnStop()
    {
        stopping = true;
        try
        {
            if (node != null && !node.HasExited) { node.Kill(); node.WaitForExit(5000); }
        }
        catch (InvalidOperationException) { /* Node stopped concurrently. */ }
    }

    protected override void OnShutdown() { OnStop(); }
}
