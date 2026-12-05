// The Line - Windows launcher (slice 2).
// Compiled by windows\build.cmd with the C# 5 compiler that ships with Windows (.NET Framework 4.x).
// It starts or attaches to server.py on 127.0.0.1, opens the page as an Edge app window (its own Edge profile in
// local\edge-profile) and sits in the tray. It only ever talks to http://127.0.0.1:<port>/. It never kills a
// process it did not start (pid + start time).
//
//   "The Line.exe"                       start window + tray icon, start or attach, open the window
//   "The Line.exe" --tray                same, without the start window and without opening the window
//                                        (used by "Start with Windows")
//   "The Line.exe" --selftest <folder> [--port N] [--install-root <scratch> --data-root <scratch>]
//                                        headless: the start window painted off-screen into local\winapp_splash_*.png,
//                                        the desktop button and its menu into local\presence_*.png (+ presence_sheet.png),
//                                        survive check, start or attach, check /api/state, stop what it
//                                        started through POST /api/shutdown (hard kill only as the fallback); with the
//                                        two scratch folders also the installed layout (see Layout).
//                                        No window, no tray, no message box, no Edge.
//                                        Log: <folder>\local\winapp_selftest.log
//   --install-root <folder> --data-root <folder> --no-shortcut
//                                        installed layout only: other folders than %LOCALAPPDATA%\Programs\The Line and
//                                        %LOCALAPPDATA%\The Line; no Start menu shortcut
//
// Tray: Open The Line / Show the button / Start with Windows / Quit (The Line keeps running) / Stop The Line (asks first,
// default No). The desktop button (0.15.0): a small round button on top of the desktop that never takes the focus and
// hides while a full-screen app is in front; a click opens a small menu (state, newest AI line, Open The Line, Notify me,
// Motion, Settings). It reads GET /api/peek every 3 s and writes POST /api/settings with the data folder's page token.
// The ring is a 270 degree dial. The installed layout attaches only to its own server: GET /api/peek?nonce=
// must carry the HMAC proof made with this data folder's key, else one small window says another The Line runs.
// System DPI aware; every size is scaled with the display (see Dpi).
// The assembly version is not typed here: build.cmd generates it from VERSION in server.py.

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Drawing.Text;
using System.IO;
using System.Net;
using System.Net.NetworkInformation;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Win32;

[assembly: System.Reflection.AssemblyTitle("The Line")]
[assembly: System.Reflection.AssemblyProduct("The Line")]

namespace TheLine
{
    // ------------------------------------------------------------------ logging

    class Log
    {
        readonly string path;
        readonly bool toStdout;
        readonly object gate = new object();

        public Log(string path, bool toStdout, bool fresh)
        {
            this.path = path;
            this.toStdout = toStdout;
            try
            {
                Directory.CreateDirectory(Path.GetDirectoryName(path));
                if (fresh) File.WriteAllText(path, "", new UTF8Encoding(false));
            }
            catch (Exception) { }
        }

        public void Line(string text)
        {
            string line = DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss") + "  " + text;
            lock (gate)
            {
                if (toStdout)
                {
                    try { Console.WriteLine(line); } catch (Exception) { }
                }
                try { File.AppendAllText(path, line + "\r\n", new UTF8Encoding(false)); } catch (Exception) { }
            }
        }
    }

    // ------------------------------------------------------------------ processes (Toolhelp snapshot)

    class ProcInfo
    {
        public int Pid;
        public int ParentPid;
        public string Name;
        public DateTime Start;   // DateTime.MinValue when it could not be read
        public int Depth;
    }

    static class Procs
    {
        const uint TH32CS_SNAPPROCESS = 0x2;

        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
        struct PROCESSENTRY32
        {
            public uint dwSize;
            public uint cntUsage;
            public uint th32ProcessID;
            public IntPtr th32DefaultHeapID;
            public uint th32ModuleID;
            public uint cntThreads;
            public uint th32ParentProcessID;
            public int pcPriClassBase;
            public uint dwFlags;
            [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)]
            public string szExeFile;
        }

        [DllImport("kernel32.dll", SetLastError = true)]
        static extern IntPtr CreateToolhelp32Snapshot(uint flags, uint pid);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true, EntryPoint = "Process32FirstW")]
        static extern bool Process32First(IntPtr snapshot, ref PROCESSENTRY32 entry);

        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true, EntryPoint = "Process32NextW")]
        static extern bool Process32Next(IntPtr snapshot, ref PROCESSENTRY32 entry);

        [DllImport("kernel32.dll", SetLastError = true)]
        static extern bool CloseHandle(IntPtr handle);

        public static List<ProcInfo> Snapshot()
        {
            List<ProcInfo> list = new List<ProcInfo>();
            IntPtr snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
            if (snap == IntPtr.Zero || snap == new IntPtr(-1)) return list;
            try
            {
                PROCESSENTRY32 e = new PROCESSENTRY32();
                e.dwSize = (uint)Marshal.SizeOf(typeof(PROCESSENTRY32));
                if (!Process32First(snap, ref e)) return list;
                do
                {
                    ProcInfo p = new ProcInfo();
                    p.Pid = (int)e.th32ProcessID;
                    p.ParentPid = (int)e.th32ParentProcessID;
                    p.Name = e.szExeFile;
                    list.Add(p);
                } while (Process32Next(snap, ref e));
            }
            finally { CloseHandle(snap); }
            return list;
        }

        public static DateTime StartOf(int pid)
        {
            try
            {
                using (Process p = Process.GetProcessById(pid))
                {
                    if (p.HasExited) return DateTime.MinValue;
                    return p.StartTime;
                }
            }
            catch (Exception) { return DateTime.MinValue; }
        }

        // True only if the process with this pid is alive AND is the same process (same start time).
        public static bool SameAlive(int pid, DateTime start)
        {
            if (start == DateTime.MinValue) return false;
            DateTime now = StartOf(pid);
            return now != DateTime.MinValue && now == start;
        }

        // The root and every descendant. A child counts only if it started after its parent,
        // so a reused parent pid never pulls in a stranger's process.
        public static List<ProcInfo> Tree(int rootPid, DateTime rootStart)
        {
            List<ProcInfo> outList = new List<ProcInfo>();
            if (!SameAlive(rootPid, rootStart)) return outList;
            List<ProcInfo> all = Snapshot();
            ProcInfo root = new ProcInfo();
            root.Pid = rootPid;
            root.Start = rootStart;
            root.Depth = 0;
            root.Name = "?";
            foreach (ProcInfo a in all) if (a.Pid == rootPid) root.Name = a.Name;
            outList.Add(root);
            Queue<ProcInfo> todo = new Queue<ProcInfo>();
            todo.Enqueue(root);
            HashSet<int> seen = new HashSet<int>();
            seen.Add(rootPid);
            while (todo.Count > 0)
            {
                ProcInfo parent = todo.Dequeue();
                foreach (ProcInfo c in all)
                {
                    if (c.ParentPid != parent.Pid || seen.Contains(c.Pid)) continue;
                    DateTime cs = StartOf(c.Pid);
                    if (cs == DateTime.MinValue || cs < parent.Start) continue;
                    ProcInfo child = new ProcInfo();
                    child.Pid = c.Pid;
                    child.ParentPid = parent.Pid;
                    child.Name = c.Name;
                    child.Start = cs;
                    child.Depth = parent.Depth + 1;
                    seen.Add(c.Pid);
                    outList.Add(child);
                    todo.Enqueue(child);
                }
            }
            return outList;
        }
    }

    // ------------------------------------------------------------------ the server: find, start, attach, stop

    class Server
    {
        public readonly string AppDir;    // the program folder: server.py, index.html (the cwd of the server)
        public readonly string DataDir;   // config.json, room\, local\ (the same folder in a clone)
        public readonly bool Installed;   // installed layout: the server gets THE_LINE_DATA=DataDir
        public int Port = 5120;
        public bool StartedByUs;
        public string RunningVersion;     // the version /api/state gave on the last attach or start
        readonly Log log;
        int rootPid;
        DateTime rootStart = DateTime.MinValue;
        readonly List<ProcInfo> known = new List<ProcInfo>();

        static readonly string[] StrippedEnv = { "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL" };

        public Server(string appDir, Log log) : this(appDir, appDir, false, log) { }

        public Server(string programDir, string dataDir, bool installed, Log log)
        {
            AppDir = programDir;
            DataDir = dataDir;
            Installed = installed;
            this.log = log;
        }

        public string Url { get { return "http://127.0.0.1:" + Port + "/"; } }
        public int RootPid { get { return rootPid; } }
        public DateTime RootStart { get { return rootStart; } }

        Dictionary<string, object> ReadConfig()
        {
            string p = Path.Combine(DataDir, "config.json");
            if (!File.Exists(p)) return null;
            try
            {
                JavaScriptSerializer js = new JavaScriptSerializer();
                return js.Deserialize<Dictionary<string, object>>(File.ReadAllText(p));
            }
            catch (Exception ex)
            {
                log.Line("config.json could not be read (" + ex.Message + "); using defaults");
                return null;
            }
        }

        // Port from config.json, default 5120 (the server writes config.json with 5120 when it is missing).
        public void LoadPort()
        {
            Port = 5120;
            Dictionary<string, object> cfg = ReadConfig();
            if (cfg != null && cfg.ContainsKey("port") && cfg["port"] != null)
            {
                try
                {
                    int p = Convert.ToInt32(cfg["port"]);
                    if (p > 0 && p < 65536) Port = p;
                }
                catch (Exception) { }
            }
        }

        public bool Listening()
        {
            try
            {
                foreach (IPEndPoint ep in IPGlobalProperties.GetIPGlobalProperties().GetActiveTcpListeners())
                {
                    if (ep.Port != Port) continue;
                    if (ep.Address.Equals(IPAddress.Loopback) || ep.Address.Equals(IPAddress.Any)) return true;
                }
            }
            catch (Exception) { }
            return false;
        }

        // GET http://127.0.0.1:<port><path> ; no proxy, short timeout. code 0 = no answer.
        public int Get(string path, out string body)
        {
            return Get(path, null, out body);
        }

        public int Get(string path, string token, out string body)
        {
            body = "";
            try
            {
                HttpWebRequest req = (HttpWebRequest)WebRequest.Create(Url + path.TrimStart('/'));
                req.Proxy = null;
                req.KeepAlive = false;
                req.Timeout = 3000;
                req.ReadWriteTimeout = 3000;
                if (token != null) req.Headers["X-Line-Token"] = token;
                using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse())
                using (StreamReader r = new StreamReader(resp.GetResponseStream(), Encoding.UTF8))
                {
                    body = r.ReadToEnd();
                    return (int)resp.StatusCode;
                }
            }
            catch (WebException ex)
            {
                HttpWebResponse resp = ex.Response as HttpWebResponse;
                if (resp != null)
                {
                    int code = (int)resp.StatusCode;
                    resp.Close();
                    return code;
                }
                return 0;
            }
            catch (Exception) { return 0; }
        }

        public int Probe(out string body)
        {
            return Get("/", out body);
        }

        // "This port is The Line": GET /api/state answers 200 with JSON that has a version field.
        public bool IsTheLine(out string version)
        {
            version = null;
            string body;
            if (Get("/api/state", out body) != 200) return false;
            try
            {
                Dictionary<string, object> st = new JavaScriptSerializer().Deserialize<Dictionary<string, object>>(body);
                if (st == null || !st.ContainsKey("version") || st["version"] == null) return false;
                version = Convert.ToString(st["version"]);
                return version.Length > 0;
            }
            catch (Exception) { return false; }
        }

        public bool IsTheLine()
        {
            string v;
            return IsTheLine(out v);
        }

        static string OnPath(string exe)
        {
            string path = Environment.GetEnvironmentVariable("PATH") ?? "";
            foreach (string dir in path.Split(';'))
            {
                string d = dir.Trim().Trim('"');
                if (d.Length == 0) continue;
                // The WindowsApps "python.exe" is a Store alias: it can open the Store instead of running Python.
                if (d.IndexOf("\\WindowsApps", StringComparison.OrdinalIgnoreCase) >= 0) continue;
                try
                {
                    string full = Path.Combine(d, exe);
                    if (File.Exists(full)) return full;
                }
                catch (Exception) { }
            }
            return null;
        }

        // Which rule FindPython used, for the log: bundled, python_path, py.exe or PATH.
        public string PythonFrom = "";

        // A Python bundled with the program (<program folder>\python\python.exe), else config.json python_path, else
        // py.exe -3, else python.exe on PATH.
        public bool FindPython(out string exe, out string args)
        {
            exe = null;
            args = "";
            PythonFrom = "";
            string bundled = Path.Combine(AppDir, @"python\python.exe");
            if (File.Exists(bundled)) { exe = bundled; PythonFrom = "bundled"; return true; }
            Dictionary<string, object> cfg = ReadConfig();
            if (cfg != null && cfg.ContainsKey("python_path") && cfg["python_path"] is string)
            {
                string pp = Environment.ExpandEnvironmentVariables(((string)cfg["python_path"]).Trim());
                if (pp.Length > 0)
                {
                    if (File.Exists(pp)) { exe = pp; PythonFrom = "python_path"; return true; }
                    log.Line("python_path in config.json does not exist: " + pp);
                }
            }
            string win = Environment.GetEnvironmentVariable("WINDIR") ?? "C:\\Windows";
            string py = Path.Combine(win, "py.exe");
            if (!File.Exists(py)) py = OnPath("py.exe");
            if (py != null) { exe = py; args = "-3"; PythonFrom = "py.exe"; return true; }
            string python = OnPath("python.exe");
            if (python != null) { exe = python; PythonFrom = "PATH"; return true; }
            return false;
        }

        public const string NoPython = "Python 3.9 or newer was not found on this computer. The Line runs on Python: get it from python.org " +
                                       "(the Windows installer, with \"Add python.exe to PATH\" ticked), then start The Line again.";

        // Runs the found Python once, hidden, and asks for 3.9 or newer. why = what is wrong (empty when fine).
        public bool PythonOk(string exe, string pyArgs, out string why)
        {
            why = "";
            try
            {
                ProcessStartInfo psi = new ProcessStartInfo(exe, (pyArgs.Length > 0 ? pyArgs + " " : "") +
                    "-c \"import sys; sys.exit(0 if sys.version_info >= (3, 9) else 9)\"");
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.WindowStyle = ProcessWindowStyle.Hidden;
                using (Process p = Process.Start(psi))
                {
                    if (!p.WaitForExit(20000))
                    {
                        try { p.Kill(); } catch (Exception) { }
                        why = exe + " did not answer within 20 s";
                        return false;
                    }
                    if (p.ExitCode == 9) { why = exe + " is older than Python 3.9"; return false; }
                    if (p.ExitCode != 0) { why = exe + " " + pyArgs + " ended with code " + p.ExitCode; return false; }
                    return true;
                }
            }
            catch (Exception ex)
            {
                why = exe + " could not be run: " + ex.Message;
                return false;
            }
        }

        public string LocalDir { get { return Path.Combine(DataDir, "local"); } }
        public string ErrLog { get { return Path.Combine(LocalDir, "server.err.log"); } }
        public string OutLog { get { return Path.Combine(LocalDir, "server.out.log"); } }

        public string ErrTail(int lines)
        {
            try
            {
                using (FileStream fs = new FileStream(ErrLog, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete))
                using (StreamReader r = new StreamReader(fs, Encoding.UTF8))
                {
                    string[] all = r.ReadToEnd().Replace("\r\n", "\n").TrimEnd('\n').Split('\n');
                    int from = Math.Max(0, all.Length - lines);
                    return string.Join("\r\n", all, from, all.Length - from);
                }
            }
            catch (Exception) { return "(local\\server.err.log is empty or missing)"; }
        }

        // Attach if The Line already answers on the port, otherwise start server.py and wait up to 30 s.
        public bool Ensure(out string error)
        {
            error = null;
            Foreign = false;
            LoadPort();
            log.Line(Installed ? "program folder " + AppDir + ", data folder " + DataDir + ", port " + Port
                               : "app folder " + AppDir + ", port " + Port);
            if (Listening())
            {
                // Something listens. Give a server that is still starting up to 10 s to answer.
                DateTime until = DateTime.Now.AddSeconds(10);
                string version = null;
                bool line = false;
                while (true)
                {
                    line = IsTheLine(out version);
                    if (line || DateTime.Now > until) break;
                    Thread.Sleep(500);
                }
                if (line)
                {
                    StartedByUs = false;
                    RunningVersion = version;
                    Foreign = false;
                    ForeignWhy = "";
                    if (Installed)
                    {   // the installed layout attaches only to its own server (the clone layout attaches as before)
                        string why;
                        bool ours = OwnsPort(out why);
                        log.Line("OWNER: " + (ours ? "ours: " : "NOT ours: ") + why);
                        if (!ours)
                        {
                            Foreign = true;
                            ForeignWhy = why;
                            log.Line("ATTACH refused: " + Url + " (version " + version + ") belongs to another The Line; nothing is stopped, moved or written");
                            return true;
                        }
                    }
                    log.Line("ATTACH: " + Url + "api/state answers HTTP 200 with version " + version +
                             "; this launcher did not start it and will never kill it");
                    if (version != Program.AppVersion())
                    {
                        log.Line("ATTACH: the running server is version " + version + ", this launcher carries " + Program.AppVersion() +
                                 ". It was NOT restarted; the tray offers \"Restart The Line on " + Program.AppVersion() +
                                 "\" when that server uses this launcher's data folder");
                    }
                    return true;
                }
                string body;
                int code = Get("/api/state", out body);
                error = "Port " + Port + " on 127.0.0.1 is in use by something that is not The Line (GET /api/state: HTTP " + code + ").";
                log.Line("ERROR: " + error);
                return false;
            }
            return Start(out error);
        }

        bool Start(out string error)
        {
            error = null;
            if (!File.Exists(Path.Combine(AppDir, "server.py")))
            {
                error = "server.py was not found in " + AppDir;
                log.Line("ERROR: " + error);
                return false;
            }
            string exe, pyArgs, why;
            if (!FindPython(out exe, out pyArgs))
            {
                error = NoPython;
                log.Line("ERROR: no Python found (bundled python\\python.exe, python_path, py.exe, python.exe on PATH). " + error);
                return false;
            }
            log.Line("PYTHON: " + PythonFrom + ": " + exe + (pyArgs.Length > 0 ? " " + pyArgs : ""));
            if (!PythonOk(exe, pyArgs, out why))
            {
                error = NoPython + "\r\n\r\n(" + why + ")";
                log.Line("ERROR: " + why + ". " + NoPython);
                return false;
            }
            Directory.CreateDirectory(LocalDir);
            string cmd = Path.Combine(Environment.SystemDirectory, "cmd.exe");
            // cmd /s /c "<line>": /s strips exactly the outer quotes. The server writes straight into the log
            // files, so nothing here holds a pipe the server could block on. The logs live in the data folder.
            string line = "\"" + exe + "\"" + (pyArgs.Length > 0 ? " " + pyArgs : "") +
                          " -X utf8 server.py >> \"" + OutLog + "\" 2>> \"" + ErrLog + "\"";
            // Plain CreateProcess: no job object, so the server outlives this launcher (tray "Quit").
            ProcessStartInfo psi = new ProcessStartInfo(cmd, "/d /s /c \"" + line + "\"");
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            psi.WindowStyle = ProcessWindowStyle.Hidden;
            psi.WorkingDirectory = AppDir;
            foreach (string name in StrippedEnv)
            {
                if (psi.EnvironmentVariables.ContainsKey(name)) psi.EnvironmentVariables.Remove(name);
            }
            if (Installed) psi.EnvironmentVariables["THE_LINE_DATA"] = DataDir;   // a clone keeps today's behaviour
            log.Line("START: " + exe + (pyArgs.Length > 0 ? " " + pyArgs : "") + " -X utf8 server.py (hidden, ANTHROPIC_* removed" +
                     (Installed ? ", cwd " + AppDir + ", THE_LINE_DATA=" + DataDir : "") + ")");
            Process proc;
            try
            {
                proc = Process.Start(psi);
            }
            catch (Exception ex)
            {
                error = "Could not start the server: " + ex.Message;
                log.Line("ERROR: " + error);
                return false;
            }
            StartedByUs = true;
            rootPid = proc.Id;
            rootStart = Procs.StartOf(proc.Id);
            log.Line("started cmd.exe pid " + proc.Id);

            DateTime until = DateTime.Now.AddSeconds(30);
            while (DateTime.Now < until)
            {
                if (proc.HasExited)
                {
                    error = "The server stopped right away (exit " + proc.ExitCode + ").\r\n\r\n" + ErrTail(15);
                    log.Line("ERROR: server exited with code " + proc.ExitCode);
                    StartedByUs = false;
                    proc.Dispose();
                    return false;
                }
                if (Listening())
                {
                    string body;
                    int code = Probe(out body);
                    if (code == 200)
                    {
                        string v;
                        if (IsTheLine(out v)) RunningVersion = v;
                        Remember();
                        log.Line("server answers HTTP 200 at " + Url);
                        proc.Dispose();
                        return true;
                    }
                }
                Thread.Sleep(300);
            }
            proc.Dispose();
            error = "The server did not answer within 30 seconds.\r\n\r\n" + ErrTail(15);
            log.Line("ERROR: no HTTP 200 within 30 s; stopping what was started");
            string ignore;
            HardStop(out ignore);
            return false;
        }

        // Take over a server another launcher process started (the self-test's child launcher).
        public void Adopt(int pid, DateTime start)
        {
            rootPid = pid;
            rootStart = start;
            StartedByUs = true;
            Remember();
        }

        void Remember()
        {
            foreach (ProcInfo p in Procs.Tree(rootPid, rootStart))
            {
                bool have = false;
                foreach (ProcInfo k in known) if (k.Pid == p.Pid && k.Start == p.Start) have = true;
                if (!have) known.Add(p);
            }
            List<string> parts = new List<string>();
            foreach (ProcInfo k in known) parts.Add(k.Name + " " + k.Pid);
            log.Line("process tree started by this launcher: " + string.Join(", ", parts.ToArray()));
        }

        public List<ProcInfo> Known { get { return known; } }

        public bool AnyStartedAlive()
        {
            if (rootPid != 0 && Procs.SameAlive(rootPid, rootStart)) return true;
            foreach (ProcInfo k in known) if (Procs.SameAlive(k.Pid, k.Start)) return true;
            return false;
        }

        // The page token the server keeps in local\page_token. Never logged.
        public string ReadToken()
        {
            try
            {
                string t = File.ReadAllText(Path.Combine(LocalDir, "page_token"), Encoding.UTF8).Trim();
                return t.Length > 0 ? t : null;
            }
            catch (Exception) { return null; }
        }

        // "Is this my own server" (0.15.0, the same proof as the Mac side): a fresh random 32-hex nonce, GET
        // /api/peek?nonce=<n>, and the answer's "proof" must equal HMAC-SHA256(key, "the-line-own:" + n) in lowercase hex,
        // with key = this data folder's local\page_token (UTF-8, trimmed). Compared in constant time. The key itself is
        // never sent: the request carries no token header. why = the reason, for the log (never the key or the proof).
        public bool OwnsPort(out string why)
        {
            string key = ReadToken();
            if (key == null) { why = "this data folder has no key file (local\\page_token)"; return false; }
            byte[] nb = new byte[16];
            using (RandomNumberGenerator rng = RandomNumberGenerator.Create()) rng.GetBytes(nb);
            string nonce = Hex(nb), body;
            int code = Get("/api/peek?nonce=" + nonce, out body);
            if (code != 200) { why = "GET /api/peek answered HTTP " + code; return false; }
            string proof = null;
            try
            {
                Dictionary<string, object> d = new JavaScriptSerializer().DeserializeObject(body) as Dictionary<string, object>;
                object v;
                if (d != null && d.TryGetValue("proof", out v)) proof = v as string;
            }
            catch (Exception) { }
            if (proof == null) { why = "the answer has no proof (an older The Line, or another program)"; return false; }
            string want;
            using (HMACSHA256 h = new HMACSHA256(Encoding.UTF8.GetBytes(key)))
                want = Hex(h.ComputeHash(Encoding.UTF8.GetBytes("the-line-own:" + nonce)));
            if (!SameText(proof, want)) { why = "the proof does not match this data folder's key (another The Line, from another folder)"; return false; }
            why = "the proof matches this data folder's key";
            return true;
        }

        static string Hex(byte[] b)
        {
            StringBuilder sb = new StringBuilder(b.Length * 2);
            foreach (byte x in b) sb.Append(x.ToString("x2"));
            return sb.ToString();
        }

        // Constant time for equal lengths (a proof is always 64 characters; a different length is not ours anyway).
        static bool SameText(string a, string b)
        {
            if (a == null || b == null || a.Length != b.Length) return false;
            int diff = 0;
            for (int i = 0; i < a.Length; i++) diff |= a[i] ^ b[i];
            return diff == 0;
        }

        // Set by Ensure in the installed layout when the server on the port is not ours (OwnsPort false): the launcher
        // then shows "Another The Line is already running" and stops nothing, moves nothing, writes nothing.
        public bool Foreign;
        public string ForeignWhy = "";

        // POST <path> with a JSON body and the page token (the desktop button's POST /api/settings). code 0 = no answer.
        public int PostJson(string path, string json, out string body)
        {
            body = "";
            string token = ReadToken();
            if (token == null) return 0;
            try
            {
                HttpWebRequest req = (HttpWebRequest)WebRequest.Create(Url + path.TrimStart('/'));
                req.Method = "POST";
                req.Proxy = null;
                req.KeepAlive = false;
                req.Timeout = 4000;
                req.ReadWriteTimeout = 4000;
                req.ServicePoint.Expect100Continue = false;
                req.ContentType = "application/json";
                req.Headers["X-Line-Token"] = token;
                byte[] b = Encoding.UTF8.GetBytes(json);
                req.ContentLength = b.Length;
                using (Stream s = req.GetRequestStream()) s.Write(b, 0, b.Length);
                using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse())
                using (StreamReader r = new StreamReader(resp.GetResponseStream(), Encoding.UTF8))
                {
                    body = r.ReadToEnd();
                    return (int)resp.StatusCode;
                }
            }
            catch (WebException ex)
            {
                HttpWebResponse resp = ex.Response as HttpWebResponse;
                if (resp != null)
                {
                    int code = (int)resp.StatusCode;
                    resp.Close();
                    return code;
                }
                return 0;
            }
            catch (Exception) { return 0; }
        }

        // POST /api/shutdown with the page token. Host is 127.0.0.1:<port> (from the URL). code 0 = no answer.
        public int PostShutdown()
        {
            string token = ReadToken();
            if (token == null)
            {
                log.Line("STOP: local\\page_token is missing or empty; the clean route cannot be used");
                return 0;
            }
            try
            {
                HttpWebRequest req = (HttpWebRequest)WebRequest.Create(Url + "api/shutdown");
                req.Method = "POST";
                req.Proxy = null;
                req.KeepAlive = false;
                req.Timeout = 5000;
                req.ReadWriteTimeout = 5000;
                req.ServicePoint.Expect100Continue = false;
                req.ContentType = "application/json";
                req.Headers["X-Line-Token"] = token;
                byte[] b = Encoding.UTF8.GetBytes("{}");
                req.ContentLength = b.Length;
                using (Stream s = req.GetRequestStream()) s.Write(b, 0, b.Length);
                using (HttpWebResponse resp = (HttpWebResponse)req.GetResponse())
                {
                    return (int)resp.StatusCode;
                }
            }
            catch (WebException ex)
            {
                HttpWebResponse resp = ex.Response as HttpWebResponse;
                if (resp != null)
                {
                    int code = (int)resp.StatusCode;
                    resp.Close();
                    return code;
                }
                return 0;
            }
            catch (Exception) { return 0; }
        }

        // "Stop The Line": the clean route first, for any server on the port. Returns
        //   "clean"   the server ended itself after POST /api/shutdown and the port is free
        //   "hard"    still up after 20 s; this launcher started it, so its own process tree was killed
        //   ""        still up: either the hard stop failed, or this launcher only attached (never killed)
        public string StopServer()
        {
            bool ours = StartedByUs;
            int code = PostShutdown();
            log.Line("STOP: POST " + Url + "api/shutdown -> HTTP " + code);
            DateTime until = DateTime.Now.AddSeconds(20);
            while (Listening() && DateTime.Now < until) Thread.Sleep(250);
            if (!Listening())
            {
                if (ours)
                {
                    // The server ended itself; its cmd.exe follows. Give them 5 s, then end only what is left.
                    DateTime u2 = DateTime.Now.AddSeconds(5);
                    while (AnyStartedAlive() && DateTime.Now < u2) Thread.Sleep(200);
                    if (AnyStartedAlive())
                    {
                        log.Line("STOP: the port is free but a process this launcher started is still running; ending it");
                        string d;
                        HardStop(out d);
                    }
                    StartedByUs = false;
                }
                log.Line("STOP: stopped by the clean route (POST /api/shutdown); port " + Port + " is free");
                return "clean";
            }
            if (ours)
            {
                log.Line("STOP: port " + Port + " still listening 20 s after the clean route; hard stop of the process tree this launcher started");
                string detail;
                HardStop(out detail);
                return Listening() ? "" : "hard";
            }
            log.Line("STOP: port " + Port + " still listening 20 s after the clean route; this launcher did not start it, so it is left running");
            return "";
        }

        // Hard stop of only what this launcher started: the cmd.exe it ran, and every descendant of it or of a
        // process it recorded (same pid AND same start time). Then waits for the port to stop listening.
        public bool HardStop(out string detail)
        {
            detail = "";
            if (!StartedByUs)
            {
                detail = "attached to a server this launcher did not start: left running";
                log.Line("HARD STOP: " + detail);
                return true;
            }
            List<ProcInfo> targets = new List<ProcInfo>();
            HashSet<int> seen = new HashSet<int>();
            List<ProcInfo> roots = new List<ProcInfo>();
            ProcInfo r0 = new ProcInfo();
            r0.Pid = rootPid;
            r0.Start = rootStart;
            roots.Add(r0);
            roots.AddRange(known);
            foreach (ProcInfo r in roots)
            {
                foreach (ProcInfo p in Procs.Tree(r.Pid, r.Start))
                {
                    if (seen.Add(p.Pid)) targets.Add(p);
                }
            }
            targets.Sort(delegate(ProcInfo a, ProcInfo b) { return b.Depth.CompareTo(a.Depth); });
            List<string> killed = new List<string>();
            foreach (ProcInfo t in targets)
            {
                if (!Procs.SameAlive(t.Pid, t.Start)) continue;
                try
                {
                    using (Process p = Process.GetProcessById(t.Pid))
                    {
                        p.Kill();
                        p.WaitForExit(5000);
                    }
                    killed.Add(t.Name + " " + t.Pid);
                }
                catch (Exception ex)
                {
                    log.Line("could not stop " + t.Name + " " + t.Pid + ": " + ex.Message);
                }
            }
            log.Line("HARD STOP: killed " + (killed.Count == 0 ? "nothing (already gone)" : string.Join(", ", killed.ToArray())));
            DateTime until = DateTime.Now.AddSeconds(10);
            while (Listening() && DateTime.Now < until) Thread.Sleep(250);
            bool free = !Listening();
            bool left = false;
            foreach (ProcInfo t in targets) if (Procs.SameAlive(t.Pid, t.Start)) left = true;
            foreach (ProcInfo k in known) if (Procs.SameAlive(k.Pid, k.Start)) left = true;
            StartedByUs = false;
            detail = "port " + Port + (free ? " is free" : " STILL LISTENING") +
                     (left ? "; a started process is STILL RUNNING" : "; no started process is left");
            log.Line("HARD STOP: " + detail);
            return free && !left;
        }
    }

    // ------------------------------------------------------------------ layout: clone or installed

    // Decided once at start.
    //   CLONE      server.py sits next to the exe: program and data are that folder (exactly the behaviour before 0.14).
    //   INSTALLED  otherwise: the program files come out of the zip embedded in this exe into <install root>\app-<version>\
    //              (again when that folder is missing or differs from the embedded manifest; into a temp folder first,
    //              then one rename, so there is never half a folder), and the data lives in <data root>.
    class Layout
    {
        public const string ResourceName = "TheLine.app.zip";
        public bool Installed;
        public string ExeDir, ProgramDir, DataDir, InstallRoot, Version;
        public bool Extracted;                         // this start extracted the program folder
        public readonly List<string> Notes = new List<string>();   // what happened, for the log (written once it exists)

        public static string DefaultInstallRoot()
        {
            return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), @"Programs\The Line");
        }

        public static string DefaultDataRoot()
        {
            return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "The Line");
        }

        public string LocalDir { get { return Path.Combine(DataDir, "local"); } }

        // installRoot / dataRoot: null = the defaults. Returns null with error set when the installed layout cannot be made.
        public static Layout Resolve(string exeDir, string installRoot, string dataRoot, out string error)
        {
            error = null;
            Layout l = new Layout();
            l.ExeDir = exeDir;
            l.Version = Program.AppVersion();
            if (File.Exists(Path.Combine(exeDir, "server.py")))
            {
                l.ProgramDir = exeDir;
                l.DataDir = exeDir;
                l.Notes.Add("layout CLONE: server.py is next to the exe in " + exeDir);
                return l;
            }
            l.Installed = true;
            l.InstallRoot = Path.GetFullPath(installRoot ?? DefaultInstallRoot());
            l.DataDir = Path.GetFullPath(dataRoot ?? DefaultDataRoot());
            l.ProgramDir = Path.Combine(l.InstallRoot, "app-" + l.Version);
            l.Notes.Add("layout INSTALLED: program folder " + l.ProgramDir + ", data folder " + l.DataDir);
            try
            {
                Directory.CreateDirectory(l.DataDir);
                Directory.CreateDirectory(Path.Combine(l.DataDir, "local"));
                Directory.CreateDirectory(l.InstallRoot);
                byte[] zip = EmbeddedZip();
                if (zip == null)
                {
                    error = "This copy of The Line.exe carries no program files (it was built without them), and there is no server.py next to it.";
                    return null;
                }
                List<KeyValuePair<string, string>> manifest = ReadManifest(zip);
                string why = Differs(l.ProgramDir, manifest);
                if (why == null)
                {
                    l.Notes.Add("program folder is complete (" + manifest.Count + " files match the embedded manifest): not extracted");
                    return l;
                }
                l.Notes.Add("program folder " + why + ": extracting " + manifest.Count + " files");
                l.Extracted = Extract(zip, manifest, l.ProgramDir, l.InstallRoot, l.Notes);
                return l;
            }
            catch (Exception ex)
            {
                error = "The Line could not set up its program folder in " + l.ProgramDir + ": " + ex.Message;
                return null;
            }
        }

        static byte[] EmbeddedZip()
        {
            using (Stream s = System.Reflection.Assembly.GetExecutingAssembly().GetManifestResourceStream(ResourceName))
            {
                if (s == null) return null;
                using (MemoryStream m = new MemoryStream())
                {
                    s.CopyTo(m);
                    return m.ToArray();
                }
            }
        }

        // MANIFEST.txt: "the-line <version>", then "<sha256> <relative path>" lines. Paths are checked: relative, no "..".
        static List<KeyValuePair<string, string>> ReadManifest(byte[] zip)
        {
            List<KeyValuePair<string, string>> list = new List<KeyValuePair<string, string>>();
            using (System.IO.Compression.ZipArchive a = new System.IO.Compression.ZipArchive(new MemoryStream(zip), System.IO.Compression.ZipArchiveMode.Read))
            {
                System.IO.Compression.ZipArchiveEntry e = a.GetEntry("MANIFEST.txt");
                if (e == null) throw new InvalidDataException("the embedded program files have no MANIFEST.txt");
                using (StreamReader r = new StreamReader(e.Open(), Encoding.UTF8))
                {
                    string line;
                    while ((line = r.ReadLine()) != null)
                    {
                        if (line.StartsWith("the-line ") || line.Trim().Length == 0) continue;
                        int sp = line.IndexOf(' ');
                        if (sp != 64) throw new InvalidDataException("bad manifest line: " + line);
                        string rel = line.Substring(sp + 1);
                        if (!SafeRel(rel)) throw new InvalidDataException("unsafe path in the manifest: " + rel);
                        list.Add(new KeyValuePair<string, string>(rel, line.Substring(0, sp)));
                    }
                }
            }
            if (list.Count == 0) throw new InvalidDataException("the embedded manifest lists no files");
            return list;
        }

        static bool SafeRel(string rel)
        {
            if (rel.Length == 0 || rel.StartsWith("/") || rel.StartsWith("\\") || rel.IndexOf(':') >= 0) return false;
            foreach (string part in rel.Split('/', '\\')) if (part == ".." || part == "." || part.Length == 0) return false;
            return true;
        }

        public static string Sha256(string path)
        {
            using (SHA256 sha = SHA256.Create())
            using (FileStream fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite))
            {
                byte[] h = sha.ComputeHash(fs);
                StringBuilder sb = new StringBuilder();
                foreach (byte b in h) sb.Append(b.ToString("x2"));
                return sb.ToString();
            }
        }

        // null when every manifest file is in the folder with the same SHA-256, else what differs.
        public static string Differs(string dir, List<KeyValuePair<string, string>> manifest)
        {
            if (!Directory.Exists(dir)) return "is missing";
            foreach (KeyValuePair<string, string> f in manifest)
            {
                string p = Path.Combine(dir, f.Key.Replace('/', '\\'));
                if (!File.Exists(p)) return "lacks " + f.Key;
                if (Sha256(p) != f.Value) return "has a different " + f.Key;
            }
            return null;
        }

        // The check the self-test uses on an existing program folder against this exe's manifest.
        public static string VerifyAgainstEmbedded(string dir, out int count)
        {
            count = 0;
            byte[] zip = EmbeddedZip();
            if (zip == null) return "no embedded program files";
            List<KeyValuePair<string, string>> m = ReadManifest(zip);
            count = m.Count;
            return Differs(dir, m);
        }

        static bool Extract(byte[] zip, List<KeyValuePair<string, string>> manifest, string target, string root, List<string> notes)
        {
            string tmp = Path.Combine(root, Path.GetFileName(target) + ".partial-" + Guid.NewGuid().ToString("N").Substring(0, 8));
            Directory.CreateDirectory(tmp);
            try
            {
                using (System.IO.Compression.ZipArchive a = new System.IO.Compression.ZipArchive(new MemoryStream(zip), System.IO.Compression.ZipArchiveMode.Read))
                {
                    foreach (KeyValuePair<string, string> f in manifest)
                    {
                        System.IO.Compression.ZipArchiveEntry e = a.GetEntry(f.Key);
                        if (e == null) throw new InvalidDataException("the embedded zip lacks " + f.Key);
                        string p = Path.Combine(tmp, f.Key.Replace('/', '\\'));
                        Directory.CreateDirectory(Path.GetDirectoryName(p));
                        using (Stream src = e.Open())
                        using (FileStream dst = new FileStream(p, FileMode.CreateNew, FileAccess.Write))
                        {
                            src.CopyTo(dst);
                        }
                    }
                    System.IO.Compression.ZipArchiveEntry me = a.GetEntry("MANIFEST.txt");
                    using (Stream src = me.Open())
                    using (FileStream dst = new FileStream(Path.Combine(tmp, "MANIFEST.txt"), FileMode.CreateNew, FileAccess.Write))
                    {
                        src.CopyTo(dst);
                    }
                }
                string bad = Differs(tmp, manifest);
                if (bad != null) throw new InvalidDataException("the extracted folder " + bad);
                string old = null;
                if (Directory.Exists(target))
                {
                    old = Path.Combine(root, Path.GetFileName(target) + ".old-" + Guid.NewGuid().ToString("N").Substring(0, 8));
                    try
                    {
                        Directory.Move(target, old);
                    }
                    catch (Exception ex)
                    {
                        // A running server has it as its working folder: it stays as it is, and is used as it is.
                        notes.Add("the program folder is in use and was NOT replaced (" + ex.Message + "); it is used as it is");
                        return false;
                    }
                }
                try
                {
                    Directory.Move(tmp, target);
                }
                catch (Exception)
                {
                    if (old != null && !Directory.Exists(target)) Directory.Move(old, target);   // put the old one back
                    if (Differs(target, manifest) == null) { notes.Add("another start extracted the same files first"); return false; }
                    throw;
                }
                tmp = null;
                notes.Add("extracted into " + target + " (temp folder, then one rename)");
                if (old != null)
                {
                    try { Directory.Delete(old, true); } catch (Exception ex) { notes.Add("the replaced folder " + old + " could not be removed: " + ex.Message); }
                }
                return true;
            }
            finally
            {
                if (tmp != null)
                {
                    try { Directory.Delete(tmp, true); } catch (Exception) { }
                }
            }
        }

        public string InstalledExe { get { return Installed ? Path.Combine(InstallRoot, "The Line.exe") : null; } }

        // First run of the installed layout from somewhere else (e.g. Downloads): copy this exe to <install root>\The Line.exe
        // when it is missing or differs. Returns true when this exe is not the installed copy (the caller then makes the
        // Start menu shortcut, unless told not to).
        public bool CopySelf(string exePath)
        {
            if (!Installed) return false;
            string target = InstalledExe;
            if (string.Equals(Path.GetFullPath(exePath), Path.GetFullPath(target), StringComparison.OrdinalIgnoreCase))
            {
                Notes.Add("running from the installed copy " + target);
                return false;
            }
            try
            {
                if (File.Exists(target) && Sha256(target) == Sha256(exePath))
                {
                    Notes.Add("the installed copy " + target + " is this same exe: not copied");
                    return true;
                }
                string tmp = target + ".new-" + Guid.NewGuid().ToString("N").Substring(0, 8);
                File.Copy(exePath, tmp, false);
                if (File.Exists(target)) File.Replace(tmp, target, null);
                else File.Move(tmp, target);
                Notes.Add("copied this exe to " + target);
            }
            catch (Exception ex)
            {
                Notes.Add("this exe could not be copied to " + target + " (" + ex.Message + "); it keeps running from " + exePath);
            }
            return true;
        }

        // A .lnk through the Windows Script Host (late-bound COM, ships with Windows). Throws on failure.
        public static void MakeShortcut(string lnkPath, string target, string workDir)
        {
            Type t = Type.GetTypeFromProgID("WScript.Shell");
            if (t == null) throw new InvalidOperationException("WScript.Shell is not available");
            object shell = Activator.CreateInstance(t);
            object lnk = null;
            try
            {
                Directory.CreateDirectory(Path.GetDirectoryName(lnkPath));
                lnk = t.InvokeMember("CreateShortcut", System.Reflection.BindingFlags.InvokeMethod, null, shell, new object[] { lnkPath });
                Type lt = lnk.GetType();
                lt.InvokeMember("TargetPath", System.Reflection.BindingFlags.SetProperty, null, lnk, new object[] { target });
                lt.InvokeMember("WorkingDirectory", System.Reflection.BindingFlags.SetProperty, null, lnk, new object[] { workDir });
                lt.InvokeMember("Description", System.Reflection.BindingFlags.SetProperty, null, lnk, new object[] { "The Line" });
                lt.InvokeMember("IconLocation", System.Reflection.BindingFlags.SetProperty, null, lnk, new object[] { target + ",0" });
                lt.InvokeMember("Save", System.Reflection.BindingFlags.InvokeMethod, null, lnk, null);
            }
            finally
            {
                if (lnk != null) Marshal.FinalReleaseComObject(lnk);
                Marshal.FinalReleaseComObject(shell);
            }
        }

        public static string ShortcutTarget(string lnkPath)
        {
            Type t = Type.GetTypeFromProgID("WScript.Shell");
            object shell = Activator.CreateInstance(t);
            object lnk = null;
            try
            {
                lnk = t.InvokeMember("CreateShortcut", System.Reflection.BindingFlags.InvokeMethod, null, shell, new object[] { lnkPath });
                return (string)lnk.GetType().InvokeMember("TargetPath", System.Reflection.BindingFlags.GetProperty, null, lnk, null);
            }
            finally
            {
                if (lnk != null) Marshal.FinalReleaseComObject(lnk);
                Marshal.FinalReleaseComObject(shell);
            }
        }

        public static string RealStartMenuShortcut()
        {
            return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), "The Line.lnk");
        }
    }

    // ------------------------------------------------------------------ start screen

    // The painting of the start window, in one method that needs no window: the form below calls it, and --selftest
    // renders it into bitmaps. progress 0..1 draws the lime line; status is the one line of truth under it.
    static class SplashArt
    {
        public const int W = 440, H = 250, Radius = 16;
        public static readonly Color Bg = Color.FromArgb(0x0A, 0x0A, 0x0A);
        public static readonly Color Edge = Color.FromArgb(0x26, 0x26, 0x26);
        public static readonly Color Text = Color.FromArgb(0xF5, 0xF1, 0xE8);
        public static readonly Color Muted = Color.FromArgb(0xA3, 0xA0, 0x9A);
        public static readonly Color Lime = Color.FromArgb(0xC8, 0xFF, 0x00);

        public static GraphicsPath Rounded(RectangleF r, float radius)
        {
            float d = radius * 2;
            GraphicsPath p = new GraphicsPath();
            p.AddArc(r.X, r.Y, d, d, 180, 90);
            p.AddArc(r.Right - d, r.Y, d, d, 270, 90);
            p.AddArc(r.Right - d, r.Bottom - d, d, d, 0, 90);
            p.AddArc(r.X, r.Bottom - d, d, d, 90, 90);
            p.CloseFigure();
            return p;
        }

        static float Ascent(Font f)
        {
            FontFamily fam = f.FontFamily;
            return f.Size * fam.GetCellAscent(f.Style) / fam.GetEmHeight(f.Style);
        }

        public static void Paint(Graphics g, Size size, float progress, string status)
        {
            if (progress < 0) progress = 0;
            if (progress > 1) progress = 1;
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = TextRenderingHint.AntiAliasGridFit;
            g.Clear(Bg);
            using (GraphicsPath border = Rounded(new RectangleF(0.5f, 0.5f, size.Width - 1, size.Height - 1), Radius))
            using (Pen pen = new Pen(Edge, 1f))
            {
                g.DrawPath(pen, border);
            }

            // Wordmark: "The" (Segoe UI Semibold, for Archivo) + "Line" (Georgia italic, for Instrument Serif), one baseline.
            float baseline = size.Height * 0.46f;
            using (Font fThe = new Font("Segoe UI Semibold", 40f, FontStyle.Regular, GraphicsUnit.Pixel))
            using (Font fLine = new Font("Georgia", 44f, FontStyle.Italic, GraphicsUnit.Pixel))
            using (StringFormat sf = (StringFormat)StringFormat.GenericTypographic.Clone())
            using (SolidBrush text = new SolidBrush(Text))
            {
                sf.FormatFlags |= StringFormatFlags.MeasureTrailingSpaces;
                float wThe = g.MeasureString("The", fThe, 1000, sf).Width;
                float wLine = g.MeasureString("Line", fLine, 1000, sf).Width;
                float gap = 11f;
                float x = (size.Width - (wThe + gap + wLine)) / 2f;
                g.DrawString("The", fThe, text, x, baseline - Ascent(fThe), sf);
                g.DrawString("Line", fLine, text, x + wThe + gap, baseline - Ascent(fLine), sf);
            }

            // The lime line draws itself over a quiet track (ease-out).
            float lineW = 220f, lineX = (size.Width - lineW) / 2f, lineY = baseline + 26f;
            float eased = 1f - (1f - progress) * (1f - progress) * (1f - progress);
            using (SolidBrush track = new SolidBrush(Edge))
            {
                g.FillRectangle(track, lineX, lineY, lineW, 2f);
            }
            if (eased > 0.002f)
            {
                using (SolidBrush lime = new SolidBrush(Lime))
                {
                    g.FillRectangle(lime, lineX, lineY, lineW * eased, 2f);
                }
            }

            using (Font fStat = new Font("Consolas", 12f, FontStyle.Regular, GraphicsUnit.Pixel))
            using (SolidBrush muted = new SolidBrush(Muted))
            using (StringFormat c = new StringFormat())
            {
                c.Alignment = StringAlignment.Center;
                g.DrawString(status ?? "", fStat, muted, new RectangleF(0, lineY + 18f, size.Width, 20f), c);
            }
        }
    }

    // A small borderless start window: no taskbar button, shown without taking focus, not always on top. It fades in,
    // draws the line, stays until Finish() (the Edge window was started) and at least MinMs, then fades out and is
    // disposed. Its timer runs only while it is visible.
    class Splash : Form
    {
        const int MinMs = 700, FadeInMs = 180, FadeOutMs = 240, DrawMs = 650;
        readonly System.Windows.Forms.Timer timer = new System.Windows.Forms.Timer();
        readonly Stopwatch clock = new Stopwatch();
        string status;
        bool finishing;
        long fadeOutFrom = -1;
        float lastProgress = -1;

        public Splash(string status)
        {
            this.status = status;
            FormBorderStyle = FormBorderStyle.None;
            ShowInTaskbar = false;
            TopMost = false;
            StartPosition = FormStartPosition.Manual;
            int w = Dpi.Px(SplashArt.W), h = Dpi.Px(SplashArt.H);   // drawn at the display scale (see Dpi)
            ClientSize = new Size(w, h);
            Rectangle wa = Screen.PrimaryScreen.WorkingArea;
            Location = new Point(wa.X + (wa.Width - w) / 2, wa.Y + (wa.Height - h) / 2);
            BackColor = SplashArt.Bg;
            Text = "The Line";
            Opacity = 0;
            SetStyle(ControlStyles.OptimizedDoubleBuffer | ControlStyles.AllPaintingInWmPaint | ControlStyles.UserPaint, true);
            using (GraphicsPath p = SplashArt.Rounded(new RectangleF(0, 0, w, h), SplashArt.Radius * Dpi.Scale))
            {
                Region = new Region(p);
            }
            timer.Interval = 16;
            timer.Tick += delegate { Tick(); };
        }

        protected override bool ShowWithoutActivation { get { return true; } }

        protected override CreateParams CreateParams
        {
            get
            {
                CreateParams cp = base.CreateParams;
                cp.ExStyle |= 0x08000000 | 0x00000080;   // WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW: no focus, no Alt+Tab entry
                return cp;
            }
        }

        protected override void OnShown(EventArgs e)
        {
            base.OnShown(e);
            clock.Start();
            timer.Start();
        }

        public void SetStatus(string text)
        {
            if (IsDisposed || text == status) return;
            status = text;
            Refresh();   // painted now: the caller may block the UI thread next (starting Edge)
        }

        public void Finish()
        {
            if (IsDisposed) return;
            finishing = true;
            if (!clock.IsRunning) { CloseNow(); return; }   // never shown
        }

        public void CloseNow()
        {
            timer.Stop();
            if (!IsDisposed) { Close(); Dispose(); }
        }

        void Tick()
        {
            long ms = clock.ElapsedMilliseconds;
            if (fadeOutFrom < 0)
            {
                Opacity = Math.Min(1.0, ms / (double)FadeInMs);
                if (finishing && ms >= MinMs) fadeOutFrom = ms;
            }
            else
            {
                double o = 1.0 - (ms - fadeOutFrom) / (double)FadeOutMs;
                if (o <= 0) { CloseNow(); return; }
                Opacity = o;
            }
            float p = Math.Min(1f, ms / (float)DrawMs);
            if (p != lastProgress) { lastProgress = p; Invalidate(); }   // nothing to repaint once the line is drawn
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            e.Graphics.ScaleTransform(Dpi.Scale, Dpi.Scale);
            SplashArt.Paint(e.Graphics, new Size(SplashArt.W, SplashArt.H), Math.Max(0f, lastProgress), status);
        }

        protected override void OnPaintBackground(PaintEventArgs e) { }

        protected override void Dispose(bool disposing)
        {
            if (disposing) { timer.Stop(); timer.Dispose(); }
            base.Dispose(disposing);
        }
    }

    // ------------------------------------------------------------------ display scaling
    //
    // Up to 0.15.0 round 1 the exe had no manifest and never declared itself DPI aware, so at 125 % / 150 % Windows
    // stretched its bitmaps (a blurry button and start window) and gave it virtualised coordinates. Now it is system DPI
    // aware (SetProcessDPIAware before any window) and draws everything at Scale = the screen's DPI / 96: the sizes in the
    // code stay in 96-DPI units and are multiplied at the window and the bitmap. Per-monitor scaling is not done: on a
    // monitor with another scale Windows stretches the button, as it did for every monitor before.
    static class Dpi
    {
        [DllImport("user32.dll")]
        static extern bool SetProcessDPIAware();

        public static float Scale = 1f;
        public static bool Aware;

        public static void Init()
        {
            try { Aware = SetProcessDPIAware(); } catch (Exception) { Aware = false; }
            try
            {
                using (Graphics g = Graphics.FromHwnd(IntPtr.Zero)) Scale = Math.Max(1f, g.DpiX / 96f);
            }
            catch (Exception) { Scale = 1f; }
        }

        public static int Px(float units) { return (int)Math.Round(units * Scale); }
    }

    // Windows' own reduced motion: Settings > Accessibility > Visual effects > Animation effects (SPI_GETCLIENTAREAANIMATION).
    // Off there = the dial's piece stands still in the middle of the arc and no pulse plays, as with the Motion switch off.
    static class Motion
    {
        [DllImport("user32.dll")]
        static extern bool SystemParametersInfo(uint action, uint param, ref bool value, uint winIni);

        public static bool SystemAllows()
        {
            bool on = true;
            try { if (!SystemParametersInfo(0x1042, 0, ref on, 0)) on = true; } catch (Exception) { on = true; }
            return on;
        }
    }

    // ------------------------------------------------------------------ the desktop button and its menu (0.15.0)
    //
    // A small round button that stays on top of the desktop, drawn by us, and a small menu it opens. The button never
    // takes focus (WS_EX_NOACTIVATE + WM_MOUSEACTIVATE answered with MA_NOACTIVATE + ShowWithoutActivation) and hides
    // itself while a full-screen app is in front. Everything it shows comes from GET /api/peek (every 3 s): no number
    // in it is invented.

    enum RingKind { Idle, Working, Problem, Unavailable, Mic }

    class RingModel
    {
        public RingKind Kind;
        public int NewCount;        // idle: AI messages newer than the last time the full window was opened
        public int Seconds;         // working: since this launcher first saw that member working
        public string Label = "";   // under the number on a dial of 96 px or more: ANSWERING, NEW, ...
        public string Line = "";    // the menu's state line, plain words
        public string Sub = "";
    }

    // One read of /api/peek. Settings fall back to the server's defaults when the answer lacks them.
    class PeekInfo
    {
        public bool Ok;
        public string Version = "", Machine = "", Newest;
        public readonly List<string[]> Members = new List<string[]>();   // id, name, state
        public bool VoiceOn;
        public int NewAi = -1;                                           // -1: not asked (no after=)
        public string NewestAiName = "", NewestAiText = "";
        public bool Notify, Motion = true, Presence = true;
        public bool HasPos;
        public int PosX, PosY;
        public bool RelayOn, RelayProblem;   // 1.1.3: peek's relay {on, problem}; never an address, key or token

        public static PeekInfo Failed() { return new PeekInfo(); }

        static string Str(Dictionary<string, object> d, string k)
        {
            object v;
            return d != null && d.TryGetValue(k, out v) && v != null ? Convert.ToString(v, System.Globalization.CultureInfo.InvariantCulture) : null;
        }

        static bool Bool(Dictionary<string, object> d, string k, bool dflt)
        {
            object v;
            return d != null && d.TryGetValue(k, out v) && v is bool ? (bool)v : dflt;
        }

        static Dictionary<string, object> Dict(Dictionary<string, object> d, string k)
        {
            object v;
            return d != null && d.TryGetValue(k, out v) ? v as Dictionary<string, object> : null;
        }

        public static PeekInfo Parse(string json)
        {
            PeekInfo p = new PeekInfo();
            Dictionary<string, object> d;
            try { d = new JavaScriptSerializer().DeserializeObject(json ?? "") as Dictionary<string, object>; }
            catch (Exception) { return p; }
            if (d == null || Str(d, "version") == null) return p;
            p.Ok = true;
            p.Version = Str(d, "version");
            p.Machine = Str(d, "machine") ?? "";
            p.Newest = Str(d, "newest");
            object members;
            if (d.TryGetValue("members", out members) && members is object[])
            {
                foreach (object o in (object[])members)
                {
                    Dictionary<string, object> m = o as Dictionary<string, object>;
                    if (m == null) continue;
                    p.Members.Add(new string[] { Str(m, "id") ?? "", Str(m, "name") ?? Str(m, "id") ?? "", Str(m, "state") ?? "unknown" });
                }
            }
            p.VoiceOn = Bool(Dict(d, "voice"), "on", false);
            object n;
            if (d.TryGetValue("new_ai_after", out n) && n is int) p.NewAi = (int)n;
            Dictionary<string, object> ai = Dict(d, "newest_ai");
            if (ai != null)
            {
                p.NewestAiName = Str(ai, "name") ?? "";
                p.NewestAiText = (Str(ai, "text") ?? "").Replace("\r", " ").Replace("\n", " ");
            }
            Dictionary<string, object> s = Dict(d, "settings");
            p.Notify = Bool(s, "notify", false);
            p.Motion = Bool(s, "motion", true);
            p.Presence = Bool(s, "presence", true);
            Dictionary<string, object> rl = Dict(d, "relay");   // absent from a server before 1.1.3: off
            p.RelayOn = Bool(rl, "on", false);
            p.RelayProblem = Bool(rl, "problem", false);
            Dictionary<string, object> pos = Dict(s, "presence_pos");
            object x, y;
            if (pos != null && pos.TryGetValue("x", out x) && pos.TryGetValue("y", out y) && x is int && y is int)
            {
                p.HasPos = true;
                p.PosX = (int)x;
                p.PosY = (int)y;
            }
            return p;
        }
    }

    // The peek-to-ring mapping, the same order as the page: working, then MIC, then problem, then unavailable, then idle.
    static class RingMap
    {
        public static RingModel From(PeekInfo p, Dictionary<string, DateTime> workSince, DateTime now)
        {
            RingModel m = new RingModel();
            if (p == null || !p.Ok)
            {
                workSince.Clear();
                m.Kind = RingKind.Problem;   // full and red with "!", as on the page and the Mac notch
                m.Label = "OFFLINE";
                m.Line = "The Line is not answering";
                m.Sub = "Its server on this computer did not answer the last read.";
                return m;
            }
            List<string> working = new List<string>();
            HashSet<string> still = new HashSet<string>();
            string problem = null, unavailable = null;
            int secs = 0;
            foreach (string[] mem in p.Members)
            {
                if (mem[2] == "working")
                {
                    DateTime since;
                    if (!workSince.TryGetValue(mem[0], out since)) { since = now; workSince[mem[0]] = now; }
                    still.Add(mem[0]);
                    working.Add(mem[1]);
                    secs = Math.Max(secs, (int)Math.Max(0, Math.Floor((now - since).TotalSeconds)));
                }
                else if (mem[2] == "problem" && problem == null) problem = mem[1];
                else if (mem[2] == "unavailable" && unavailable == null) unavailable = mem[1];
            }
            foreach (string id in new List<string>(workSince.Keys)) if (!still.Contains(id)) workSince.Remove(id);
            if (working.Count > 0)
            {
                m.Kind = RingKind.Working;
                m.Seconds = secs;
                m.Label = "ANSWERING";
                m.Line = string.Join(", ", working.ToArray()) + (working.Count > 1 ? " are answering" : " is answering");
                m.Sub = "for " + Long(secs);
            }
            else if (p.VoiceOn)
            {
                m.Kind = RingKind.Mic;
                m.Label = "VOICE";
                m.Line = "Voice is on";
                m.Sub = "The microphone on this machine is open.";
            }
            else if (problem != null)
            {
                m.Kind = RingKind.Problem;
                m.Label = "PROBLEM";
                m.Line = problem + " has a problem";
                m.Sub = "Open The Line to read it.";
            }
            else if (unavailable != null)
            {
                m.Kind = RingKind.Unavailable;
                m.Label = "UNAVAILABLE";
                m.Line = unavailable + " is unavailable";
                m.Sub = "Open The Line to see why.";
            }
            else
            {
                m.Kind = RingKind.Idle;
                m.NewCount = Math.Max(0, p.NewAi);
                m.Label = m.NewCount > 0 ? "NEW" : "";
                m.Line = "Idle";
                m.Sub = m.NewCount > 0 ? m.NewCount + " new AI " + (m.NewCount == 1 ? "message" : "messages") + " since The Line was last opened."
                                       : "Nobody is answering right now.";
            }
            return m;
        }

        public static string Short(int s)
        {
            if (s < 60) return s + "s";
            if (s < 3600) return (s / 60) + "m";
            return (s / 3600) + "h";
        }

        public static string Long(int s)
        {
            if (s < 60) return s + (s == 1 ? " second" : " seconds");
            if (s < 3600) return (s / 60) + " min " + (s % 60) + " s";
            return (s / 3600) + " h " + ((s % 3600) / 60) + " min";
        }

        public static string Centre(RingModel m)
        {
            switch (m.Kind)
            {
                case RingKind.Working: return m.Seconds < 1000 ? m.Seconds.ToString() : (m.Seconds / 60) + "m";   // plain seconds, as on the Mac
                case RingKind.Mic: return "MIC";
                case RingKind.Problem: return "!";
                case RingKind.Idle: return m.NewCount > 0 ? (m.NewCount > 99 ? "99+" : m.NewCount.ToString()) : "";
                default: return "";
            }
        }
    }

    // The painting of the ring, the button and the menu: no window needed, so --selftest renders the same code to PNGs.
    static class RingArt
    {
        public static readonly Color Bg = Color.FromArgb(0x0A, 0x0A, 0x0A);
        public static readonly Color Surface = Color.FromArgb(0x12, 0x12, 0x12);
        public static readonly Color Line = Color.FromArgb(0x26, 0x26, 0x26);
        public static readonly Color Text = Color.FromArgb(0xF5, 0xF1, 0xE8);
        public static readonly Color Muted = Color.FromArgb(0xA3, 0xA0, 0x9A);
        public static readonly Color Lime = Color.FromArgb(0xC8, 0xFF, 0x00);
        public static readonly Color Red = Color.FromArgb(0xFF, 0x4F, 0x36);
        public static readonly Color Amber = Color.FromArgb(0xFF, 0xB0, 0x20);
        static Color A(Color c, int alpha) { return Color.FromArgb(Math.Max(0, Math.Min(255, alpha)), c); }

        // Archivo and JetBrains Mono when this computer has them (the page loads them from Google Fonts; Windows does not
        // ship them), else Segoe UI Semibold and Consolas.
        static string monoFamily, sansFamily;
        public static string MonoFamily { get { if (monoFamily == null) Pick(); return monoFamily; } }
        public static string SansFamily { get { if (sansFamily == null) Pick(); return sansFamily; } }
        static void Pick()
        {
            monoFamily = "Consolas";
            sansFamily = "Segoe UI Semibold";
            try
            {
                using (InstalledFontCollection fc = new InstalledFontCollection())
                {
                    foreach (FontFamily f in fc.Families)
                    {
                        if (f.Name == "JetBrains Mono") monoFamily = f.Name;
                        if (f.Name == "Archivo SemiBold") sansFamily = f.Name;
                        else if (f.Name == "Archivo" && sansFamily != "Archivo SemiBold") sansFamily = f.Name;
                    }
                }
            }
            catch (Exception) { }
        }

        // The dial, the same drawing as the page and the Mac notch. In a 320 box: centre 160,
        // radius 112, from 135 degrees through 270 (GDI+ angles run clockwise from the x axis like SVG's), so the gap is
        // at the bottom; round caps; stroke = max(10/320 of the size, 2.5 px); a faint cream track; the fill runs from
        // cream at 55 % (bottom left) to lime (top right) with a glow. Nothing is a percentage: while an AI answers a lime
        // piece 22 % of the arc long travels the track (phase 0..1 is one lap of 1.6 s; 0.5 = it stands in the middle, for
        // Motion off); new AI messages = full with the count; problem / not answering = full red "!"; unavailable = full
        // amber; Voice on = "MIC"; idle = the track alone. Ticks and the label only at 96 px or more.
        public const float A0 = 135f, Sweep = 270f, Piece = 0.22f;

        public static void PaintDial(Graphics g, RectangleF box, RingModel m, float phase, float pulse)
        {
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = TextRenderingHint.AntiAliasGridFit;
            float size = Math.Min(box.Width, box.Height), k = size / 320f;
            PointF c = new PointF(box.X + box.Width / 2f, box.Y + box.Height / 2f);
            bool big = size >= 96f;
            float sw = Math.Max(10f * k, 2.5f), r = 112f * k;
            RectangleF ring = new RectangleF(c.X - r, c.Y - r, 2 * r, 2 * r);

            if (big)
            {   // ticks every 5 of 100 along the sweep, majors every 25
                for (int s = 0; s <= 100; s += 5)
                {
                    bool major = s % 25 == 0;
                    double a = (A0 + Sweep * s / 100f) * Math.PI / 180.0;
                    float r0 = (major ? 119f : 121f) * k, r1 = 125f * k;
                    using (Pen tp = new Pen(A(Text, major ? 82 : 36), major ? 1.5f : 1f))
                        g.DrawLine(tp, c.X + (float)Math.Cos(a) * r0, c.Y + (float)Math.Sin(a) * r0, c.X + (float)Math.Cos(a) * r1, c.Y + (float)Math.Sin(a) * r1);
                }
            }
            float ri = 104f * k;
            using (SolidBrush disc = new SolidBrush(A(Color.Black, 89))) g.FillEllipse(disc, c.X - ri, c.Y - ri, 2 * ri, 2 * ri);
            using (Pen hair = new Pen(A(Text, 20), 1f)) g.DrawEllipse(hair, c.X - ri, c.Y - ri, 2 * ri, 2 * ri);
            using (Pen track = RoundPen(new SolidBrush(A(Text, 20)), sw)) g.DrawArc(track, ring, A0, Sweep);

            switch (m.Kind)
            {
                case RingKind.Working:
                {
                    float start = phase * (1f + Piece) - Piece, a = Math.Max(0f, start), z = Math.Min(1f, start + Piece);
                    if (z > a + 0.001f) Arc(g, ring, a, z, delegate(int alpha) { return new SolidBrush(A(Lime, alpha)); }, sw, k);
                    break;
                }
                case RingKind.Problem:
                    Arc(g, ring, 0, 1, delegate(int alpha) { return new SolidBrush(A(Red, alpha)); }, sw, k);
                    break;
                case RingKind.Unavailable:
                    Arc(g, ring, 0, 1, delegate(int alpha) { return new SolidBrush(A(Amber, alpha)); }, sw, k);
                    break;
                case RingKind.Idle:
                    if (m.NewCount > 0)
                        Arc(g, ring, 0, 1, delegate(int alpha)
                        {   // bottom left to top right, as the page's gradient (x1 0, y1 1, x2 1, y2 0 of the arc's box)
                            return new LinearGradientBrush(new PointF(ring.Left - 1, ring.Bottom + 1), new PointF(ring.Right + 1, ring.Top - 1),
                                                           A(Text, alpha * 140 / 255), A(Lime, alpha));
                        }, sw, k);
                    break;
            }

            if (pulse >= 0f && pulse < 1f)
            {   // once, when the count of new AI messages goes up: scale 0.92 to 1.22, opacity 0.9 to 0, 1.1 s
                float e = 1f - (1f - pulse) * (1f - pulse) * (1f - pulse);
                float pr = 124f * k * (0.92f + 0.30f * e);
                using (Pen pp = new Pen(A(Lime, (int)(0.9f * (1f - e) * 255)), 2f)) g.DrawEllipse(pp, c.X - pr, c.Y - pr, 2 * pr, 2 * pr);
            }

            string centre = RingMap.Centre(m);
            if (centre.Length == 0) return;
            Color numC = m.Kind == RingKind.Problem ? Red : m.Kind == RingKind.Unavailable ? Amber
                       : m.Kind == RingKind.Mic || (m.Kind == RingKind.Idle && m.NewCount > 0) ? Lime : Text;
            float numPx = big ? size * 50f / 320f : size * 0.25f;   // 50/320 of the box; at 44 px that would be 6.9 px, so 11
            using (Font fn = new Font(MonoFamily, numPx, FontStyle.Bold, GraphicsUnit.Pixel))
            using (Font fl = new Font(SansFamily, Math.Max(8f, 9.5f * size / 256f), FontStyle.Regular, GraphicsUnit.Pixel))   // 9.5 px at 256; never under 8 px (4.2 px at 112 cannot be read)
            using (StringFormat sf = (StringFormat)StringFormat.GenericTypographic.Clone())
            using (SolidBrush nb = new SolidBrush(numC))
            {
                sf.FormatFlags |= StringFormatFlags.MeasureTrailingSpaces;
                float spacing = -0.04f * numPx;
                float nw = Spaced(g, centre, fn, numC, 0, 0, spacing, true);
                float nh = numPx * 0.74f;   // cap height, about
                string label = big ? m.Label : "";
                float lh = label.Length > 0 ? fl.Size * 0.74f : 0f, gap = label.Length > 0 ? numPx * 0.22f : 0f;
                float top = c.Y - (nh + gap + lh) / 2f + (big ? 3f * k : 0f);
                float asc = numPx * fn.FontFamily.GetCellAscent(fn.Style) / fn.FontFamily.GetEmHeight(fn.Style);
                Spaced(g, centre, fn, numC, c.X - nw / 2f, top + nh - asc, spacing, false);
                if (label.Length > 0)
                {
                    float ls = 0.2f * fl.Size;
                    float lw = Spaced(g, label, fl, Muted, 0, 0, ls, true);
                    float lasc = fl.Size * fl.FontFamily.GetCellAscent(fl.Style) / fl.FontFamily.GetEmHeight(fl.Style);
                    Spaced(g, label, fl, Muted, c.X - lw / 2f, top + nh + gap + lh - lasc, ls, false);
                }
            }
        }

        static Pen RoundPen(Brush b, float width)
        {
            Pen p = new Pen(b, width);
            p.StartCap = p.EndCap = LineCap.Round;
            b.Dispose();   // the pen keeps its own copy
            return p;
        }

        delegate Brush BrushAt(int alpha);

        // f0..f1 of the sweep, with a glow underneath: a few wider strokes of low alpha (SVG's blur of stdDeviation 4).
        static void Arc(Graphics g, RectangleF ring, float f0, float f1, BrushAt brush, float sw, float k)
        {
            float start = A0 + Sweep * f0, sweep = Sweep * (f1 - f0);
            float spread = Math.Max(2.5f, 8f * k);
            float[] extra = { spread * 2.0f, spread * 1.2f, spread * 0.55f };
            int[] alpha = { 14, 26, 46 };
            for (int i = 0; i < 3; i++)
                using (Pen gp = RoundPen(brush(alpha[i]), sw + extra[i])) g.DrawArc(gp, ring, start, sweep);
            using (Pen p = RoundPen(brush(255), sw)) g.DrawArc(p, ring, start, sweep);
        }

        // The button: a black glass disc of 44 px with a lime hairline, the dial in it (gauge + number only at this size).
        public const int Disc = 44, Pad = 6, ButtonSize = Disc + 2 * Pad;

        public static void PaintButton(Graphics g, RingModel m, float phase, float pulse)
        {
            g.Clear(Color.Transparent);
            PaintButtonNoClear(g, m, phase, pulse);
        }

        // The same onto a canvas that already has something on it (the self-test's contact sheet).
        public static void PaintButtonNoClear(Graphics g, RingModel m, float phase, float pulse)
        {
            g.SmoothingMode = SmoothingMode.AntiAlias;
            RectangleF disc = new RectangleF(Pad, Pad, Disc, Disc);
            using (SolidBrush b = new SolidBrush(A(Bg, 238))) g.FillEllipse(b, disc);
            using (Pen hair = new Pen(A(Lime, 70), 1f)) g.DrawEllipse(hair, disc.X + 0.5f, disc.Y + 0.5f, disc.Width - 1, disc.Height - 1);
            PaintDial(g, disc, m, phase, pulse);
        }

        // ---- text helpers (letter-spaced mono labels, as on the page)
        public static float Spaced(Graphics g, string text, Font f, Color c, float x, float y, float spacing, bool measureOnly)
        {
            float w = 0;
            using (SolidBrush b = new SolidBrush(c))
            using (StringFormat sf = (StringFormat)StringFormat.GenericTypographic.Clone())
            {
                sf.FormatFlags |= StringFormatFlags.MeasureTrailingSpaces;
                foreach (char ch in text)
                {
                    string s = ch.ToString();
                    if (!measureOnly) g.DrawString(s, f, b, x + w, y, sf);
                    w += g.MeasureString(s, f, 100, sf).Width + spacing;
                }
            }
            return Math.Max(0, w - spacing);
        }

        public static GraphicsPath Rounded(RectangleF r, float radius) { return SplashArt.Rounded(r, radius); }
    }

    // What the menu shows besides the ring.
    class MenuData
    {
        public string Version = "", Machine = "", NewestName = "", NewestText = "";
        public bool Notify, Motion = true;
        public bool RelayOn, RelayProblem;   // the live relay: SYNC LIVE in lime, SYNC ERROR in red (as on the Mac notch)
        public string Hover = "";   // "open", "notify", "motion", "settings" or ""
    }

    // The menu's layout: one place for the painting and the hit test.
    static class MenuArt
    {
        public const int W = 320, H = 500, M = 16;   // M: the transparent margin for the glow around the panel
        public const int Total = W + 2 * M, TotalH = H + 2 * M;
        public static readonly Rectangle Open = new Rectangle(M + 16, M + 270, W - 32, 38);
        public static readonly Rectangle NotifyRow = new Rectangle(M + 16, M + 320, W - 32, 38);
        public static readonly Rectangle MotionRow = new Rectangle(M + 16, M + 358, W - 32, 38);
        public static readonly Rectangle SettingsRow = new Rectangle(M + 16, M + 428, W - 32, 38);

        public static string Hit(Point p)
        {
            if (Open.Contains(p)) return "open";
            if (NotifyRow.Contains(p)) return "notify";
            if (MotionRow.Contains(p)) return "motion";
            if (SettingsRow.Contains(p)) return "settings";
            return "";
        }

        public static void Paint(Graphics g, MenuData d, RingModel m, float phase, float pulse)
        {
            g.Clear(Color.Transparent);
            PaintNoClear(g, d, m, phase, pulse);
        }

        public static void PaintNoClear(Graphics g, MenuData d, RingModel m, float phase, float pulse)
        {
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = TextRenderingHint.AntiAliasGridFit;
            RectangleF panel = new RectangleF(M, M, W, H);
            // soft lime glow and a dark shadow around the black glass
            for (int i = 0; i < 6; i++)
            {
                float grow = 1 + i * 2.4f;
                using (GraphicsPath gp = SplashArt.Rounded(new RectangleF(panel.X - grow, panel.Y - grow, panel.Width + 2 * grow, panel.Height + 2 * grow), 16 + grow))
                using (Pen p = new Pen(Color.FromArgb(i < 2 ? 16 : 30 - i * 4, i < 2 ? RingArt.Lime : Color.Black), 2.4f))
                    g.DrawPath(p, gp);
            }
            using (GraphicsPath gp = SplashArt.Rounded(panel, 16))
            {
                using (SolidBrush b = new SolidBrush(Color.FromArgb(246, 0x10, 0x10, 0x10))) g.FillPath(b, gp);
                using (Pen p = new Pen(Color.FromArgb(52, RingArt.Lime), 1f)) g.DrawPath(p, gp);
            }
            float x0 = M + 16, inner = W - 32;
            using (Font mono = new Font("Consolas", 10f, FontStyle.Bold, GraphicsUnit.Pixel))
            using (Font monoR = new Font("Consolas", 10f, FontStyle.Regular, GraphicsUnit.Pixel))
            using (Font monoS = new Font("Consolas", 11f, FontStyle.Regular, GraphicsUnit.Pixel))
            using (Font head = new Font("Segoe UI Semibold", 14f, FontStyle.Regular, GraphicsUnit.Pixel))
            using (Font body = new Font("Segoe UI", 12.5f, FontStyle.Regular, GraphicsUnit.Pixel))
            using (Font name = new Font("Segoe UI Semibold", 12.5f, FontStyle.Regular, GraphicsUnit.Pixel))
            using (Font row = new Font("Segoe UI Semibold", 13.5f, FontStyle.Regular, GraphicsUnit.Pixel))
            using (Font serif = new Font("Georgia", 15f, FontStyle.Italic, GraphicsUnit.Pixel))
            using (SolidBrush text = new SolidBrush(RingArt.Text))
            using (SolidBrush muted = new SolidBrush(RingArt.Muted))
            using (SolidBrush lime = new SolidBrush(RingArt.Lime))
            using (StringFormat wrap = new StringFormat())
            {
                wrap.Trimming = StringTrimming.EllipsisWord;
                // header: THE Line (one serif accent) and version + machine
                float hx = x0;
                hx += RingArt.Spaced(g, "THE", mono, RingArt.Text, hx, M + 17, 1.6f, false) + 5;
                g.DrawString("Line", serif, lime, hx, M + 12);
                string right = ("v" + d.Version + " · " + d.Machine).ToUpperInvariant();
                string sync = d.RelayOn ? (d.RelayProblem ? " · SYNC ERROR" : " · SYNC LIVE") : "";
                float syncW = sync.Length > 0 ? RingArt.Spaced(g, sync, monoR, RingArt.Muted, 0, 0, 1.2f, true) : 0;
                float rw = RingArt.Spaced(g, right, monoR, RingArt.Muted, 0, 0, 1.2f, true);
                if (syncW > 0 && M + W - 16 - rw - syncW < hx + 60)   // a long machine name: keep the sync state, drop the name
                {
                    right = ("v" + d.Version).ToUpperInvariant();
                    rw = RingArt.Spaced(g, right, monoR, RingArt.Muted, 0, 0, 1.2f, true);
                }
                float rx = M + W - 16 - rw - syncW;
                RingArt.Spaced(g, right, monoR, RingArt.Muted, rx, M + 17, 1.2f, false);
                if (syncW > 0) RingArt.Spaced(g, sync, monoR, d.RelayProblem ? RingArt.Red : RingArt.Lime, rx + rw, M + 17, 1.2f, false);

                // the state: the dial at 112 px (ticks and label show from 96 px) and one plain line
                RectangleF box = new RectangleF(x0, M + 42, inner, 140);
                using (GraphicsPath bp = SplashArt.Rounded(box, 10))
                {
                    using (SolidBrush b = new SolidBrush(Color.FromArgb(120, 0, 0, 0))) g.FillPath(b, bp);
                    using (Pen p = new Pen(RingArt.Line, 1f)) g.DrawPath(p, bp);
                }
                RingArt.PaintDial(g, new RectangleF(x0 + 12, M + 42 + 14, 112, 112), m, phase, pulse);
                float tx = x0 + 12 + 112 + 14, tw = M + W - 16 - 12 - tx;
                using (SolidBrush lineBrush = new SolidBrush(m.Kind == RingKind.Problem ? RingArt.Red : m.Kind == RingKind.Unavailable ? RingArt.Amber : RingArt.Text))
                    g.DrawString(m.Line, head, lineBrush, new RectangleF(tx, M + 42 + 30, tw, 56), wrap);
                g.DrawString(m.Sub, monoS, muted, new RectangleF(tx, M + 42 + 88, tw, 44), wrap);

                // the newest AI line, two lines at most
                RingArt.Spaced(g, "NEWEST AI LINE", monoR, RingArt.Muted, x0, M + 194, 1.4f, false);
                if (d.NewestName.Length > 0)
                {
                    g.DrawString(d.NewestName, name, lime, new RectangleF(x0, M + 208, inner, 18), wrap);
                    g.DrawString(d.NewestText, body, text, new RectangleF(x0, M + 226, inner, 34), wrap);
                }
                else g.DrawString("No AI message yet.", body, muted, new RectangleF(x0, M + 210, inner, 18), wrap);

                // Open The Line
                using (GraphicsPath op = SplashArt.Rounded(Open, 10))
                {
                    if (d.Hover == "open")
                        using (Pen gl = new Pen(Color.FromArgb(70, RingArt.Lime), 5f)) g.DrawPath(gl, op);
                    using (SolidBrush b = new SolidBrush(RingArt.Lime)) g.FillPath(b, op);
                }
                using (SolidBrush dark = new SolidBrush(RingArt.Bg))
                using (StringFormat c = new StringFormat())
                {
                    c.Alignment = StringAlignment.Center;
                    c.LineAlignment = StringAlignment.Center;
                    g.DrawString("Open The Line", row, dark, Open, c);
                }

                // quick settings: the same switches as the page, read and written through /api/settings
                foreach (Rectangle rr in new Rectangle[] { NotifyRow, MotionRow })
                {
                    bool hov = (rr == NotifyRow && d.Hover == "notify") || (rr == MotionRow && d.Hover == "motion");
                    if (hov) using (SolidBrush hb = new SolidBrush(Color.FromArgb(12, RingArt.Text))) g.FillRectangle(hb, rr);
                    using (Pen hp = new Pen(RingArt.Line, 1f)) g.DrawLine(hp, rr.Left, rr.Top, rr.Right, rr.Top);
                    bool on = rr == NotifyRow ? d.Notify : d.Motion;
                    g.DrawString(rr == NotifyRow ? "Notify me" : "Motion", row, text, rr.Left + 2, rr.Top + 10);
                    RingArtSwitch(g, rr.Right - 42, rr.Top + 8, on);
                }
                using (Pen hp = new Pen(RingArt.Line, 1f)) g.DrawLine(hp, MotionRow.Left, MotionRow.Bottom, MotionRow.Right, MotionRow.Bottom);
                g.DrawString("Pop-ups show from The Line's window.", monoR, muted, x0, M + 404);

                // Settings
                using (GraphicsPath sp = SplashArt.Rounded(SettingsRow, 10))
                using (Pen p = new Pen(d.Hover == "settings" ? RingArt.Lime : RingArt.Line, 1f))
                    g.DrawPath(p, sp);
                g.DrawString("Settings", row, d.Hover == "settings" ? lime : text, SettingsRow.Left + 12, SettingsRow.Top + 10);
                string sr = "OPENS THE WINDOW";
                float sw = RingArt.Spaced(g, sr, monoR, RingArt.Muted, 0, 0, 1.2f, true);
                RingArt.Spaced(g, sr, monoR, RingArt.Muted, SettingsRow.Right - 12 - sw, SettingsRow.Top + 14, 1.2f, false);

                string foot = "ESC OR A CLICK AWAY CLOSES";
                float fw = RingArt.Spaced(g, foot, monoR, RingArt.Muted, 0, 0, 1.4f, true);
                RingArt.Spaced(g, foot, monoR, Color.FromArgb(150, RingArt.Muted), M + (W - fw) / 2f, M + 478, 1.4f, false);
            }
        }

        static void RingArtSwitch(Graphics g, float x, float y, bool on)
        {
            using (GraphicsPath p = SplashArt.Rounded(new RectangleF(x, y, 40, 22), 11))
            using (SolidBrush b = new SolidBrush(on ? RingArt.Lime : RingArt.Line))
                g.FillPath(b, p);
            using (SolidBrush k = new SolidBrush(on ? RingArt.Bg : RingArt.Muted))
                g.FillEllipse(k, on ? x + 21 : x + 3, y + 3, 16, 16);
        }
    }

    // Is a full-screen app in front? Asked about once a second. True for: Windows' own "busy" (a full-screen app or
    // presentation settings), a Direct3D full-screen app, presentation mode, or a foreground window (not ours, not the
    // desktop or the taskbar) that covers its whole monitor.
    static class FullScreen
    {
        [DllImport("shell32.dll")]
        static extern int SHQueryUserNotificationState(out int state);
        [DllImport("user32.dll")]
        static extern IntPtr GetForegroundWindow();
        [DllImport("user32.dll")]
        static extern uint GetWindowThreadProcessId(IntPtr hwnd, out uint pid);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        static extern int GetClassName(IntPtr hwnd, StringBuilder name, int max);
        [DllImport("user32.dll")]
        static extern bool GetWindowRect(IntPtr hwnd, out RECT r);
        [DllImport("user32.dll")]
        static extern IntPtr MonitorFromWindow(IntPtr hwnd, uint flags);
        [DllImport("user32.dll")]
        static extern bool GetMonitorInfo(IntPtr monitor, ref MONITORINFO info);

        [StructLayout(LayoutKind.Sequential)]
        struct RECT { public int Left, Top, Right, Bottom; }

        [StructLayout(LayoutKind.Sequential)]
        struct MONITORINFO { public int cbSize; public RECT rcMonitor; public RECT rcWork; public uint dwFlags; }

        public static bool InFront(out string why)
        {
            why = "";
            int st;
            if (SHQueryUserNotificationState(out st) == 0)
            {
                if (st == 2) why = "Windows says busy (a full-screen app or presentation settings)";
                else if (st == 3) why = "a Direct3D full-screen app";
                else if (st == 4) why = "presentation mode";
                if (why.Length > 0) return true;
            }
            IntPtr fg = GetForegroundWindow();
            if (fg == IntPtr.Zero) return false;
            uint pid;
            GetWindowThreadProcessId(fg, out pid);
            if (pid == (uint)Process.GetCurrentProcess().Id) return false;
            StringBuilder cls = new StringBuilder(128);
            GetClassName(fg, cls, cls.Capacity);
            string c = cls.ToString();
            if (c == "Progman" || c == "WorkerW" || c == "Shell_TrayWnd" || c == "Shell_SecondaryTrayWnd") return false;
            RECT r;
            if (!GetWindowRect(fg, out r)) return false;
            MONITORINFO mi = new MONITORINFO();
            mi.cbSize = Marshal.SizeOf(typeof(MONITORINFO));
            if (!GetMonitorInfo(MonitorFromWindow(fg, 2), ref mi)) return false;
            if (r.Left <= mi.rcMonitor.Left && r.Top <= mi.rcMonitor.Top && r.Right >= mi.rcMonitor.Right && r.Bottom >= mi.rcMonitor.Bottom)
            {
                why = "a window (" + c + ") covers its whole monitor";
                return true;
            }
            return false;
        }
    }

    // A borderless window painted with per-pixel alpha (UpdateLayeredWindow), on top, with no taskbar or Alt+Tab entry.
    class LayeredForm : Form
    {
        [StructLayout(LayoutKind.Sequential)]
        struct POINT { public int X, Y; public POINT(int x, int y) { X = x; Y = y; } }
        [StructLayout(LayoutKind.Sequential)]
        struct SIZE { public int CX, CY; public SIZE(int x, int y) { CX = x; CY = y; } }
        [StructLayout(LayoutKind.Sequential, Pack = 1)]
        struct BLENDFUNCTION { public byte BlendOp, BlendFlags, SourceConstantAlpha, AlphaFormat; }

        [DllImport("user32.dll", SetLastError = true)]
        static extern bool UpdateLayeredWindow(IntPtr hwnd, IntPtr hdcDst, ref POINT dst, ref SIZE size, IntPtr hdcSrc, ref POINT src, int key, ref BLENDFUNCTION blend, int flags);
        [DllImport("user32.dll")]
        static extern IntPtr GetDC(IntPtr hwnd);
        [DllImport("user32.dll")]
        static extern int ReleaseDC(IntPtr hwnd, IntPtr dc);
        [DllImport("gdi32.dll")]
        static extern IntPtr CreateCompatibleDC(IntPtr dc);
        [DllImport("gdi32.dll")]
        static extern bool DeleteDC(IntPtr dc);
        [DllImport("gdi32.dll")]
        static extern IntPtr SelectObject(IntPtr dc, IntPtr obj);
        [DllImport("gdi32.dll")]
        static extern bool DeleteObject(IntPtr obj);
        [DllImport("user32.dll")]
        protected static extern bool ShowWindow(IntPtr hwnd, int cmd);
        [DllImport("user32.dll")]
        protected static extern bool SetWindowPos(IntPtr hwnd, IntPtr after, int x, int y, int cx, int cy, uint flags);

        readonly bool noActivate;

        public LayeredForm(bool noActivate)
        {
            this.noActivate = noActivate;
            FormBorderStyle = FormBorderStyle.None;
            ShowInTaskbar = false;
            StartPosition = FormStartPosition.Manual;
            TopMost = true;
            Text = "The Line";
        }

        protected override CreateParams CreateParams
        {
            get
            {
                CreateParams cp = base.CreateParams;
                cp.ExStyle |= 0x00080000 | 0x00000080 | 0x00000008;   // WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_TOPMOST
                if (noActivate) cp.ExStyle |= 0x08000000;             // WS_EX_NOACTIVATE: a click never takes the focus
                return cp;
            }
        }

        // Shown without taking the focus, above the other top-most windows.
        public void ShowQuiet()
        {
            if (!IsHandleCreated) CreateHandle();
            ShowWindow(Handle, 4);   // SW_SHOWNOACTIVATE
            quietShown = true;
            SetWindowPos(Handle, new IntPtr(-1), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010 | 0x0040);   // TOPMOST; NOSIZE NOMOVE NOACTIVATE SHOWWINDOW
        }

        public void HideQuiet()
        {
            if (IsHandleCreated) ShowWindow(Handle, 0);   // SW_HIDE
            quietShown = false;
        }

        bool quietShown;
        public bool IsShowing { get { return quietShown; } }

        // Again above the other top-most windows, without the focus (called about once a second while shown).
        public void KeepOnTop()
        {
            if (quietShown) SetWindowPos(Handle, new IntPtr(-1), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010);
        }

        public void Push(Bitmap bmp)
        {
            if (!IsHandleCreated) CreateHandle();
            IntPtr screen = GetDC(IntPtr.Zero), mem = CreateCompatibleDC(screen), hbmp = IntPtr.Zero, old = IntPtr.Zero;
            try
            {
                hbmp = bmp.GetHbitmap(Color.FromArgb(0));
                old = SelectObject(mem, hbmp);
                POINT dst = new POINT(Left, Top), src = new POINT(0, 0);
                SIZE size = new SIZE(bmp.Width, bmp.Height);
                BLENDFUNCTION blend = new BLENDFUNCTION();
                blend.BlendOp = 0;               // AC_SRC_OVER
                blend.SourceConstantAlpha = 255;
                blend.AlphaFormat = 1;           // AC_SRC_ALPHA
                UpdateLayeredWindow(Handle, screen, ref dst, ref size, mem, ref src, 0, ref blend, 2);   // ULW_ALPHA
            }
            finally
            {
                ReleaseDC(IntPtr.Zero, screen);
                if (hbmp != IntPtr.Zero) { SelectObject(mem, old); DeleteObject(hbmp); }
                DeleteDC(mem);
            }
        }
    }

    // The button itself. A click opens the menu; a drag moves it (the place is saved through POST /api/settings).
    class PresenceButton : LayeredForm
    {
        public event MethodInvoker Clicked;
        public event MethodInvoker Moved;
        RingModel model = new RingModel();
        bool motion = true, down, dragging;
        Point downAt, downLoc;
        int lastCount;
        long pulseAt = -1;
        readonly System.Windows.Forms.Timer anim = new System.Windows.Forms.Timer();
        readonly Stopwatch clock = Stopwatch.StartNew();

        // The button's size on the screen, in pixels: 56 at 100 %, scaled with the display (see Dpi).
        public static int PxSize { get { return Dpi.Px(RingArt.ButtonSize); } }

        public PresenceButton() : base(true)
        {
            ClientSize = new Size(PxSize, PxSize);
            anim.Interval = 33;
            anim.Tick += delegate { Render(); Animate(); };
        }

        protected override bool ShowWithoutActivation { get { return true; } }

        protected override void WndProc(ref Message m)
        {
            if (m.Msg == 0x0021) { m.Result = new IntPtr(3); return; }   // WM_MOUSEACTIVATE -> MA_NOACTIVATE
            base.WndProc(ref m);
        }

        public void SetModel(RingModel m, bool motionOn)
        {
            model = m;
            motion = motionOn && Motion.SystemAllows();
            if (m.Kind == RingKind.Idle)
            {
                if (m.NewCount > lastCount && motion) pulseAt = clock.ElapsedMilliseconds;   // the pulse ring, once
                lastCount = m.NewCount;
            }
            Animate();
            if (IsShowingNow()) Render();
        }

        // The timer runs only while the piece travels (an AI answers) or a pulse plays, with motion allowed.
        void Animate()
        {
            bool pulsing = pulseAt >= 0 && clock.ElapsedMilliseconds - pulseAt < 1100;
            bool run = IsShowingNow() && motion && (model.Kind == RingKind.Working || pulsing);
            if (run && !anim.Enabled) anim.Start();
            if (!run && anim.Enabled) anim.Stop();
        }

        public void Render()
        {
            long ms = clock.ElapsedMilliseconds;
            float phase = motion ? (ms % 1600) / 1600f : 0.5f;
            float pulse = pulseAt >= 0 ? (ms - pulseAt) / 1100f : -1f;
            if (pulse >= 1f) { pulseAt = -1; pulse = -1f; }
            using (Bitmap bmp = new Bitmap(PxSize, PxSize, PixelFormat.Format32bppArgb))
            {
                using (Graphics g = Graphics.FromImage(bmp))
                {
                    g.Clear(Color.Transparent);
                    g.ScaleTransform(Dpi.Scale, Dpi.Scale);
                    RingArt.PaintButtonNoClear(g, model, phase, pulse);
                }
                Push(bmp);
            }
        }

        public void StopAnim() { anim.Stop(); }

        bool IsShowingNow() { return IsShowing; }

        protected override void OnMouseDown(MouseEventArgs e)
        {
            base.OnMouseDown(e);
            if (e.Button != MouseButtons.Left) return;
            down = true;
            dragging = false;
            downAt = Cursor.Position;
            downLoc = Location;
            Capture = true;
        }

        protected override void OnMouseMove(MouseEventArgs e)
        {
            base.OnMouseMove(e);
            if (!down) return;
            Point c = Cursor.Position;
            int dx = c.X - downAt.X, dy = c.Y - downAt.Y;
            if (!dragging && Math.Abs(dx) + Math.Abs(dy) > 4) dragging = true;
            if (dragging) Location = Clamp(new Point(downLoc.X + dx, downLoc.Y + dy), Size);
        }

        protected override void OnMouseUp(MouseEventArgs e)
        {
            base.OnMouseUp(e);
            if (!down) return;
            down = false;
            Capture = false;
            if (dragging)
            {
                dragging = false;
                if (Moved != null) Moved();
            }
            else if (Clicked != null) Clicked();
        }

        // Inside the screen the point is on (or the nearest one).
        public static Point Clamp(Point p, Size s)
        {
            Rectangle b = Screen.FromPoint(new Point(p.X + s.Width / 2, p.Y + s.Height / 2)).Bounds;
            return new Point(Math.Max(b.Left, Math.Min(p.X, b.Right - s.Width)), Math.Max(b.Top, Math.Min(p.Y, b.Bottom - s.Height)));
        }

        public static Point DefaultPlace()
        {
            // exactly centred on the primary screen, 6 px (scaled) from its top
            Rectangle b = Screen.PrimaryScreen.Bounds;
            return new Point(b.Left + (b.Width - PxSize) / 2, b.Top + Dpi.Px(6));
        }

        // A saved place is used only when it is still on a screen (a monitor may be gone).
        public static bool OnSomeScreen(Point p)
        {
            Rectangle me = new Rectangle(p, new Size(PxSize, PxSize));
            foreach (Screen s in Screen.AllScreens)
            {
                Rectangle i = Rectangle.Intersect(s.Bounds, me);
                if (i.Width >= PxSize / 2 && i.Height >= PxSize / 2) return true;
            }
            return false;
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing) { anim.Stop(); anim.Dispose(); }
            base.Dispose(disposing);
        }
    }

    // The small menu. It takes the focus when it opens (the owner clicked for it), so Esc reaches it; it closes on Esc
    // and when it loses the focus (a click anywhere else).
    class PresenceMenu : LayeredForm
    {
        public event MethodInvoker OpenFull;
        public event MethodInvoker OpenSettings;
        public event Action<string, bool> Switch;   // "notify" / "motion", the new value
        public DateTime ClosedAt = DateTime.MinValue;
        MenuData data = new MenuData();
        RingModel model = new RingModel();
        bool motion = true;
        readonly System.Windows.Forms.Timer anim = new System.Windows.Forms.Timer();
        readonly Stopwatch clock = Stopwatch.StartNew();

        public PresenceMenu() : base(false)
        {
            ClientSize = new Size(Dpi.Px(MenuArt.Total), Dpi.Px(MenuArt.TotalH));
            KeyPreview = true;
            anim.Interval = 33;
            anim.Tick += delegate { Render(); };
        }

        // A mouse point in the window, back in the 96-DPI units the layout is written in.
        static Point Unscaled(Point p) { return new Point((int)(p.X / Dpi.Scale), (int)(p.Y / Dpi.Scale)); }

        public void SetData(MenuData d, RingModel m, bool motionOn)
        {
            string hover = data.Hover;
            data = d;
            data.Hover = hover;
            model = m;
            motion = motionOn && Motion.SystemAllows();
            bool spin = IsShowingNow() && motion && m.Kind == RingKind.Working;
            if (spin && !anim.Enabled) anim.Start();
            if (!spin && anim.Enabled) anim.Stop();
            if (IsShowingNow()) Render();
        }

        public void Render()
        {
            float phase = motion ? (clock.ElapsedMilliseconds % 1600) / 1600f : 0.5f;
            using (Bitmap bmp = new Bitmap(Dpi.Px(MenuArt.Total), Dpi.Px(MenuArt.TotalH), PixelFormat.Format32bppArgb))
            {
                using (Graphics g = Graphics.FromImage(bmp))
                {
                    g.Clear(Color.Transparent);
                    g.ScaleTransform(Dpi.Scale, Dpi.Scale);
                    MenuArt.PaintNoClear(g, data, model, phase, -1f);
                }
                Push(bmp);
            }
        }

        // Next to the button: below it when the button is in the upper half of its screen, else above; inside the work area.
        public void OpenAt(Rectangle button)
        {
            Rectangle wa = Screen.FromRectangle(button).WorkingArea;
            int tw = Dpi.Px(MenuArt.Total), th = Dpi.Px(MenuArt.TotalH), mm = Dpi.Px(MenuArt.M), gap = Dpi.Px(4);
            int x = button.Left + button.Width / 2 - tw / 2;
            int y = button.Top + button.Height / 2 < wa.Top + wa.Height / 2 ? button.Bottom - mm + gap : button.Top - th + mm - gap;
            x = Math.Max(wa.Left - mm, Math.Min(x, wa.Right - tw + mm));
            y = Math.Max(wa.Top - mm, Math.Min(y, wa.Bottom - th + mm));
            Location = new Point(x, y);
            data.Hover = "";
            Render();
            Show();
            Activate();
            if (motion && model.Kind == RingKind.Working) anim.Start();
        }

        bool IsShowingNow() { return IsHandleCreated && Visible; }

        public void Close2()
        {
            anim.Stop();
            if (Visible) { Hide(); ClosedAt = DateTime.Now; }
        }

        protected override void OnDeactivate(EventArgs e)
        {
            base.OnDeactivate(e);
            Close2();
        }

        protected override bool ProcessCmdKey(ref Message msg, Keys keyData)
        {
            if (keyData == Keys.Escape) { Close2(); return true; }
            return base.ProcessCmdKey(ref msg, keyData);
        }

        protected override void OnMouseMove(MouseEventArgs e)
        {
            base.OnMouseMove(e);
            string h = MenuArt.Hit(Unscaled(e.Location));
            Cursor = h.Length > 0 ? Cursors.Hand : Cursors.Default;
            if (h != data.Hover) { data.Hover = h; Render(); }
        }

        protected override void OnMouseLeave(EventArgs e)
        {
            base.OnMouseLeave(e);
            if (data.Hover.Length > 0) { data.Hover = ""; Render(); }
        }

        protected override void OnMouseClick(MouseEventArgs e)
        {
            base.OnMouseClick(e);
            if (e.Button != MouseButtons.Left) return;
            string h = MenuArt.Hit(Unscaled(e.Location));
            if (h == "open") { Close2(); if (OpenFull != null) OpenFull(); }
            else if (h == "settings") { Close2(); if (OpenSettings != null) OpenSettings(); }
            else if (h == "notify" || h == "motion")
            {
                bool now = h == "notify" ? !data.Notify : !data.Motion;
                if (h == "notify") data.Notify = now; else data.Motion = now;
                Render();
                if (Switch != null) Switch(h, now);
            }
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing) { anim.Stop(); anim.Dispose(); }
            base.Dispose(disposing);
        }
    }

    // ------------------------------------------------------------------ "another The Line" (installed layout, 0.15.0)

    // The painting, with no window needed (--selftest renders it to a PNG). Sizes in 96-DPI units.
    static class ForeignArt
    {
        public const int W = 470, H = 214;
        public static readonly Rectangle OpenBtn = new Rectangle(W - 24 - 156, H - 24 - 40, 156, 40);
        public static readonly Rectangle QuitBtn = new Rectangle(W - 24 - 156 - 12 - 92, H - 24 - 40, 92, 40);
        public const string Text = "Another The Line is already running on this computer, from another folder.";

        public static string Hit(Point p)
        {
            if (OpenBtn.Contains(p)) return "open";
            if (QuitBtn.Contains(p)) return "quit";
            return "";
        }

        public static void Paint(Graphics g, int port, string hover)
        {
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.TextRenderingHint = TextRenderingHint.AntiAliasGridFit;
            g.Clear(RingArt.Bg);
            using (GraphicsPath border = SplashArt.Rounded(new RectangleF(0.5f, 0.5f, W - 1, H - 1), 16))
            using (Pen pen = new Pen(Color.FromArgb(60, RingArt.Lime), 1f))
                g.DrawPath(pen, border);
            using (Font mono = new Font(RingArt.MonoFamily, 10.5f, FontStyle.Bold, GraphicsUnit.Pixel))
            using (Font monoR = new Font(RingArt.MonoFamily, 10.5f, FontStyle.Regular, GraphicsUnit.Pixel))
            using (Font head = new Font("Segoe UI Semibold", 17f, FontStyle.Regular, GraphicsUnit.Pixel))
            using (Font btn = new Font("Segoe UI Semibold", 13.5f, FontStyle.Regular, GraphicsUnit.Pixel))
            using (SolidBrush text = new SolidBrush(RingArt.Text))
            using (SolidBrush dark = new SolidBrush(RingArt.Bg))
            using (StringFormat c = new StringFormat())
            {
                c.Alignment = StringAlignment.Center;
                c.LineAlignment = StringAlignment.Center;
                // the mark: a small red full dial, the same drawing as the button's "not ours / problem" state
                RingModel m = new RingModel();
                m.Kind = RingKind.Problem;
                RingArt.PaintDial(g, new RectangleF(24, 22, 44, 44), m, 0.5f, -1f);
                RingArt.Spaced(g, "THE LINE  ·  ALREADY RUNNING", mono, RingArt.Lime, 84, 28, 1.5f, false);
                RingArt.Spaced(g, ("PORT " + port + "  ·  NOTHING WAS STOPPED OR CHANGED"), monoR, RingArt.Muted, 84, 46, 1.2f, false);
                g.DrawString(Text, head, text, new RectangleF(24, 84, W - 48, 50));
                using (GraphicsPath qp = SplashArt.Rounded(QuitBtn, 10))
                using (Pen p = new Pen(hover == "quit" ? RingArt.Lime : RingArt.Line, 1f))
                    g.DrawPath(p, qp);
                using (SolidBrush qb = new SolidBrush(hover == "quit" ? RingArt.Lime : RingArt.Text))
                    g.DrawString("Quit", btn, qb, QuitBtn, c);
                using (GraphicsPath op = SplashArt.Rounded(OpenBtn, 10))
                {
                    if (hover == "open") using (Pen gl = new Pen(Color.FromArgb(70, RingArt.Lime), 5f)) g.DrawPath(gl, op);
                    using (SolidBrush b = new SolidBrush(RingArt.Lime)) g.FillPath(b, op);
                }
                g.DrawString("Open that one", btn, dark, OpenBtn, c);
            }
        }
    }

    // One small window: "Open that one" or "Quit" (Esc, or the window's close). Choice = "open" or "quit".
    class ForeignWindow : Form
    {
        public string Choice = "quit";
        readonly int port;
        string hover = "";
        Point dragFrom;
        bool dragging;

        public ForeignWindow(int port)
        {
            this.port = port;
            FormBorderStyle = FormBorderStyle.None;
            StartPosition = FormStartPosition.CenterScreen;
            ShowInTaskbar = true;
            TopMost = true;
            Text = "The Line";
            KeyPreview = true;
            ClientSize = new Size(Dpi.Px(ForeignArt.W), Dpi.Px(ForeignArt.H));
            BackColor = RingArt.Bg;
            SetStyle(ControlStyles.OptimizedDoubleBuffer | ControlStyles.AllPaintingInWmPaint | ControlStyles.UserPaint, true);
            using (GraphicsPath p = SplashArt.Rounded(new RectangleF(0, 0, ClientSize.Width, ClientSize.Height), 16 * Dpi.Scale))
                Region = new Region(p);
            try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch (Exception) { }
        }

        static Point Unscaled(Point p) { return new Point((int)(p.X / Dpi.Scale), (int)(p.Y / Dpi.Scale)); }

        protected override void OnPaint(PaintEventArgs e)
        {
            e.Graphics.ScaleTransform(Dpi.Scale, Dpi.Scale);
            ForeignArt.Paint(e.Graphics, port, hover);
        }

        protected override void OnPaintBackground(PaintEventArgs e) { }

        protected override bool ProcessCmdKey(ref Message msg, Keys keyData)
        {
            if (keyData == Keys.Escape) { Choice = "quit"; Close(); return true; }
            return base.ProcessCmdKey(ref msg, keyData);
        }

        protected override void OnMouseDown(MouseEventArgs e)
        {
            base.OnMouseDown(e);
            if (e.Button == MouseButtons.Left && ForeignArt.Hit(Unscaled(e.Location)).Length == 0) { dragging = true; dragFrom = e.Location; }
        }

        protected override void OnMouseMove(MouseEventArgs e)
        {
            base.OnMouseMove(e);
            if (dragging) { Location = new Point(Location.X + e.X - dragFrom.X, Location.Y + e.Y - dragFrom.Y); return; }
            string h = ForeignArt.Hit(Unscaled(e.Location));
            Cursor = h.Length > 0 ? Cursors.Hand : Cursors.Default;
            if (h != hover) { hover = h; Invalidate(); }
        }

        protected override void OnMouseUp(MouseEventArgs e)
        {
            base.OnMouseUp(e);
            if (dragging) { dragging = false; return; }
            if (e.Button != MouseButtons.Left) return;
            string h = ForeignArt.Hit(Unscaled(e.Location));
            if (h.Length > 0) { Choice = h; Close(); }
        }
    }

    // ------------------------------------------------------------------ window + tray

    class TrayApp : ApplicationContext
    {
        const string RunKey = @"Software\Microsoft\Windows\CurrentVersion\Run";
        const string RunValue = "The Line";
        readonly Server server;
        readonly Log log;
        readonly NotifyIcon icon;
        readonly ToolStripMenuItem openItem;
        readonly ToolStripMenuItem autostart;
        readonly ToolStripMenuItem quitItem;
        readonly ToolStripMenuItem stopItem;
        readonly ToolStripMenuItem restartItem;   // shown only when an older server of this data folder was attached
        readonly ToolStripMenuItem buttonItem;    // "Show the button": settings.presence, shared with the page
        readonly string runCommand;               // what "Start with Windows" runs: the installed copy when there is one
        readonly Control ui;
        readonly EventWaitHandle openSignal;
        volatile bool quitting;
        bool ready;            // the server answered; set and read on the UI thread
        bool openOnReady;
        bool stopping;
        bool asking;           // the "Stop The Line?" box is open
        Splash splash;         // the start window of a normal start (never with --tray, never in --selftest)
        int edgePid;          // the Edge process this launcher started (pid + start time, like the server)
        DateTime edgeStart = DateTime.MinValue;
        public int ExitCode;
        // the desktop button
        PresenceButton presence;
        PresenceMenu pmenu;
        readonly System.Windows.Forms.Timer second = new System.Windows.Forms.Timer();
        PeekInfo lastPeek;
        readonly Dictionary<string, DateTime> workSince = new Dictionary<string, DateTime>();
        volatile string openMark;     // the newest message file when the full window was last opened ("0": the room was empty)
        bool placed, hiddenForFull;
        bool knownPresence = true, knownMotion = true, knownNotify, knownHasPos;   // from the last answered peek
        Point knownPos;

        public TrayApp(Server server, Log log, EventWaitHandle openSignal, bool openWhenReady, string runCommand)
        {
            this.server = server;
            this.log = log;
            this.openSignal = openSignal;
            this.runCommand = runCommand;
            openOnReady = openWhenReady;
            ui = new Control();
            ui.CreateControl();          // a handle on this thread, for Invoke from the other threads
            if (ui.Handle == IntPtr.Zero) throw new InvalidOperationException("no window handle");

            ContextMenuStrip menu = new ContextMenuStrip();
            openItem = new ToolStripMenuItem("Open The Line");
            openItem.Font = new Font(openItem.Font, FontStyle.Bold);
            openItem.Click += delegate { OpenWindow(); };
            autostart = new ToolStripMenuItem("Start with Windows");
            autostart.CheckOnClick = false;
            autostart.Click += delegate { ToggleAutostart(); };
            quitItem = new ToolStripMenuItem("Quit (The Line keeps running)");
            quitItem.Click += delegate { Quit(); };
            stopItem = new ToolStripMenuItem("Stop The Line");
            stopItem.Click += delegate { StopAll(); };
            restartItem = new ToolStripMenuItem("Restart The Line on " + Program.AppVersion());
            restartItem.Visible = false;
            restartItem.Click += delegate { RestartOnNew(); };
            buttonItem = new ToolStripMenuItem("Show the button");
            buttonItem.Click += delegate { SetSetting("presence", !knownPresence); };
            menu.Items.Add(openItem);
            menu.Items.Add(restartItem);
            menu.Items.Add(buttonItem);
            menu.Items.Add(autostart);
            menu.Items.Add(new ToolStripSeparator());
            menu.Items.Add(quitItem);
            menu.Items.Add(stopItem);
            menu.Opening += delegate
            {
                autostart.Checked = AutostartOn();
                openItem.Enabled = ready && !stopping;
                stopItem.Enabled = ready && !stopping && !asking;
                restartItem.Enabled = ready && !stopping && !asking;
                quitItem.Enabled = !stopping;
                buttonItem.Checked = knownPresence;
                buttonItem.Enabled = ready && !stopping && presence != null;
            };

            // The tray icon comes first, so a slow start shows something at once.
            icon = new NotifyIcon();
            try { icon.Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); }
            catch (Exception) { icon.Icon = SystemIcons.Application; }
            icon.Text = "The Line: starting";
            icon.ContextMenuStrip = menu;
            icon.DoubleClick += delegate { OpenWindow(); };
            autostart.Checked = AutostartOn();
            icon.Visible = true;

            if (openWhenReady)
            {
                // The start window says what is really happening: a server already listening is attached to, so it
                // goes straight to the second text.
                bool up = false;
                try { server.LoadPort(); up = server.Listening(); } catch (Exception) { }
                try
                {
                    splash = new Splash(up ? "Opening the room" : "Starting The Line");
                    splash.Show();
                }
                catch (Exception ex)
                {
                    log.Line("start window could not be shown: " + ex.Message);
                    splash = null;
                }
            }

            Thread starter = new Thread(StartServer);
            starter.IsBackground = true;
            starter.Start();

            Thread t = new Thread(WaitForSignal);
            t.IsBackground = true;
            t.Start();
        }

        // Off the UI thread: start or attach (up to 30 s), then report back on the UI thread.
        void StartServer()
        {
            bool ok;
            string error;
            try { ok = server.Ensure(out error); }
            catch (Exception ex) { ok = false; error = "The Line could not start: " + ex.Message; log.Line("ERROR: " + ex); }
            if (ok && server.Foreign)
            {
                try { ui.BeginInvoke(new MethodInvoker(ShowForeign)); } catch (Exception) { }
                return;
            }
            bool offerRestart = false;
            try { offerRestart = ok && OlderOwnServer(); } catch (Exception) { }
            try { ui.BeginInvoke(new MethodInvoker(delegate { Started(ok, error); restartItem.Visible = offerRestart; })); } catch (Exception) { }
        }

        // The installed launcher found another The Line (another data folder, or no proof) on its port: one small window,
        // "Open that one" or "Quit". It stops nothing, moves nothing and writes nothing into either data folder; then it
        // leaves (the other one keeps running).
        void ShowForeign()
        {
            if (quitting) return;
            CloseSplash();
            icon.Text = "The Line: another one is running";
            string choice = "quit";
            try
            {
                using (ForeignWindow w = new ForeignWindow(server.Port))
                {
                    w.ShowDialog();
                    choice = w.Choice;
                }
            }
            catch (Exception ex) { log.Line("the \"another The Line\" window could not be shown: " + ex.Message); }
            log.Line("ANOTHER: " + server.Url + " belongs to another The Line (" + server.ForeignWhy + "); the owner chose " +
                     (choice == "open" ? "\"Open that one\"" : "\"Quit\""));
            if (choice == "open") OpenForeign();
            Leave();
        }

        // That one's page, in an Edge app window with Edge's normal profile (this launcher's own profile lives in its own
        // data folder and is not used for another one), else the default browser.
        void OpenForeign()
        {
            string url = server.Url, edge = FindEdge();
            try
            {
                if (edge != null)
                {
                    ProcessStartInfo psi = new ProcessStartInfo(edge, "--app=" + url + " --no-first-run --no-default-browser-check --window-size=1200,820");
                    psi.UseShellExecute = false;
                    using (Process.Start(psi)) { }
                    log.Line("OPEN: the other The Line in an Edge app window " + url);
                }
                else
                {
                    using (Process.Start(new ProcessStartInfo(url) { UseShellExecute = true })) { }
                    log.Line("OPEN: the other The Line in the default browser " + url);
                }
            }
            catch (Exception ex) { log.Line("OPEN failed: " + ex.Message); }
        }

        // An older server of the installed layout, on this launcher's own data folder (it accepts this folder's page
        // token), was attached: the tray offers a restart on this version. Never for a server of another folder.
        bool OlderOwnServer()
        {
            if (!server.Installed || server.StartedByUs || server.Foreign || server.RunningVersion == null || server.RunningVersion == Program.AppVersion()) return false;
            string why;
            bool ours = server.OwnsPort(out why);   // the own-server proof: the key is never sent for this check
            log.Line(ours ? "the attached server (" + server.RunningVersion + ") is ours (" + why + "): the tray offers \"Restart The Line on " + Program.AppVersion() + "\""
                          : "the attached server (" + server.RunningVersion + ") is not proven ours (" + why + "): no restart is offered");
            return ours;
        }

        // Asks first (default No). Then the clean stop of the running server and a start from this version's program folder.
        void RestartOnNew()
        {
            if (!ready || stopping || asking) return;
            asking = true;
            DialogResult answer;
            try
            {
                answer = MessageBox.Show(
                    "Restart The Line on " + Program.AppVersion() + "? The running version " + server.RunningVersion +
                    " stops first: running timers are lost and Voice goes off. Then version " + Program.AppVersion() + " starts.",
                    "The Line", MessageBoxButtons.YesNo, MessageBoxIcon.Question, MessageBoxDefaultButton.Button2);
            }
            finally { asking = false; }
            if (answer != DialogResult.Yes)
            {
                log.Line("RESTART: asked, the answer was No; nothing was stopped");
                return;
            }
            stopping = true;
            icon.Text = "The Line: restarting";
            log.Line("RESTART: on " + Program.AppVersion() + " (running " + server.RunningVersion + ")");
            Thread t = new Thread(delegate()
            {
                string how, error = null;
                bool ok = false;
                try
                {
                    how = server.StopServer();
                    if (how.Length == 0) error = "The running version did not stop within 20 seconds, so " + Program.AppVersion() + " was not started.";
                    else ok = server.Ensure(out error);
                }
                catch (Exception ex) { error = "The restart failed: " + ex.Message; log.Line("RESTART failed: " + ex); }
                try
                {
                    ui.BeginInvoke(new MethodInvoker(delegate
                    {
                        stopping = false;
                        icon.Text = ok ? "The Line" : "The Line: not running";
                        restartItem.Visible = !ok;
                        if (!ok) MessageBox.Show(error ?? "The restart failed.", "The Line", MessageBoxButtons.OK, MessageBoxIcon.Warning);
                        else log.Line("RESTART: running " + server.RunningVersion);
                    }));
                }
                catch (Exception) { }
            });
            t.IsBackground = true;
            t.Start();
        }

        void Started(bool ok, string error)
        {
            if (quitting) return;
            if (!ok)
            {
                CloseSplash();   // before the error box, never over it
                icon.Text = "The Line: could not start";
                MessageBox.Show(error, "The Line", MessageBoxButtons.OK, MessageBoxIcon.Error);
                ExitCode = 1;
                Leave();
                return;
            }
            ready = true;
            icon.Text = "The Line";
            StartPresence();
            if (splash != null) splash.SetStatus("Opening the room");
            if (openOnReady) OpenWindow();
            if (splash != null)
            {
                splash.Finish();   // the Edge window has been started: fade out (after 700 ms in all), then disposed
                splash = null;
            }
        }

        void CloseSplash()
        {
            if (splash == null) return;
            try { splash.CloseNow(); } catch (Exception) { }
            splash = null;
        }

        void WaitForSignal()
        {
            while (!quitting)
            {
                if (!openSignal.WaitOne(1000)) continue;
                if (quitting) break;
                try { ui.BeginInvoke(new MethodInvoker(OpenRequested)); } catch (Exception) { }
            }
        }

        void OpenRequested()
        {
            if (!ready) { openOnReady = true; return; }   // a second start while this one is still starting
            OpenWindow();
        }

        static string FindEdge()
        {
            string[] bases = {
                Environment.GetEnvironmentVariable("ProgramFiles(x86)"),
                Environment.GetEnvironmentVariable("ProgramFiles"),
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData)
            };
            foreach (string b in bases)
            {
                if (string.IsNullOrEmpty(b)) continue;
                string p = Path.Combine(b, @"Microsoft\Edge\Application\msedge.exe");
                if (File.Exists(p)) return p;
            }
            return null;
        }

        bool EdgeIsOurs()
        {
            return edgePid != 0 && Procs.SameAlive(edgePid, edgeStart);
        }

        public void OpenWindow() { OpenWindow(""); }

        // hash: "" or "#settings" (the menu's Settings row). Every open counts as "the full window was opened": the
        // button's count of new AI messages starts again from the newest message.
        public void OpenWindow(string hash)
        {
            if (!ready || stopping || quitting) return;
            if (lastPeek != null && lastPeek.Ok)
            {
                openMark = lastPeek.Newest ?? "0";
                lastPeek.NewAi = 0;
                RefreshPresence();
            }
            if (!server.IsTheLine())
            {
                // The server went away while we sat in the tray: start (or attach) again.
                string error;
                if (!server.Ensure(out error))
                {
                    MessageBox.Show(error, "The Line", MessageBoxButtons.OK, MessageBoxIcon.Error);
                    return;
                }
                if (server.Foreign) { ShowForeign(); return; }   // another The Line took the port meanwhile
            }
            string url = server.Url + (hash ?? "");
            string edge = FindEdge();
            try
            {
                if (edge != null)
                {
                    // Its own profile, with extensions and sync off: no extension can read the page (it holds the page
                    // token). Its own profile alone was not enough: Edge signs a new profile in to the Windows account
                    // and syncs that account's extensions into it (seen on Windows 11, 1.1.1).
                    string profile = Path.Combine(server.DataDir, @"local\edge-profile");
                    ProcessStartInfo psi = new ProcessStartInfo(edge,
                        "--app=" + url + " --user-data-dir=\"" + profile + "\" --disable-extensions --disable-sync --no-first-run --no-default-browser-check --window-size=1200,820");
                    psi.UseShellExecute = false;
                    using (Process p = Process.Start(psi))
                    {
                        if (EdgeIsOurs())
                        {
                            log.Line("OPEN: Edge app window " + url + " (handed to the Edge this launcher started, pid " + edgePid + ")");
                        }
                        else if (p.WaitForExit(1500))
                        {
                            // A second start for the same profile hands over to the Edge already running with it.
                            log.Line("OPEN: Edge app window " + url + " (handed to an Edge with this profile that this launcher did not start; it will not be closed by Stop)");
                        }
                        else
                        {
                            edgePid = p.Id;
                            edgeStart = Procs.StartOf(p.Id);
                            log.Line("OPEN: Edge app window " + url + " (own profile local\\edge-profile, pid " + edgePid + ")");
                        }
                    }
                }
                else
                {
                    Process.Start(new ProcessStartInfo(url) { UseShellExecute = true });
                    log.Line("OPEN: default browser " + url + " (Edge not found)");
                }
            }
            catch (Exception ex)
            {
                log.Line("OPEN failed: " + ex.Message);
            }
        }

        // Close only the Edge this launcher started: ask its window to close, wait, then end that one pid.
        void CloseEdge()
        {
            if (!EdgeIsOurs())
            {
                log.Line("STOP: no Edge window started by this launcher is open");
                return;
            }
            try
            {
                using (Process p = Process.GetProcessById(edgePid))
                {
                    bool asked = p.CloseMainWindow();
                    if (p.WaitForExit(5000))
                    {
                        log.Line("STOP: closed the Edge window pid " + edgePid + (asked ? "" : " (it had no main window)"));
                    }
                    else if (Procs.SameAlive(edgePid, edgeStart))
                    {
                        p.Kill();
                        p.WaitForExit(3000);
                        log.Line("STOP: the Edge pid " + edgePid + " did not close within 5 s; ended it");
                    }
                }
            }
            catch (Exception ex)
            {
                log.Line("STOP: the Edge window could not be closed: " + ex.Message);
            }
            edgePid = 0;
        }

        // ---------------------------------------------------------------- the desktop button

        void StartPresence()
        {
            if (presence != null) return;
            try
            {
                presence = new PresenceButton();
                presence.Clicked += PresenceClicked;
                presence.Moved += PresenceMoved;
                pmenu = new PresenceMenu();
                pmenu.OpenFull += delegate { OpenWindow(""); };
                pmenu.OpenSettings += delegate { OpenWindow("#settings"); };
                pmenu.Switch += delegate(string key, bool on) { SetSetting(key, on); };
            }
            catch (Exception ex)
            {
                log.Line("the desktop button could not be made: " + ex.Message);
                presence = null;
                return;
            }
            second.Interval = 1000;
            second.Tick += delegate { RefreshPresence(); };
            second.Start();
            Thread t = new Thread(PeekLoop);
            t.IsBackground = true;
            t.Start();
            log.Line("desktop button: reads GET /api/peek every 3 s, checks for a full-screen app about once a second");
        }

        // The only read: GET /api/peek every 3 s (after= the newest message when the full window was last opened).
        void PeekLoop()
        {
            while (!quitting)
            {
                PeekInfo p;
                try
                {
                    string mark = openMark, body;
                    int code = server.Get("/api/peek" + (mark != null ? "?after=" + Uri.EscapeDataString(mark) : ""), out body);
                    p = code == 200 ? PeekInfo.Parse(body) : PeekInfo.Failed();
                }
                catch (Exception) { p = PeekInfo.Failed(); }
                try { ui.BeginInvoke(new MethodInvoker(delegate { OnPeek(p); })); } catch (Exception) { }
                for (int i = 0; i < 30 && !quitting; i++) Thread.Sleep(100);
            }
        }

        void OnPeek(PeekInfo p)
        {
            if (quitting || presence == null) return;
            if (p.Ok)
            {
                if (openMark == null) { openMark = p.Newest ?? "0"; p.NewAi = 0; }   // the first read: nothing is new yet
                knownPresence = p.Presence;
                knownMotion = p.Motion;
                knownNotify = p.Notify;
                knownHasPos = p.HasPos;
                if (p.HasPos) knownPos = new Point(p.PosX, p.PosY);
            }
            lastPeek = p;
            RefreshPresence();
        }

        // About once a second and after every read: the ring from the last read, shown or hidden.
        void RefreshPresence()
        {
            if (quitting || presence == null || lastPeek == null) return;
            RingModel m = RingMap.From(lastPeek, workSince, DateTime.Now);
            string why = "";
            bool full = false;
            try { full = FullScreen.InFront(out why); }
            catch (Exception ex) { why = ex.Message; }
            if (full != hiddenForFull)
            {
                hiddenForFull = full;
                log.Line(full ? "desktop button hidden: " + why : "desktop button shown again: nothing full-screen is in front");
            }
            if (!knownPresence || full || stopping)
            {
                if (pmenu.Visible) pmenu.Close2();
                if (presence.IsShowing) { presence.StopAnim(); presence.HideQuiet(); }
                return;
            }
            if (!placed)
            {
                Point at = knownHasPos && PresenceButton.OnSomeScreen(knownPos) ? knownPos : PresenceButton.DefaultPlace();
                presence.Location = at;
                placed = true;
            }
            if (!presence.IsShowing)
            {
                presence.Render();
                presence.ShowQuiet();
            }
            else presence.KeepOnTop();
            presence.SetModel(m, knownMotion);
            MenuData d = new MenuData();
            d.Version = lastPeek.Ok ? lastPeek.Version : Program.AppVersion();
            d.Machine = lastPeek.Machine;
            d.NewestName = lastPeek.NewestAiName;
            d.NewestText = lastPeek.NewestAiText;
            d.Notify = knownNotify;
            d.Motion = knownMotion;
            d.RelayOn = lastPeek.Ok && lastPeek.RelayOn;
            d.RelayProblem = lastPeek.Ok && lastPeek.RelayProblem;
            pmenu.SetData(d, m, knownMotion);
        }

        void PresenceClicked()
        {
            if (pmenu.Visible) { pmenu.Close2(); return; }
            if ((DateTime.Now - pmenu.ClosedAt).TotalMilliseconds < 350) return;   // this click is the click-away that closed it
            RefreshPresence();
            pmenu.OpenAt(presence.Bounds);
        }

        void PresenceMoved()
        {
            Point p = presence.Location;
            knownHasPos = true;
            knownPos = p;
            PostSetting("{\"presence_pos\": {\"x\": " + p.X.ToString(System.Globalization.CultureInfo.InvariantCulture) +
                        ", \"y\": " + p.Y.ToString(System.Globalization.CultureInfo.InvariantCulture) + "}}", "place " + p.X + "," + p.Y);
        }

        // A switch in the menu or the tray: shown at once, written through POST /api/settings off the UI thread.
        void SetSetting(string key, bool on)
        {
            if (key == "presence") knownPresence = on;
            else if (key == "motion") knownMotion = on;
            else if (key == "notify") knownNotify = on;
            else return;
            RefreshPresence();
            PostSetting("{\"" + key + "\": " + (on ? "true" : "false") + "}", key + " " + (on ? "on" : "off"));
        }

        void PostSetting(string json, string what)
        {
            Thread t = new Thread(delegate()
            {
                string body;
                int code = server.PostJson("/api/settings", json, out body);
                log.Line("settings: " + what + " -> POST /api/settings HTTP " + code);
            });
            t.IsBackground = true;
            t.Start();
        }

        string RunCommand { get { return runCommand; } }

        bool AutostartOn()
        {
            try
            {
                using (RegistryKey k = Registry.CurrentUser.OpenSubKey(RunKey, false))
                {
                    return k != null && k.GetValue(RunValue) != null;
                }
            }
            catch (Exception) { return false; }
        }

        void ToggleAutostart()
        {
            try
            {
                using (RegistryKey k = Registry.CurrentUser.CreateSubKey(RunKey))
                {
                    if (k.GetValue(RunValue) != null)
                    {
                        k.DeleteValue(RunValue, false);
                        log.Line("Start with Windows: OFF");
                    }
                    else
                    {
                        k.SetValue(RunValue, RunCommand, RegistryValueKind.String);
                        log.Line("Start with Windows: ON (" + RunCommand + ")");
                    }
                }
            }
            catch (Exception ex)
            {
                log.Line("Start with Windows could not be changed: " + ex.Message);
            }
            autostart.Checked = AutostartOn();
        }

        // Quit: the launcher only. The server keeps running (started here or attached) and the window stays.
        void Quit()
        {
            if (stopping) return;
            log.Line("QUIT: launcher only; the server keeps running (" +
                     (server.StartedByUs ? "started by this launcher" : "attached") + ") and the Edge window stays");
            Leave();
        }

        // Stop The Line: the clean route, the hard stop only for what this launcher started, then its Edge.
        // Asks first (default No); only a Yes stops. The self-test never comes here.
        void StopAll()
        {
            if (!ready || stopping || asking) return;
            asking = true;
            DialogResult answer;
            try
            {
                answer = MessageBox.Show(
                    "Stop The Line? Running timers are lost, Voice goes off, and this computer goes quiet in the room until The Line is started again.",
                    "The Line", MessageBoxButtons.YesNo, MessageBoxIcon.Question, MessageBoxDefaultButton.Button2);
            }
            finally { asking = false; }
            if (answer != DialogResult.Yes)
            {
                log.Line("STOP: asked, the answer was No; nothing was stopped");
                return;
            }
            if (!ready || stopping || quitting) return;
            stopping = true;
            icon.Text = "The Line: stopping";
            RefreshPresence();
            bool ours = server.StartedByUs;
            log.Line("STOP: requested from the tray (" + (ours ? "started by this launcher" : "attached") + ")");
            Thread t = new Thread(delegate()
            {
                string how;
                try { how = server.StopServer(); }
                catch (Exception ex) { how = ""; log.Line("STOP failed: " + ex); }
                try { ui.BeginInvoke(new MethodInvoker(delegate { Stopped(how, ours); })); } catch (Exception) { }
            });
            t.IsBackground = true;
            t.Start();
        }

        void Stopped(string how, bool ours)
        {
            if (how.Length == 0)
            {
                string text = ours
                    ? "The Line could not be stopped: port " + server.Port + " is still in use after the clean stop and the hard stop."
                    : "The Line could not be stopped: it did not end within 20 seconds. It was already running when this launcher started, so the launcher does not end it by force.";
                MessageBox.Show(text, "The Line", MessageBoxButtons.OK, MessageBoxIcon.Warning);
            }
            CloseEdge();
            Leave();
        }

        void Leave()
        {
            CloseSplash();
            quitting = true;
            try
            {
                second.Stop();
                if (pmenu != null) { pmenu.Close2(); pmenu.Dispose(); }
                if (presence != null) { presence.HideQuiet(); presence.Dispose(); }
            }
            catch (Exception) { }
            icon.Visible = false;
            icon.Dispose();
            ExitThread();
        }
    }

    // ------------------------------------------------------------------ entry

    static class Program
    {
        static string AppDir()
        {
            return Path.GetDirectoryName(Path.GetFullPath(Application.ExecutablePath));
        }

        static string FolderKey(string dir)
        {
            using (SHA1 sha = SHA1.Create())
            {
                byte[] h = sha.ComputeHash(Encoding.UTF8.GetBytes(dir.TrimEnd('\\').ToLowerInvariant()));
                StringBuilder sb = new StringBuilder();
                for (int i = 0; i < 8; i++) sb.Append(h[i].ToString("x2"));
                return sb.ToString();
            }
        }

        static string LauncherVersion()
        {
            return System.Reflection.Assembly.GetExecutingAssembly().GetName().Version.ToString();
        }

        // x.y.z, the same text as VERSION in server.py (build.cmd makes the assembly version x.y.z.0 from it).
        public static string AppVersion()
        {
            Version v = System.Reflection.Assembly.GetExecutingAssembly().GetName().Version;
            return v.Major + "." + v.Minor + "." + v.Build;
        }

        // The value after a flag such as --install-root, or null.
        static string Arg(string[] args, string flag)
        {
            for (int i = 0; i < args.Length - 1; i++) if (args[i] == flag) return args[i + 1];
            return null;
        }

        [STAThread]
        static int Main(string[] args)
        {
            Dpi.Init();   // before any window, the self-test's included
            for (int i = 0; i < args.Length; i++)
            {
                if (args[i] == "--selftest") return SelfTest(args, i);
                if (args[i] == "--selftest-child") return SelfTestChild(args, i);
                if (args[i] == "--selftest-installed") return SelfTestInstalled(args, i);
            }
            bool tray = Array.IndexOf(args, "--tray") >= 0;
            bool noShortcut = Array.IndexOf(args, "--no-shortcut") >= 0;
            return RunApp(tray, Arg(args, "--install-root"), Arg(args, "--data-root"), noShortcut);
        }

        static int RunApp(bool tray, string installRoot, string dataRoot, bool noShortcut)
        {
            string error;
            Layout layout = Layout.Resolve(AppDir(), installRoot, dataRoot, out error);
            if (layout == null)
            {
                try
                {
                    Log early = new Log(Path.Combine(Path.GetFullPath(dataRoot ?? Layout.DefaultDataRoot()), @"local\winapp.log"), false, false);
                    early.Line("ERROR: " + error);
                }
                catch (Exception) { }
                MessageBox.Show(error, "The Line", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 1;
            }
            string runCommand = "\"" + Application.ExecutablePath + "\" --tray";
            if (layout.Installed)
            {
                bool elsewhere = layout.CopySelf(Application.ExecutablePath);
                string installed = layout.InstalledExe;
                if (File.Exists(installed))
                {
                    runCommand = "\"" + installed + "\" --tray" +
                                 (installRoot != null ? " --install-root \"" + Path.GetFullPath(installRoot) + "\"" : "") +
                                 (dataRoot != null ? " --data-root \"" + Path.GetFullPath(dataRoot) + "\"" : "");
                }
                if (elsewhere && !noShortcut && File.Exists(installed))
                {
                    string lnk = Layout.RealStartMenuShortcut();
                    try
                    {
                        Layout.MakeShortcut(lnk, installed, layout.InstallRoot);
                        layout.Notes.Add("Start menu shortcut " + lnk + " -> " + installed);
                    }
                    catch (Exception ex) { layout.Notes.Add("the Start menu shortcut could not be made: " + ex.Message); }
                }
                else if (noShortcut) layout.Notes.Add("--no-shortcut: no Start menu shortcut");
            }
            string dir = layout.DataDir;
            string key = FolderKey(dir);
            Log log = new Log(Path.Combine(layout.LocalDir, "winapp.log"), false, false);
            foreach (string n in layout.Notes) log.Line(n);
            bool created;
            // Both instances create-or-open the same event, so there is no window where the second cannot find it.
            EventWaitHandle openSignal = new EventWaitHandle(false, EventResetMode.AutoReset, @"Local\TheLine.Open." + key);
            Mutex single = new Mutex(true, @"Local\TheLine.Single." + key, out created);
            if (!created)
            {
                if (!tray) openSignal.Set();
                return 0;
            }
            try
            {
                log.Line("launcher " + LauncherVersion() + " " + (tray ? "--tray " : "") + "started");
                Application.EnableVisualStyles();
                Application.SetCompatibleTextRenderingDefault(false);
                Server server = new Server(layout.ProgramDir, layout.DataDir, layout.Installed, log);
                TrayApp app = new TrayApp(server, log, openSignal, !tray, runCommand);   // tray icon first, then the server
                Application.Run(app);
                log.Line("launcher exited");
                return app.ExitCode;
            }
            catch (Exception ex)
            {
                log.Line("launcher crashed: " + ex);
                MessageBox.Show("The Line launcher stopped: " + ex.Message, "The Line", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return 1;
            }
            finally
            {
                single.ReleaseMutex();
                single.Close();
            }
        }

        // ---------------------------------------------------------------- headless self-test

        static string ChildMarker(string dir)
        {
            return Path.Combine(dir, @"local\winapp_selftest_child.txt");
        }

        // Used only by --selftest: start the server like the app does, write what was started, exit at once.
        // The parent then checks the server outlived this process (the tray "Quit" promise).
        static int SelfTestChild(string[] args, int at)
        {
            if (at + 1 >= args.Length) return 2;
            string dir = Path.GetFullPath(args[at + 1]);
            Log log = new Log(Path.Combine(dir, @"local\winapp_selftest.log"), false, false);
            try
            {
                Server server = new Server(dir, log);
                string error;
                log.Line("child launcher pid " + Process.GetCurrentProcess().Id + ": start the server, then exit without stopping it");
                if (!server.Ensure(out error)) return 1;
                if (!server.StartedByUs) return 3;
                File.WriteAllText(ChildMarker(dir), server.RootPid + " " + server.RootStart.Ticks, new UTF8Encoding(false));
                log.Line("child launcher exits now; it leaves cmd.exe pid " + server.RootPid + " and its tree running");
                return 0;
            }
            catch (Exception ex)
            {
                log.Line("child launcher crashed: " + ex);
                return 1;
            }
        }

        static void SurviveCheck(string dir, Log log, ref int pass, ref int fail)
        {
            string marker = ChildMarker(dir);
            try { File.Delete(marker); } catch (Exception) { }
            ProcessStartInfo psi = new ProcessStartInfo(Application.ExecutablePath, "--selftest-child \"" + dir.TrimEnd('\\') + "\"");
            psi.UseShellExecute = false;
            psi.CreateNoWindow = true;
            int childPid;
            int exit = -1;
            bool done;
            using (Process c = Process.Start(psi))
            {
                childPid = c.Id;
                done = c.WaitForExit(60000);
                if (done) exit = c.ExitCode;
            }
            Check(log, done && exit == 0, "a child launcher (pid " + childPid + ") started the server and exited (exit code " + exit + ")", ref pass, ref fail);
            int pid = 0;
            long ticks = 0;
            try
            {
                string[] parts = File.ReadAllText(marker).Trim().Split(' ');
                pid = int.Parse(parts[0]);
                ticks = long.Parse(parts[1]);
            }
            catch (Exception) { }
            try { File.Delete(marker); } catch (Exception) { }
            Server s = new Server(dir, log);
            s.LoadPort();
            if (pid == 0) { Check(log, false, "the child launcher said which process it started", ref pass, ref fail); return; }
            Thread.Sleep(1500);
            bool alive = Procs.SameAlive(pid, new DateTime(ticks));
            string version;
            bool answers = s.IsTheLine(out version);
            Check(log, alive && answers, "after the launcher that started it exited, cmd.exe pid " + pid + " is still alive and /api/state still answers (version " + version + "): no job object ends the server with the launcher", ref pass, ref fail);
            if (!alive) return;
            s.Adopt(pid, new DateTime(ticks));
            string how = s.StopServer();
            Check(log, how.Length > 0 && !s.Listening(), "stop the survivor: " + (how == "clean" ? "stopped by the clean route POST /api/shutdown" : how == "hard" ? "stopped by the HARD KILL (the clean route did not end it)" : "NOT stopped"), ref pass, ref fail);
            Check(log, !s.AnyStartedAlive(), "nothing the child launcher started is left", ref pass, ref fail);
        }

        static int SelfTest(string[] args, int at)
        {
            if (at + 1 >= args.Length) return 2;
            string dir = Path.GetFullPath(args[at + 1]);
            int portOverride = 0;
            for (int i = 0; i < args.Length - 1; i++)
            {
                if (args[i] == "--port") int.TryParse(args[i + 1], out portOverride);
            }
            Log log = new Log(Path.Combine(dir, @"local\winapp_selftest.log"), true, true);
            int pass = 0, fail = 0;
            try
            {
                log.Line("The Line launcher " + LauncherVersion() + " self-test (headless: no window, no tray, no message box, no Edge)");
                SplashCheck(dir, log, ref pass, ref fail);
                PresenceCheck(dir, log, ref pass, ref fail);
                Server server = new Server(dir, log);
                server.LoadPort();
                if (portOverride > 0 && portOverride != server.Port)
                {
                    log.Line("FAIL  --port " + portOverride + " differs from config.json port " + server.Port + " (the server uses config.json)");
                    return 1;
                }
                bool attachedAtStart = server.Listening();
                log.Line("before: port " + server.Port + (attachedAtStart ? " is listening" : " is free"));

                if (!attachedAtStart) SurviveCheck(dir, log, ref pass, ref fail);
                else log.Line("SKIP  survive check (the port was already in use: this self-test starts nothing)");

                string error;
                bool ok = server.Ensure(out error);
                Check(log, ok, "start or attach" + (ok ? "" : ": " + error), ref pass, ref fail);
                if (ok)
                {
                    Check(log, server.StartedByUs == !attachedAtStart,
                          server.StartedByUs ? "mode: STARTED the server (nothing answered before)"
                                             : "mode: ATTACHED (a server already answered; not started here)", ref pass, ref fail);
                    string body;
                    int code = server.Probe(out body);
                    Check(log, code == 200, "GET " + server.Url + " -> HTTP " + code, ref pass, ref fail);
                    string version;
                    bool line = server.IsTheLine(out version);
                    Check(log, line, "attach identity: GET " + server.Url + "api/state -> HTTP 200 with version " + version, ref pass, ref fail);

                    // Attach logic: a second launcher now would find the port answering and attach, not start.
                    bool wasStarted = server.StartedByUs;
                    Server second = new Server(dir, log);
                    second.LoadPort();
                    bool wouldAttach = second.Listening() && second.IsTheLine();
                    Check(log, wouldAttach, "probe again: a second launcher would ATTACH (/api/state answers as The Line), not start another server", ref pass, ref fail);
                    if (wasStarted) ForeignCheck(dir, server.Port, log, ref pass, ref fail);
                    else log.Line("SKIP  own-server proof (the server was already running: this self-test only checks a server it started)");

                    if (wasStarted)
                    {
                        string how = server.StopServer();
                        Check(log, how.Length > 0, "stop what this launcher started: " + (how == "clean" ? "stopped by the clean route POST /api/shutdown" : how == "hard" ? "stopped by the HARD KILL (the clean route did not end it)" : "NOT stopped"), ref pass, ref fail);
                        Check(log, !server.Listening(), "after stop: port " + server.Port + " is not listening", ref pass, ref fail);
                        Check(log, !server.AnyStartedAlive(), "after stop: no process this launcher started is left", ref pass, ref fail);
                    }
                    else
                    {
                        log.Line("attached: this self-test does not stop a server it did not start");
                        Thread.Sleep(500);
                        Check(log, server.IsTheLine(), "the server this launcher did NOT start still answers (left running)", ref pass, ref fail);
                    }
                }
                string iroot = Arg(args, "--install-root"), droot = Arg(args, "--data-root");
                if (iroot != null && droot != null) InstalledCheck(dir, Path.GetFullPath(iroot), Path.GetFullPath(droot), server.Port, log, ref pass, ref fail);
                else log.Line("SKIP  installed layout (give --install-root <folder> and --data-root <folder> after --selftest; the real folders are never used by the self-test)");
            }
            catch (Exception ex)
            {
                log.Line("FAIL  self-test crashed: " + ex);
                fail++;
            }
            log.Line(string.Format("{0} of {1} checks passed{2}", pass, pass + fail, fail == 0 ? "" : " - SELFTEST FAILED"));
            return fail == 0 ? 0 : 1;
        }

        static List<string> Listing(string dir)
        {
            List<string> l = new List<string>();
            if (!Directory.Exists(dir)) return l;
            foreach (string p in Directory.GetFileSystemEntries(dir, "*", SearchOption.AllDirectories))
                l.Add(p.Substring(dir.Length).TrimStart('\\') + (Directory.Exists(p) ? "\\" : ""));
            l.Sort(StringComparer.OrdinalIgnoreCase);
            return l;
        }

        static string ShortcutStamp(string lnk)
        {
            return File.Exists(lnk) ? "exists, written " + File.GetLastWriteTimeUtc(lnk).Ticks : "absent";
        }

        // The installed layout, with scratch folders only: a COPY of this exe in an otherwise empty folder (no server.py
        // next to it) runs twice as "--selftest-installed". The first run extracts (when the program folder is new), the
        // second must not. The real Start menu shortcut must be untouched; a shortcut is made only into a scratch folder.
        static void InstalledCheck(string dir, string iroot, string droot, int port, Log log, ref int pass, ref int fail)
        {
            log.Line("installed layout: install root " + iroot + ", data root " + droot + " (scratch folders given on the command line)");
            Server probe = new Server(dir, log);
            probe.Port = port;
            if (probe.Listening())
            {
                Check(log, false, "installed layout: port " + port + " must be free for this part", ref pass, ref fail);
                return;
            }
            string realLnk = Layout.RealStartMenuShortcut();
            string lnkBefore = ShortcutStamp(realLnk);

            // the shortcut code, into a scratch folder
            string lnkDir = Path.Combine(dir, @"local\selftest_shortcut");
            string lnk = Path.Combine(lnkDir, "The Line.lnk");
            try
            {
                try { File.Delete(lnk); } catch (Exception) { }
                Layout.MakeShortcut(lnk, Application.ExecutablePath, dir);
                string target = Layout.ShortcutTarget(lnk);
                Check(log, string.Equals(target, Application.ExecutablePath, StringComparison.OrdinalIgnoreCase),
                      "shortcut code: " + lnk + " made in a scratch folder points at " + target, ref pass, ref fail);
            }
            catch (Exception ex) { Check(log, false, "shortcut code: " + ex.Message, ref pass, ref fail); }

            // the downloaded exe: a copy in an otherwise empty folder
            string dl = Path.Combine(dir, @"local\selftest_download_" + DateTime.Now.Ticks);
            Directory.CreateDirectory(dl);
            string copy = Path.Combine(dl, "The Line.exe");
            File.Copy(Application.ExecutablePath, copy);
            Directory.CreateDirectory(droot);
            // the test writes the data folder's config first: this port, the company accounts off
            File.WriteAllText(Path.Combine(droot, "config.json"),
                              "{\"port\": " + port + ", \"accounts_off\": [\"openai\", \"anthropic\"]}", new UTF8Encoding(false));
            string logPath = Path.Combine(dir, @"local\winapp_selftest.log");
            for (int run = 1; run <= 2; run++)
            {
                ProcessStartInfo psi = new ProcessStartInfo(copy, "--selftest-installed \"" + logPath + "\" --run " + run +
                    " --port " + port + " --install-root \"" + iroot + "\" --data-root \"" + droot + "\"");
                psi.UseShellExecute = false;
                psi.CreateNoWindow = true;
                psi.WorkingDirectory = dl;
                int exit = -1;
                bool done;
                using (Process c = Process.Start(psi))
                {
                    done = c.WaitForExit(120000);
                    if (done) exit = c.ExitCode;
                    else { try { c.Kill(); } catch (Exception) { } }
                }
                Check(log, done && exit == 0, "installed layout run " + run + " of the downloaded copy: every check passed (exit code " + exit + ")", ref pass, ref fail);
            }
            List<string> left = Listing(dl);
            Check(log, left.Count == 1 && left[0] == "The Line.exe", "nothing new appeared next to the downloaded exe: " + string.Join(", ", left.ToArray()), ref pass, ref fail);
            string lnkAfter = ShortcutStamp(realLnk);
            Check(log, lnkAfter == lnkBefore, "the real Start menu shortcut " + realLnk + " is untouched (" + lnkBefore + " / " + lnkAfter + ")", ref pass, ref fail);
            Check(log, !probe.Listening(), "after the installed runs: port " + port + " is not listening", ref pass, ref fail);
            try { Directory.Delete(dl, true); } catch (Exception) { }
        }

        // Run by InstalledCheck in the copied exe. Logs into the parent's log; the exit code is the number of FAILs.
        static int SelfTestInstalled(string[] args, int at)
        {
            if (at + 1 >= args.Length) return 2;
            Log log = new Log(args[at + 1], false, false);
            string runText = Arg(args, "--run") ?? "1";
            string iroot = Arg(args, "--install-root"), droot = Arg(args, "--data-root");
            int port;
            int.TryParse(Arg(args, "--port") ?? "0", out port);
            int pass = 0, fail = 0;
            string exeDir = AppDir();
            string pre = "installed run " + runText + ": ";
            try
            {
                if (iroot == null || droot == null) { log.Line("FAIL  " + pre + "--install-root and --data-root are required"); return 1; }
                List<string> exeBefore = Listing(exeDir);
                string error;
                Layout l = Layout.Resolve(exeDir, iroot, droot, out error);
                foreach (string n in (l != null ? l.Notes : new List<string>())) log.Line(pre + n);
                if (l == null) { Check(log, false, pre + "layout: " + error, ref pass, ref fail); return fail; }
                Check(log, l.Installed && l.ProgramDir == Path.Combine(Path.GetFullPath(iroot), "app-" + AppVersion()) && l.DataDir == Path.GetFullPath(droot),
                      pre + "INSTALLED layout (no server.py next to " + exeDir + "): program folder " + l.ProgramDir, ref pass, ref fail);
                if (runText == "1") log.Line(pre + (l.Extracted ? "the program folder was extracted" : "the program folder was already complete (this install root was used before)"));
                else Check(log, !l.Extracted, pre + "the second run did NOT extract again", ref pass, ref fail);
                int count;
                string differs = Layout.VerifyAgainstEmbedded(l.ProgramDir, out count);
                Check(log, differs == null && File.Exists(Path.Combine(l.ProgramDir, "server.py")) && File.Exists(Path.Combine(l.ProgramDir, "index.html")),
                      pre + "the program folder is complete: " + count + " files match the embedded manifest" + (differs == null ? "" : " - it " + differs), ref pass, ref fail);
                bool elsewhere = l.CopySelf(Application.ExecutablePath);
                foreach (string n in l.Notes) if (n.IndexOf("copied") >= 0 || n.IndexOf("same exe") >= 0 || n.IndexOf("could not be copied") >= 0) log.Line(pre + n);
                Check(log, elsewhere && File.Exists(l.InstalledExe) && Layout.Sha256(l.InstalledExe) == Layout.Sha256(Application.ExecutablePath),
                      pre + "this exe is copied to " + l.InstalledExe + " (no shortcut: the self-test never makes a real one)", ref pass, ref fail);

                Server s = new Server(l.ProgramDir, l.DataDir, true, log);
                s.LoadPort();
                if (s.Port != port) { Check(log, false, pre + "config.json in the data root says port " + s.Port + ", not " + port, ref pass, ref fail); return fail; }
                bool ok = s.Ensure(out error);
                Check(log, ok && s.StartedByUs, pre + "the server STARTED from the program folder" + (ok ? "" : ": " + error), ref pass, ref fail);
                if (!ok) return fail;
                string version;
                bool line = s.IsTheLine(out version);
                Check(log, line && version == AppVersion(), pre + "/api/state answers with version " + version + " (this exe: " + AppVersion() + ")", ref pass, ref fail);
                List<string> data = Listing(l.DataDir);
                bool dataOk = data.Contains("config.json") && data.Contains("room\\") && data.Contains("local\\") && data.Contains("local\\page_token") && data.Contains("room\\msgs\\");
                bool progClean = !File.Exists(Path.Combine(l.ProgramDir, "config.json")) && !Directory.Exists(Path.Combine(l.ProgramDir, "room")) && !Directory.Exists(Path.Combine(l.ProgramDir, "local"));
                Check(log, dataOk && progClean, pre + "the data (config.json, room\\, local\\) is under the data root only; the program folder has none of it", ref pass, ref fail);
                string how = s.StopServer();
                Check(log, how == "clean", pre + "stop: " + (how == "clean" ? "by the clean route POST /api/shutdown" : how == "hard" ? "by the HARD KILL" : "NOT stopped"), ref pass, ref fail);
                if (how != "clean" && s.StartedByUs) { string d; s.HardStop(out d); }
                Check(log, !s.Listening() && !s.AnyStartedAlive(), pre + "port " + port + " is free and nothing this run started is left", ref pass, ref fail);
                List<string> exeAfter = Listing(exeDir);
                Check(log, string.Join("|", exeAfter.ToArray()) == string.Join("|", exeBefore.ToArray()), pre + "nothing new next to the exe in " + exeDir, ref pass, ref fail);
            }
            catch (Exception ex)
            {
                log.Line("FAIL  " + pre + "crashed: " + ex);
                fail++;
            }
            log.Line(pre + pass + " of " + (pass + fail) + " checks passed");
            return fail;
        }

        // The start window's painting, rendered off-screen into bitmaps (no window is created): local\winapp_splash_0.png,
        // _50.png and _100.png. Each must exist with more than one colour; the lime line must grow with the progress.
        static void SplashCheck(string dir, Log log, ref int pass, ref int fail)
        {
            int[] steps = { 0, 50, 100 };
            int[] lime = new int[steps.Length];
            for (int i = 0; i < steps.Length; i++)
            {
                string path = Path.Combine(dir, @"local\winapp_splash_" + steps[i] + ".png");
                string status = steps[i] < 100 ? "Starting The Line" : "Opening the room";
                int colours = 0;
                try
                {
                    Directory.CreateDirectory(Path.GetDirectoryName(path));
                    try { File.Delete(path); } catch (Exception) { }
                    using (Bitmap bmp = new Bitmap(SplashArt.W, SplashArt.H, PixelFormat.Format32bppArgb))
                    {
                        using (Graphics g = Graphics.FromImage(bmp))
                        {
                            SplashArt.Paint(g, bmp.Size, steps[i] / 100f, status);
                        }
                        bmp.Save(path, ImageFormat.Png);
                    }
                    using (Bitmap back = new Bitmap(path))
                    {
                        HashSet<int> seen = new HashSet<int>();
                        for (int y = 0; y < back.Height; y++)
                        {
                            for (int x = 0; x < back.Width; x++)
                            {
                                Color c = back.GetPixel(x, y);
                                seen.Add(c.ToArgb());
                                if (c.G > 200 && c.R > 140 && c.B < 60) lime[i]++;
                            }
                        }
                        colours = seen.Count;
                    }
                }
                catch (Exception ex)
                {
                    log.Line("start window render " + steps[i] + "% failed: " + ex.Message);
                }
                Check(log, File.Exists(path) && colours > 1,
                      "start window painted off-screen at " + steps[i] + "% (\"" + status + "\"): " + path + ", " + colours + " colours, " + lime[i] + " lime pixels", ref pass, ref fail);
            }
            Check(log, lime[0] == 0 && lime[1] > 0 && lime[2] > lime[1],
                  "the lime line draws itself: " + lime[0] + " / " + lime[1] + " / " + lime[2] + " lime pixels at 0 / 50 / 100%", ref pass, ref fail);
        }

        // ---------------------------------------------------------------- the desktop button, off-screen (0.15.0)

        static string PeekJson(string desk, string mac, bool voice, string newAi)
        {
            return "{\"version\": \"" + AppVersion() + "\", \"machine\": \"DESK\", \"setup_needed\": false, \"members\": [" +
                   "{\"id\": \"desk\", \"name\": \"Claude (DESK)\", \"machine\": \"DESK\", \"state\": \"" + desk + "\"}, " +
                   "{\"id\": \"mac\", \"name\": \"Claude (LAPTOP)\", \"machine\": \"LAPTOP\", \"state\": \"" + mac + "\"}, " +
                   "{\"id\": \"far\", \"name\": \"Far\", \"machine\": \"OTHER\", \"state\": \"unknown\"}], " +
                   "\"voice\": {\"on\": " + (voice ? "true" : "false") + ", \"status\": \"" + (voice ? "listening" : "off") + "\"}, " +
                   "\"messages\": 9, \"newest\": \"20261203T200008000Z-DESK-00000008.json\", " +
                   "\"newest_ai\": {\"file\": \"20261203T200007000Z-DESK-00000007.json\", \"from\": \"desk\", \"name\": \"Claude (DESK)\", " +
                   "\"ts\": \"2026-12-03T20:00:07.000Z\", \"text\": \"It checks once a second: when a full-screen app is in front of the monitor it sits on, it hides, and it never takes the keyboard.\"}, " +
                   "\"new_ai_after\": " + newAi + ", \"settings\": {\"notify\": false, \"motion\": true, \"presence\": true, \"presence_pos\": null}}";
        }

        // Counts pixels of one colour family with enough alpha to be seen.
        static int CountColour(Bitmap b, string which)
        {
            int n = 0;
            for (int y = 0; y < b.Height; y++)
            {
                for (int x = 0; x < b.Width; x++)
                {
                    Color c = b.GetPixel(x, y);
                    if (c.A < 200) continue;
                    if (which == "lime" && c.G > 200 && c.R > 140 && c.R < 230 && c.B < 90) n++;
                    else if (which == "red" && c.R > 220 && c.G < 130 && c.B < 110) n++;
                    else if (which == "amber" && c.R > 220 && c.G > 140 && c.G < 205 && c.B < 90) n++;
                }
            }
            return n;
        }

        static int Colours(Bitmap b)
        {
            HashSet<int> seen = new HashSet<int>();
            for (int y = 0; y < b.Height; y++) for (int x = 0; x < b.Width; x++) seen.Add(b.GetPixel(x, y).ToArgb());
            return seen.Count;
        }

        // The ring's mapping from /api/peek, the button in each state and the menu, painted into bitmaps (no window), plus
        // one contact sheet. Then the full-screen check runs once for real (it only reads window state).
        static void PresenceCheck(string dir, Log log, ref int pass, ref int fail)
        {
            DateTime now = DateTime.Now;
            Dictionary<string, DateTime> ws = new Dictionary<string, DateTime>();
            Func<string, RingModel> map = delegate(string json) { return RingMap.From(PeekInfo.Parse(json), ws, now); };

            RingModel idle0 = map(PeekJson("idle", "off", false, "0"));
            Check(log, idle0.Kind == RingKind.Idle && idle0.NewCount == 0 && RingMap.Centre(idle0) == "",
                  "ring: members idle / off / unknown, Voice off, 0 new -> idle, empty centre (" + idle0.Kind + ", \"" + RingMap.Centre(idle0) + "\")", ref pass, ref fail);
            RingModel idle3 = map(PeekJson("idle", "idle", false, "3"));
            Check(log, idle3.Kind == RingKind.Idle && idle3.NewCount == 3 && RingMap.Centre(idle3) == "3" && idle3.Label == "NEW",
                  "ring: new_ai_after 3 -> idle with \"3\" in the centre (" + idle3.Kind + ", " + idle3.NewCount + ")", ref pass, ref fail);
            RingModel first = map(PeekJson("working", "idle", false, "0"));
            bool tracked = ws.ContainsKey("desk") && ws["desk"] == now;
            Check(log, first.Kind == RingKind.Working && first.Seconds == 0 && tracked,
                  "ring: a member first seen working -> working at 0 s, and this launcher notes when it saw it (" + first.Seconds + " s)", ref pass, ref fail);
            ws["desk"] = now.AddSeconds(-12.6);
            RingModel work12 = map(PeekJson("working", "idle", false, "0"));
            Check(log, work12.Kind == RingKind.Working && work12.Seconds == 12 && RingMap.Centre(work12) == "12" && work12.Label == "ANSWERING" && work12.Line == "Claude (DESK) is answering",
                  "ring: working since 12.6 s -> \"12\" (plain seconds, as on the Mac) over ANSWERING, \"" + work12.Line + " " + work12.Sub + "\"", ref pass, ref fail);
            RingModel workMic = map(PeekJson("working", "idle", true, "0"));
            Check(log, workMic.Kind == RingKind.Working, "ring: working beats Voice on (" + workMic.Kind + ")", ref pass, ref fail);
            RingModel after = map(PeekJson("idle", "idle", false, "0"));
            Check(log, after.Kind == RingKind.Idle && ws.Count == 0, "ring: when nobody works any more the noted start is dropped (" + ws.Count + " left)", ref pass, ref fail);
            ws["desk"] = now.AddSeconds(-12.6);
            RingModel mic = map(PeekJson("idle", "idle", true, "0"));
            Check(log, mic.Kind == RingKind.Mic && RingMap.Centre(mic) == "MIC", "ring: Voice on -> MIC (" + mic.Kind + ")", ref pass, ref fail);
            RingModel problem = map(PeekJson("problem", "unavailable", false, "0"));
            Check(log, problem.Kind == RingKind.Problem && problem.Line == "Claude (DESK) has a problem",
                  "ring: problem beats unavailable -> problem (" + problem.Kind + ", \"" + problem.Line + "\")", ref pass, ref fail);
            RingModel unav = map(PeekJson("idle", "unavailable", false, "0"));
            Check(log, unav.Kind == RingKind.Unavailable && unav.Line == "Claude (LAPTOP) is unavailable",
                  "ring: unavailable -> amber (" + unav.Kind + ", \"" + unav.Line + "\")", ref pass, ref fail);
            RingModel down = RingMap.From(PeekInfo.Parse("<html>not The Line</html>"), ws, now);
            Check(log, down.Kind == RingKind.Problem && RingMap.Centre(down) == "!" && down.Line == "The Line is not answering" && ws.Count == 0,
                  "ring: an answer that is not a peek -> \"" + down.Line + "\" (full red with \"!\"), nothing invented", ref pass, ref fail);
            PeekInfo parsed = PeekInfo.Parse("{\"version\": \"0.15.0\", \"machine\": \"DESK\", \"members\": [], \"voice\": {\"on\": false}, \"newest\": null, " +
                                             "\"newest_ai\": null, \"new_ai_after\": null, \"settings\": {\"notify\": true, \"motion\": false, \"presence\": false, " +
                                             "\"presence_pos\": {\"x\": -40, \"y\": 12}}}");
            RingModel empty = RingMap.From(parsed, ws, now);
            Check(log, parsed.Ok && parsed.Notify && !parsed.Motion && !parsed.Presence && parsed.HasPos && parsed.PosX == -40 && parsed.PosY == 12
                       && parsed.Newest == null && parsed.NewAi == -1 && parsed.NewestAiName == "" && empty.Kind == RingKind.Idle && empty.NewCount == 0,
                  "peek parse: settings notify / motion / presence / presence_pos read as sent; an empty room and new_ai_after null give idle with no count", ref pass, ref fail);
            PeekInfo rOn = PeekInfo.Parse("{\"version\": \"1.1.3\", \"members\": [], \"relay\": {\"on\": true, \"problem\": false}}");
            PeekInfo rBad = PeekInfo.Parse("{\"version\": \"1.1.3\", \"members\": [], \"relay\": {\"on\": true, \"problem\": true}}");
            PeekInfo rOld = PeekInfo.Parse("{\"version\": \"1.1.2\", \"members\": []}");
            Check(log, rOn.RelayOn && !rOn.RelayProblem && rBad.RelayOn && rBad.RelayProblem && !rOld.RelayOn && !rOld.RelayProblem,
                  "peek parse: relay {on, problem} read as sent (SYNC LIVE / SYNC ERROR); a server before 1.1.3 without it reads as off", ref pass, ref fail);

            // the button in each state, at 3x so the file is readable (the sheet shows the real size too)
            string[] names = { "idle", "new3", "working12", "problem", "offline", "unavailable", "mic" };
            RingModel[] models = { idle0, idle3, work12, problem, down, unav, mic };
            string[] want = { "", "lime", "lime", "red", "red", "amber", "lime" };
            for (int i = 0; i < names.Length; i++)
            {
                string path = Path.Combine(dir, @"local\presence_button_" + names[i] + ".png");
                int colours = 0, hits = 0, lime = 0;
                try
                {
                    try { File.Delete(path); } catch (Exception) { }
                    using (Bitmap bmp = new Bitmap(RingArt.ButtonSize * 3, RingArt.ButtonSize * 3, PixelFormat.Format32bppArgb))
                    {
                        using (Graphics g = Graphics.FromImage(bmp))
                        {
                            g.Clear(Color.Transparent);
                            g.ScaleTransform(3, 3);
                            RingArt.PaintButtonNoClear(g, models[i], 0.5f, -1f);
                        }
                        bmp.Save(path, ImageFormat.Png);
                    }
                    using (Bitmap back = new Bitmap(path))
                    {
                        colours = Colours(back);
                        lime = CountColour(back, "lime");
                        hits = want[i].Length > 0 ? CountColour(back, want[i]) : 0;
                    }
                }
                catch (Exception ex) { log.Line("button render " + names[i] + " failed: " + ex.Message); }
                bool ok = File.Exists(path) && colours > 1 && (want[i].Length == 0 ? lime == 0 : hits > 0) && (want[i] == "red" || want[i] == "amber" ? lime == 0 : true);
                Check(log, ok, "desktop button painted off-screen, " + names[i] + ": " + path + ", " + colours + " colours, " +
                      (want[i].Length == 0 ? lime + " lime pixels (none wanted)" : hits + " " + want[i] + " pixels" + (want[i] == "lime" ? "" : ", " + lime + " lime")), ref pass, ref fail);
            }

            // the menu, idle (3 new) and working
            RingModel[] menuModels = { idle3, work12 };
            string[] menuNames = { "idle", "working" };
            for (int i = 0; i < 2; i++)
            {
                string path = Path.Combine(dir, @"local\presence_menu_" + menuNames[i] + ".png");
                int colours = 0, lime = 0;
                try
                {
                    try { File.Delete(path); } catch (Exception) { }
                    using (Bitmap bmp = new Bitmap(MenuArt.Total, MenuArt.TotalH, PixelFormat.Format32bppArgb))
                    {
                        using (Graphics g = Graphics.FromImage(bmp)) MenuArt.Paint(g, SampleMenu(), menuModels[i], 0.5f, -1f);
                        bmp.Save(path, ImageFormat.Png);
                    }
                    using (Bitmap back = new Bitmap(path)) { colours = Colours(back); lime = CountColour(back, "lime"); }
                }
                catch (Exception ex) { log.Line("menu render " + menuNames[i] + " failed: " + ex.Message); }
                Check(log, File.Exists(path) && colours > 50 && lime > 300, "menu painted off-screen, " + menuNames[i] + ": " + path + ", " + colours + " colours, " + lime + " lime pixels", ref pass, ref fail);
            }

            // the travelling piece (answering has no fraction): gone at phase 0 (it left at the end, re-enters at the start),
            // on the left early in the lap, on the right late in it; the pulse ring adds lime once
            Func<RingModel, float, float, int[]> limeLR = delegate(RingModel rm, float ph, float pu)
            {
                using (Bitmap bmp = new Bitmap(RingArt.ButtonSize * 3, RingArt.ButtonSize * 3, PixelFormat.Format32bppArgb))
                {
                    using (Graphics g = Graphics.FromImage(bmp)) { g.Clear(Color.Transparent); g.ScaleTransform(3, 3); RingArt.PaintButtonNoClear(g, rm, ph, pu); }
                    int l = 0, r = 0;
                    for (int y = 0; y < bmp.Height; y++)
                        for (int x = 0; x < bmp.Width; x++)
                        {
                            Color c = bmp.GetPixel(x, y);
                            if (c.A >= 200 && c.G > 200 && c.R > 140 && c.R < 230 && c.B < 90) { if (x < bmp.Width / 2) l++; else r++; }
                        }
                    return new int[] { l, r };
                }
            };
            int[] p0 = limeLR(work12, 0f, -1f), p2 = limeLR(work12, 0.2f, -1f), p85 = limeLR(work12, 0.85f, -1f);
            Check(log, p0[0] + p0[1] == 0 && p2[0] > 3 * p2[1] && p85[1] > 3 * p85[0],
                  "dial: the answering piece travels the track: phase 0 " + (p0[0] + p0[1]) + " lime px (off the arc), 0.2 left/right " + p2[0] + "/" + p2[1] +
                  ", 0.85 left/right " + p85[0] + "/" + p85[1], ref pass, ref fail);
            int[] np = limeLR(idle3, 0.5f, -1f), pp = limeLR(idle3, 0.5f, 0.03f);
            Check(log, pp[0] + pp[1] > np[0] + np[1], "dial: the pulse ring draws (" + (np[0] + np[1]) + " lime px without, " + (pp[0] + pp[1]) + " during it)", ref pass, ref fail);

            // display scaling: DPI aware before any window, sizes scaled, the button's default place exactly centred
            Rectangle pb = Screen.PrimaryScreen.Bounds;
            Point dp = PresenceButton.DefaultPlace();
            int bw = PresenceButton.PxSize;
            Check(log, IsProcessDPIAware() && bw == Dpi.Px(RingArt.ButtonSize) && dp.X == pb.Left + (pb.Width - bw) / 2 && dp.Y == pb.Top + Dpi.Px(6),
                  "display scaling: process DPI aware " + IsProcessDPIAware() + ", scale " + Dpi.Scale.ToString("0.##", System.Globalization.CultureInfo.InvariantCulture) +
                  " (" + (int)Math.Round(Dpi.Scale * 96) + " DPI), button " + bw + " px, default place " + dp.X + "," + dp.Y + " on primary " + pb.Width + "x" + pb.Height +
                  " at " + pb.Left + "," + pb.Top + " (centred: x = left + (width - " + bw + ") / 2, y = top + " + Dpi.Px(6) + ")", ref pass, ref fail);

            string sheet = Path.Combine(dir, @"local\presence_sheet.png");
            try
            {
                try { File.Delete(sheet); } catch (Exception) { }
                PaintSheet(sheet, idle3, work12, models, names);
                Check(log, File.Exists(sheet) && new FileInfo(sheet).Length > 10000, "contact sheet: " + sheet + " (button + open menu on #0A0A0A, labelled \"render, not a screenshot\")", ref pass, ref fail);
            }
            catch (Exception ex) { Check(log, false, "contact sheet: " + ex.Message, ref pass, ref fail); }

            try
            {
                string why;
                bool full = FullScreen.InFront(out why);
                Check(log, true, "full-screen check ran without error: " + (full ? "a full-screen app is in front (" + why + ")" : "nothing full-screen is in front"), ref pass, ref fail);
            }
            catch (Exception ex) { Check(log, false, "full-screen check: " + ex.Message, ref pass, ref fail); }
        }

        [DllImport("user32.dll")]
        static extern bool IsProcessDPIAware();

        // A stand-in on 127.0.0.1:5997 that answers GET /api/peek with HTTP 200 and a peek-like body but no "proof" (an
        // older The Line, or another program): with data folder A's key it must still be NOT ours.
        static void NoProofCheck(string dir, Log log, ref int pass, ref int fail)
        {
            const int port = 5997;
            System.Net.Sockets.TcpListener l = null;
            try { l = new System.Net.Sockets.TcpListener(IPAddress.Loopback, port); l.Start(); }
            catch (Exception ex) { Check(log, false, "own proof, no proof: could not listen on 127.0.0.1:" + port + " (" + ex.Message + ")", ref pass, ref fail); return; }
            string seen = "";
            System.Net.Sockets.TcpListener lis = l;
            Thread t = new Thread(delegate()
            {
                try
                {
                    using (System.Net.Sockets.TcpClient c = lis.AcceptTcpClient())
                    using (System.Net.Sockets.NetworkStream s = c.GetStream())
                    {
                        s.ReadTimeout = 3000;
                        StringBuilder req = new StringBuilder();
                        byte[] buf = new byte[2048];
                        while (req.ToString().IndexOf("\r\n\r\n") < 0)
                        {
                            int n = s.Read(buf, 0, buf.Length);
                            if (n <= 0) break;
                            req.Append(Encoding.ASCII.GetString(buf, 0, n));
                        }
                        seen = req.ToString().Split('\r')[0];
                        byte[] body = Encoding.UTF8.GetBytes("{\"state\": \"idle\", \"settings\": {\"presence\": true}}");
                        byte[] head = Encoding.ASCII.GetBytes("HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: " + body.Length + "\r\nConnection: close\r\n\r\n");
                        s.Write(head, 0, head.Length);
                        s.Write(body, 0, body.Length);
                    }
                }
                catch (Exception) { }
            });
            t.IsBackground = true;
            t.Start();
            string why;
            Server a = new Server(dir, dir, true, log);
            a.Port = port;
            bool ours = a.OwnsPort(out why);
            t.Join(4000);
            try { l.Stop(); } catch (Exception) { }
            Check(log, !ours && why.IndexOf("no proof") >= 0 && seen.StartsWith("GET /api/peek?nonce="),
                  "own proof: a stand-in on " + port + " answers peek with HTTP 200 but no proof -> NOT ours (" + why + "; it got \"" + (seen.Length > 30 ? seen.Substring(0, 30) + "..." : seen) + "\")", ref pass, ref fail);
        }

        // "Is this my own server" against the server this self-test started on <dir> (data folder A): once with A's key
        // (ours), once with a data folder B that holds another key (not ours), once with a data folder without a key
        // file (not ours). Then an installed-layout Ensure from B: it must refuse to attach, start nothing and write
        // nothing into B. Last, the "another The Line" window painted off-screen into local\another_line.png.
        static void ForeignCheck(string dir, int port, Log log, ref int pass, ref int fail)
        {
            string why;
            Server a = new Server(dir, dir, true, log);
            a.Port = port;
            bool oursA = a.OwnsPort(out why);
            Check(log, oursA, "own proof: GET /api/peek?nonce=<32 hex> with data folder A's key file -> ours (" + why + ")", ref pass, ref fail);

            string stamp = DateTime.Now.Ticks.ToString();
            string b = Path.Combine(dir, @"local\selftest_other_data_" + stamp);
            Directory.CreateDirectory(Path.Combine(b, "local"));
            byte[] kb = new byte[24];
            using (RandomNumberGenerator rng = RandomNumberGenerator.Create()) rng.GetBytes(kb);
            File.WriteAllText(Path.Combine(b, @"local\page_token"), Convert.ToBase64String(kb).Replace('+', '-').Replace('/', '_').TrimEnd('='), new UTF8Encoding(false));
            File.WriteAllText(Path.Combine(b, "config.json"), "{\"port\": " + port + ", \"accounts_off\": [\"openai\", \"anthropic\"]}", new UTF8Encoding(false));
            Server sb = new Server(dir, b, true, log);
            sb.Port = port;
            bool oursB = sb.OwnsPort(out why);
            Check(log, !oursB && why.IndexOf("does not match") >= 0, "own proof: a data folder B with a different key -> NOT ours (" + why + ")", ref pass, ref fail);

            string cdir = Path.Combine(dir, @"local\selftest_nokey_data_" + stamp);
            Directory.CreateDirectory(cdir);
            Server sc = new Server(dir, cdir, true, log);
            sc.Port = port;
            bool oursC = sc.OwnsPort(out why);
            Check(log, !oursC && why.IndexOf("no key file") >= 0, "own proof: a data folder with no key file -> NOT ours (" + why + ")", ref pass, ref fail);
            NoProofCheck(dir, log, ref pass, ref fail);

            List<string> before = Listing(b);
            string err;
            bool ok = sb.Ensure(out err);
            List<string> after = Listing(b);
            Check(log, ok && sb.Foreign && !sb.StartedByUs && string.Join("|", after.ToArray()) == string.Join("|", before.ToArray()) && a.IsTheLine(),
                  "installed launcher on data folder B: refuses to attach to A's server (Foreign " + sb.Foreign + "), starts nothing (" + !sb.StartedByUs +
                  "), writes nothing into B (" + string.Join(", ", after.ToArray()) + "), A's server still answers", ref pass, ref fail);

            string png = Path.Combine(dir, @"local\another_line.png");
            int colours = 0, lime = 0;
            try
            {
                try { File.Delete(png); } catch (Exception) { }
                using (Bitmap bmp = new Bitmap(ForeignArt.W * 2, ForeignArt.H * 2, PixelFormat.Format32bppArgb))
                {
                    using (Graphics g = Graphics.FromImage(bmp)) { g.ScaleTransform(2, 2); ForeignArt.Paint(g, port, ""); }
                    bmp.Save(png, ImageFormat.Png);
                }
                using (Bitmap back = new Bitmap(png)) { colours = Colours(back); lime = CountColour(back, "lime"); }
            }
            catch (Exception ex) { log.Line("another-window render failed: " + ex.Message); }
            Check(log, File.Exists(png) && colours > 50 && lime > 500, "\"another The Line\" window painted off-screen at 2x: " + png + ", " + colours + " colours, " + lime + " lime pixels", ref pass, ref fail);
        }

        static MenuData SampleMenu()
        {
            MenuData d = new MenuData();
            d.Version = AppVersion();
            d.Machine = "DESK";
            d.NewestName = "Claude (DESK)";
            d.NewestText = "It checks once a second: when a full-screen app is in front of the monitor it sits on, it hides, and it never takes the keyboard.";
            d.Notify = false;
            d.Motion = true;
            d.RelayOn = true;
            return d;
        }

        static void PaintSheet(string path, RingModel idle3, RingModel work12, RingModel[] models, string[] names)
        {
            const int W = 1340, H = 716;
            using (Bitmap bmp = new Bitmap(W, H, PixelFormat.Format32bppArgb))
            {
                using (Graphics g = Graphics.FromImage(bmp))
                using (Font title = new Font("Segoe UI Semibold", 18f, FontStyle.Regular, GraphicsUnit.Pixel))
                using (Font mono = new Font("Consolas", 11f, FontStyle.Regular, GraphicsUnit.Pixel))
                using (SolidBrush text = new SolidBrush(RingArt.Text))
                {
                    g.SmoothingMode = SmoothingMode.AntiAlias;
                    g.TextRenderingHint = TextRenderingHint.AntiAliasGridFit;
                    g.Clear(RingArt.Bg);
                    g.DrawString("The Line " + AppVersion() + ": the desktop button and its menu, the 270 degree dial", title, text, 24, 18);
                    RingArt.Spaced(g, "RENDER, NOT A SCREENSHOT  ·  BUTTON + MENU AT 100 % ON THE LEFT, EACH BUTTON STATE AT 3X ON THE RIGHT  ·  ANSWERING DRAWN AT HALF A LAP", mono, RingArt.Lime, 24, 48, 1.4f, false);
                    int[] menuX = { 24, 24 + MenuArt.Total + 16 };
                    RingModel[] ms = { idle3, work12 };
                    string[] caps = { "IDLE, 3 NEW: BUTTON + OPEN MENU", "ANSWERING 12 S: BUTTON + OPEN MENU" };
                    for (int i = 0; i < 2; i++)
                    {
                        int mx = menuX[i], bx = mx + MenuArt.Total / 2 - RingArt.ButtonSize / 2, by = 96;
                        RingArt.Spaced(g, caps[i], mono, RingArt.Muted, mx + MenuArt.M, 76, 1.4f, false);
                        GraphicsState st = g.Save();
                        g.TranslateTransform(bx, by);
                        RingArt.PaintButtonNoClear(g, ms[i], 0.5f, -1f);
                        g.Restore(st);
                        st = g.Save();
                        g.TranslateTransform(mx, by + RingArt.ButtonSize - MenuArt.M + 4);
                        MenuArt.PaintNoClear(g, SampleMenu(), ms[i], 0.5f, -1f);
                        g.Restore(st);
                    }
                    int gx = menuX[1] + MenuArt.Total + 28, gy = 96, cell = RingArt.ButtonSize * 3;
                    string[] labels = { "IDLE", "IDLE, 3 NEW", "ANSWERING 12 S", "PROBLEM", "NOT ANSWERING", "UNAVAILABLE", "VOICE ON" };
                    for (int i = 0; i < models.Length; i++)
                    {
                        int cx = gx + (i % 3) * (cell + 18), cy = gy + (i / 3) * (cell + 34);
                        GraphicsState st = g.Save();
                        g.TranslateTransform(cx, cy);
                        g.ScaleTransform(3, 3);
                        RingArt.PaintButtonNoClear(g, models[i], 0.5f, -1f);
                        g.Restore(st);
                        RingArt.Spaced(g, labels[i], mono, RingArt.Muted, cx + 12, cy + cell + 4, 1.4f, false);
                    }
                }
                bmp.Save(path, ImageFormat.Png);
            }
        }

        static void Check(Log log, bool ok, string what, ref int pass, ref int fail)
        {
            log.Line((ok ? "PASS  " : "FAIL  ") + what);
            if (ok) pass++; else fail++;
        }
    }
}
