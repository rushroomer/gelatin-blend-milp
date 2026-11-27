using System;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Net;
using System.Net.Sockets;
using System.Reflection;
using System.Threading;
using System.Windows.Forms;

[assembly: AssemblyTitle("明胶配方演示")]
[assembly: AssemblyVersion("1.0.0.0")]

internal static class Launcher
{
    private static readonly string InstallDir = AppDomain.CurrentDomain.BaseDirectory;
    private static string Cache = Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
        "FactoryBlendDemo", BuildVersion.Id);

    [STAThread]
    private static int Main(string[] args)
    {
        bool check = args.Length == 2 && args[0] == "--check";
        var testCache = Environment.GetEnvironmentVariable("FACTORY_DEMO_CHECK_DIR");
        if (check && !String.IsNullOrEmpty(testCache))
            Cache = Path.Combine(Path.GetFullPath(testCache), BuildVersion.Id);
        using (var startup = new Mutex(false, "Local\\FactoryBlendDemo-" + BuildVersion.Id))
        {
            bool acquired = false;
            try
            {
                try { acquired = startup.WaitOne(TimeSpan.FromSeconds(90)); }
                catch (AbandonedMutexException) { acquired = true; }
                if (!acquired)
                    throw new InvalidOperationException("演示正在启动，请稍后再试。");
                EnsureRuntime();
                if (check)
                {
                    using (var process = StartPython("--check " + Quote(Path.GetFullPath(args[1])), true))
                    {
                        process.WaitForExit();
                        return process.ExitCode;
                    }
                }
                OpenDemo();
                return 0;
            }
            catch (Exception e)
            {
                if (!check)
                    MessageBox.Show(e.Message + "\n\n日志目录：" + Cache, "明胶配方演示", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 1;
            }
            finally
            {
                if (acquired)
                    startup.ReleaseMutex();
            }
        }
    }

    private static void EnsureRuntime()
    {
        if (File.Exists(Path.Combine(Cache, ".ready")))
            return;
        var assembly = Assembly.GetExecutingAssembly();
        using (var payload = assembly.GetManifestResourceStream("factory-demo.zip"))
        using (var archive = new ZipArchive(payload, ZipArchiveMode.Read))
        {
            string prefix = Cache + Path.DirectorySeparatorChar;
            foreach (var entry in archive.Entries)
            {
                string target = Path.GetFullPath(Path.Combine(Cache, entry.FullName));
                if (!target.StartsWith(prefix, StringComparison.OrdinalIgnoreCase))
                    throw new InvalidDataException("演示运行包格式无效。");
                Directory.CreateDirectory(Path.GetDirectoryName(target));
                entry.ExtractToFile(target, true);
            }
        }
        File.WriteAllText(Path.Combine(Cache, ".ready"), BuildVersion.Id);
    }

    private static Process StartPython(string arguments, bool check)
    {
        var start = new ProcessStartInfo
        {
            FileName = Path.Combine(Cache, "python", check ? "python.exe" : "pythonw.exe"),
            Arguments = "-I -B " + Quote(Path.Combine(Cache, "launch_demo.py")) + " " + arguments,
            WorkingDirectory = Cache,
            UseShellExecute = false,
            CreateNoWindow = true
        };
        start.EnvironmentVariables["FACTORY_DEMO_OUTPUT_DIR"] = InstallDir;
        start.EnvironmentVariables["PATH"] = Path.Combine(Cache, "python") + ";" +
            Path.Combine(Cache, "python", "DLLs") + ";" + Environment.GetFolderPath(Environment.SpecialFolder.System);
        return Process.Start(start);
    }

    private static void OpenDemo()
    {
        string readyFile = Path.Combine(Cache, "server.txt");
        if (File.Exists(readyFile))
        {
            string[] saved = File.ReadAllLines(readyFile);
            int oldPid, oldPort;
            if (saved.Length == 2 && int.TryParse(saved[0], out oldPid) && int.TryParse(saved[1], out oldPort)
                && IsDemoProcess(oldPid) && Responds(oldPort))
            {
                OpenBrowser(oldPort);
                return;
            }
        }

        var listener = new TcpListener(IPAddress.Loopback, 0);
        listener.Start();
        int port = ((IPEndPoint)listener.LocalEndpoint).Port;
        listener.Stop();
        using (var server = StartPython(port.ToString(), false))
        {
            var clock = Stopwatch.StartNew();
            while (!server.HasExited && clock.Elapsed < TimeSpan.FromSeconds(35))
            {
                if (Responds(port))
                {
                    File.WriteAllLines(readyFile, new[] { server.Id.ToString(), port.ToString() });
                    OpenBrowser(port);
                    return;
                }
                Thread.Sleep(250);
            }
            if (!server.HasExited)
                server.Kill();
        }
        throw new InvalidOperationException("演示服务未能启动。请查看 demo.log 后重试。");
    }

    private static bool IsDemoProcess(int pid)
    {
        try
        {
            using (Process process = Process.GetProcessById(pid))
                return String.Equals(process.MainModule.FileName, Path.Combine(Cache, "python", "pythonw.exe"),
                    StringComparison.OrdinalIgnoreCase);
        }
        catch (ArgumentException) { return false; }
        catch (System.ComponentModel.Win32Exception) { return false; }
        catch (InvalidOperationException) { return false; }
    }

    private static bool Responds(int port)
    {
        var request = (HttpWebRequest)WebRequest.Create(Address(port) + "_stcore/health");
        request.Proxy = null;
        request.Timeout = 750;
        request.ReadWriteTimeout = 750;
        try
        {
            using (var response = (HttpWebResponse)request.GetResponse())
            using (var reader = new StreamReader(response.GetResponseStream()))
                return reader.ReadToEnd() == "ok";
        }
        catch (WebException) { return false; }
    }

    private static string Address(int port) { return "http://127.0.0.1:" + port + "/"; }

    private static void OpenBrowser(int port)
    {
        Process.Start(new ProcessStartInfo(Address(port)) { UseShellExecute = true });
    }

    private static string Quote(string argument) { return "\"" + argument + "\""; }
}
