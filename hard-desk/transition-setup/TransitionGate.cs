using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Linq;
using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;
using Microsoft.Win32;

internal static class TransitionGate
{
    internal static readonly JavaScriptSerializer Json = new JavaScriptSerializer { MaxJsonLength = 67108864, RecursionLimit = 32 };
    private static readonly string[] Products = { "hard", "soft" };
    private static readonly Regex Token = new Regex("^[A-Za-z0-9_-]{20,512}$");
    private static readonly Regex Digest = new Regex("^[a-f0-9]{64}$");
#if TRANSITION_QA
    private static string fixtureRoot;
#endif
    private static int startedPid;
    private static string fallbackSource;
    private static string fallbackProfile;
    private static bool keepLegacyRecords;
    private static string preservedAt;
    private sealed class Profile
    {
        public string credential { get; set; }
        public string kind { get; set; }
        public long uid { get; set; }
        public bool login_required { get; set; }
        public bool pending { get; set; }
        public bool password { get; set; }
    }
    private sealed class Reply
    {
        public bool ok { get; set; }
        public long actor_uid { get; set; }
        public string[] products { get; set; }
    }
    private sealed class ReceiptFile
    {
        public int schema { get; set; }
        public string owner { get; set; }
        public QueueEntry[] entries { get; set; }
    }
    private sealed class QueueEntry
    {
        public string action { get; set; }
        public string state { get; set; }
    }

    internal static void CheckPath(string path)
    {
        for (string next = Path.GetFullPath(path); next != null; next = Path.GetDirectoryName(next))
        {
            try
            {
                if ((File.GetAttributes(next) & FileAttributes.ReparsePoint) != 0) throw new InvalidDataException();
            }
            catch (FileNotFoundException) {}
            catch (DirectoryNotFoundException) {}
        }
    }

    private static T Read<T>(string file, string folder, int size)
    {
        CheckPath(file);
        byte[] plaintext = WindowsRecords.Read(file, folder, size);
        try { return Json.Deserialize<T>(Encoding.UTF8.GetString(plaintext)); }
        finally { Array.Clear(plaintext, 0, plaintext.Length); }
    }

    private static string ProfilePath(string root, string product) { return Path.Combine(root, product, "data"); }

    private static Profile ReadProfile(string folder)
    {
        string file = Path.Combine(folder, "crm-account.bin");
        CheckPath(file);
        try { File.GetAttributes(file); }
        catch (FileNotFoundException) { return null; }
        catch (DirectoryNotFoundException) { return null; }
        return Read<Profile>(file, folder, 32768);
    }

    private static bool IsActiveEmployee(Profile profile)
    {
        return profile != null && profile.kind == "employee" && profile.uid != 0 && !profile.login_required &&
            !profile.pending && !profile.password && Token.IsMatch(profile.credential ?? "");
    }

    private static bool QueuesSettled(string profile)
    {
        try { return ReadQueueState(profile); }
        catch (CryptographicException) { return false; }
        catch (InvalidDataException) { return false; }
        catch (ArgumentException) { return false; }
        catch (InvalidOperationException) { return false; }
    }

    private static bool ReadQueueState(string profile)
    {
        string folder = Path.Combine(profile, "crm");
        CheckPath(folder);
        string[] files;
        try { files = Directory.GetFiles(folder, "business-*.bin*"); }
        catch (DirectoryNotFoundException) { return true; }
        var owners = new HashSet<string>(StringComparer.Ordinal);
        foreach (var file in files)
        {
            if (!Regex.IsMatch(Path.GetFileName(file), "^business-[a-f0-9]{64}\\.bin$")) return false;
            var queue = Read<ReceiptFile>(file, profile, 64 * 1024 * 1024);
            if (queue == null || queue.schema != 1 || String.IsNullOrEmpty(queue.owner) || queue.entries == null ||
                queue.entries.Any(entry => entry == null || (entry.state != "accepted" &&
                    (entry.action != "active-time" || (entry.state != "pending" && entry.state != "attention"))))) return false;
            owners.Add(queue.owner);
        }
        string settings = Path.Combine(profile, "settings.json");
        CheckPath(settings);
        if (File.Exists(settings))
        {
            var value = Json.Deserialize<Dictionary<string, object>>(File.ReadAllText(settings));
            object last, owner;
            if (value.TryGetValue("crmLast", out last) && last is Dictionary<string, object> &&
                ((Dictionary<string, object>)last).TryGetValue("owner", out owner) && owner is string) owners.Add((string)owner);
        }
        var preferences = new HashSet<string>(StringComparer.Ordinal);
        using (var sha = SHA256.Create())
            foreach (string owner in owners) foreach (string key in new[] { "live-cursor", "task-view", "portfolio-view", "active-open" })
                preferences.Add("draft-" + BitConverter.ToString(sha.ComputeHash(Encoding.UTF8.GetBytes(owner + "\n" + key)))
                    .Replace("-", "").ToLowerInvariant() + ".bin");
        foreach (string file in Directory.GetFiles(folder, "draft-*.bin*"))
        {
            string name = Path.GetFileName(file);
            if (!Regex.IsMatch(name, "^draft-[a-f0-9]{64}\\.bin$")) return false;
            if (!preferences.Contains(name) && Read<object>(file, profile, 64 * 1024 * 1024) != null) return false;
        }
        return true;
    }

    private static void PreserveFile(string source, string destination, string archive,
                                     IDictionary<string, string> hashes)
    {
        CheckPath(source);
        CheckPath(destination);
        File.Copy(source, destination);
        string hash = Sha256(destination);
        if (hash != Sha256(source)) throw new InvalidDataException();
        hashes.Add(destination.Substring(archive.Length + 1), hash);
    }

    private static void PreserveDirectory(string source, string destination, string archive,
                                          IDictionary<string, string> hashes)
    {
        CheckPath(source);
        CheckPath(destination);
        Directory.CreateDirectory(destination);
        foreach (string file in Directory.GetFiles(source))
            PreserveFile(file, Path.Combine(destination, Path.GetFileName(file)), archive, hashes);
        foreach (string child in Directory.GetDirectories(source))
            PreserveDirectory(child, Path.Combine(destination, Path.GetFileName(child)), archive, hashes);
    }

    private static string PreserveLegacyRecords(string root, IEnumerable<string> products)
    {
        string recovery = Path.Combine(root, "transition-recovery");
        string archive = Path.Combine(recovery, DateTime.UtcNow.ToString("yyyyMMdd-HHmmss") + "-" +
                                      Guid.NewGuid().ToString("N"));
        string working = archive + ".partial";
        CheckPath(working);
        Directory.CreateDirectory(working);
        var hashes = new Dictionary<string, string>(StringComparer.Ordinal);
        foreach (string product in products)
        {
            string profile = ProfilePath(root, product);
            string destination = Path.Combine(working, product);
            string crm = Path.Combine(profile, "crm");
            CheckPath(crm);
            if (!Directory.Exists(crm)) throw new DirectoryNotFoundException();
            PreserveDirectory(crm, Path.Combine(destination, "crm"), working, hashes);
            foreach (string name in new[] { "Local State", "settings.json", "crm-account.bin", "field.key", "calls-pending.bin" })
            {
                string source = Path.Combine(profile, name);
                CheckPath(source);
                if (File.Exists(source)) PreserveFile(source, Path.Combine(destination, name), working, hashes);
            }
        }
        if (hashes.Count == 0) throw new InvalidDataException();
        string manifest = Path.Combine(working, "manifest.json");
        File.WriteAllText(manifest, Json.Serialize(new { at_utc = DateTime.UtcNow.ToString("o"), sha256 = hashes }), Encoding.UTF8);
        Directory.Move(working, archive);
        return archive;
    }

    private static bool CompatibleSettings(string folder, long uid, string origin)
    {
        string file = Path.Combine(folder, "settings.json");
        CheckPath(file);
        string text;
        try { text = File.ReadAllText(file); }
        catch (FileNotFoundException) { return true; }
        catch (DirectoryNotFoundException) { return true; }
        var settings = Json.Deserialize<Dictionary<string, object>>(text);
        object stored, device, actor;
        if (settings.TryGetValue("fieldServer", out stored) && stored != null && !String.IsNullOrEmpty(stored.ToString()) &&
            !String.Equals(stored, origin)) return false;
        if (settings.TryGetValue("fieldDevice", out device) && device != null &&
            ((Dictionary<string, object>)device).TryGetValue("telegram_id", out actor) && actor != null &&
            Convert.ToInt64(actor) != uid) return false;
        return true;
    }

    private static Reply GetPlan(Profile profile, string origin, string version)
    {
        var request = (HttpWebRequest)WebRequest.Create(origin + "/api/desktop/install-profile");
        request.AllowAutoRedirect = false;
        request.Timeout = 5000;
        request.ReadWriteTimeout = 5000;
        request.Headers["X-Client-Version"] = version;
        request.Headers["X-App-Token"] = profile.credential;
        using (var response = (HttpWebResponse)request.GetResponse())
        using (var reader = new StreamReader(response.GetResponseStream(), Encoding.UTF8))
        {
            char[] chars = new char[16385];
            int length = reader.ReadBlock(chars, 0, chars.Length);
            if (length == chars.Length) return null;
            try { return Json.Deserialize<Reply>(new string(chars, 0, length)); }
            catch (ArgumentException) { return null; }
            catch (InvalidOperationException) { return null; }
        }
    }

    private static string Sha256(string path)
    {
        using (var stream = File.OpenRead(path))
        using (var sha = SHA256.Create())
            return BitConverter.ToString(sha.ComputeHash(stream)).Replace("-", "").ToLowerInvariant();
    }

    private static void WriteTransfer(string folder, string product, Profile profile)
    {
        string target = Path.Combine(folder, "transition-account.bin");
        CheckPath(target);
        Directory.CreateDirectory(folder);
        byte[] plaintext = Encoding.UTF8.GetBytes(Json.Serialize(new { uid = profile.uid, credential = profile.credential, product = product }));
        byte[] sealedRecord;
        try { sealedRecord = ProtectedData.Protect(plaintext, null, DataProtectionScope.CurrentUser); }
        finally { Array.Clear(plaintext, 0, plaintext.Length); }
        string temp = target + "." + Guid.NewGuid().ToString("N");
        try
        {
            using (var stream = new FileStream(temp, FileMode.CreateNew, FileAccess.Write, FileShare.None))
            {
                stream.Write(sealedRecord, 0, sealedRecord.Length);
                stream.Flush(true);
            }
            if (File.Exists(target)) File.Replace(temp, target, null);
            else File.Move(temp, target);
        }
        finally { if (File.Exists(temp)) File.Delete(temp); }
    }

    private static bool AppsClosed(string prefix)
    {
        int session = Process.GetCurrentProcess().SessionId;
        for (int attempt = 0; attempt < 20; attempt++)
        {
            bool running = false;
            foreach (var product in Products) foreach (var process in Process.GetProcessesByName(prefix + product))
            {
                using (process)
                {
                    try { running |= !process.HasExited && process.SessionId == session; }
                    catch (InvalidOperationException) {}
                }
            }
            if (!running) return true;
            Thread.Sleep(500);
        }
        return false;
    }

    private static string InstalledPath(string product)
    {
#if TRANSITION_QA
        string guid = product == "hard" ? "9813fcc5-b928-5c31-9162-909eec691cd1" : "876b83a9-a659-549d-9e30-978f172398c7";
        string filename = "rimborso-transition-qa-" + product + ".exe";
#else
        string guid = product == "hard" ? "182a4336-f43f-50e8-a4c8-47f592c37ae0" : "0c0a57f1-d56a-5947-8941-0a4feab6908c";
        string filename = "hard-" + product + ".exe";
#endif
        using (var hive = RegistryKey.OpenBaseKey(RegistryHive.CurrentUser, RegistryView.Registry64))
        using (var entry = hive.OpenSubKey("Software\\" + guid))
        {
            string directory = entry == null ? null : entry.GetValue("InstallLocation") as string;
            if (String.IsNullOrEmpty(directory) || !Path.IsPathRooted(directory)) return null;
            string executable = Path.Combine(directory, filename);
            CheckPath(executable);
            return executable;
        }
    }

    private static int Restart(string product, string profile)
    {
        string executable = InstalledPath(product);
        if (executable == null || !File.Exists(executable)) return 0;
        var start = new ProcessStartInfo(executable) { UseShellExecute = false, WorkingDirectory = Path.GetDirectoryName(executable) };
#if TRANSITION_QA
        start.Arguments = "--tray";
        start.EnvironmentVariables["HARD_USER_DATA"] = profile;
#endif
        using (var process = Process.Start(start)) return process.Id;
    }

    private static Profile ReadManualProfile(string folder)
    {
        try { return ReadProfile(folder); }
        catch (CryptographicException) { return null; }
        catch (InvalidDataException) { return null; }
        catch (ArgumentException) { return null; }
        catch (KeyNotFoundException) { return null; }
    }

    private static string[] ManualProducts(string selection)
    {
        if (selection == "both") return Products;
        return Products.Contains(selection) ? new[] { selection } : null;
    }

    private static string[] ApprovedProducts(Profile profile, string origin, string version)
    {
        Reply plan = GetPlan(profile, origin, version);
        if (plan == null || !plan.ok || plan.actor_uid != profile.uid || plan.products == null ||
            plan.products.Length == 0 || plan.products.Distinct().Count() != plan.products.Length ||
            plan.products.Any(product => !Products.Contains(product))) return null;
        return plan.products;
    }

    private static Profile ManualTransfer(string product, IDictionary<string, Profile> profiles)
    {
        Profile current = profiles[product];
        return IsActiveEmployee(current) ? current : null;
    }

    private static bool RepairShortcuts(IDictionary<string, string> before, IDictionary<string, string> after,
                                        string replacement, string root)
    {
        try { return WindowsShortcuts.Repair(before, after, replacement, root); }
        catch (System.Runtime.InteropServices.COMException) { return false; }
        catch (InvalidDataException) { return false; }
        catch (UnauthorizedAccessException) { return false; }
        catch (IOException) { return false; }
    }

    private static int Run(string[] args)
    {
        if (args.Length != 8 || (args[5] != "restart" && args[5] != "quiet") || !Digest.IsMatch(args[1]) || !Digest.IsMatch(args[2]) ||
            !Regex.IsMatch(args[4], "^[0-9]+\\.[0-9]+\\.[0-9]+$")) return 19;
        bool automatic = args[6] == "auto";
        if ((!automatic && args[6] != "manual") || (automatic && args[7] != "approved")) return 19;
        string source = Products.FirstOrDefault(product => args[3] == product + "-" + args[4] + "-setup.exe");
        if (automatic && source == null) return 19;
#if TRANSITION_QA
        string fixture = Environment.GetEnvironmentVariable("RIMBORSO_TRANSITION_CASE");
        if (!Regex.IsMatch(fixture ?? "", "^[a-z0-9-]{1,48}$")) return 19;
        string root = Path.Combine(@"C:\htarget\crm-field-kept-queues-20261204\tests\profiles", fixture);
        if (!File.Exists(Path.Combine(root, "transition-qa-fixture"))) return 19;
        CheckPath(root);
        fixtureRoot = root;
        const string origin = "http://127.0.0.1:41483";
        const string processPrefix = "rimborso-transition-qa-";
#else
        string root = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Hard");
        const string origin = "https://hard.rimborso.ru";
        const string processPrefix = "hard-";
#endif
        using (var mutex = new Mutex(false, "Local\\Rimborso.Field.SqliteTransition"))
        {
            try { if (!mutex.WaitOne(0)) return 29; }
            catch (AbandonedMutexException) {}
            try
            {
                if (automatic && args[5] == "restart")
                {
                    fallbackSource = source;
                    fallbackProfile = ProfilePath(root, source);
                }
                if (!AppsClosed(processPrefix)) return 29;
                string[] pending = Products.Where(product => !QueuesSettled(ProfilePath(root, product))).ToArray();
                if (pending.Length != 0 && !keepLegacyRecords) return 30;
                Dictionary<string, Profile> profiles;
                try
                {
                    profiles = Products.ToDictionary(product => product, product => automatic
                        ? ReadProfile(ProfilePath(root, product)) : ReadManualProfile(ProfilePath(root, product)));
                }
                catch (CryptographicException) { return 20; }
                catch (InvalidDataException) { return 20; }
                catch (ArgumentException) { return 20; }
                catch (KeyNotFoundException) { return 20; }
                Profile profile = automatic ? profiles[source] : null;
                if (automatic && !IsActiveEmployee(profile)) return 20;
                if (automatic && profiles.Values.Any(other => other != null && !other.login_required && other.uid != 0 && other.uid != profile.uid))
                    return 23;
                string[] selection = automatic ? ApprovedProducts(profile, origin, args[4]) : ManualProducts(args[7]);
                if (selection == null) return 23;
                // Install the product that initiated the update last. Its old version
                // keeps the update available if the first installation is interrupted.
                string[] selected = selection.OrderBy(product => product == source).ToArray();
                var before = Products.ToDictionary(product => product, InstalledPath);
                var transfers = new Dictionary<string, Profile>();
                foreach (var product in selected)
                {
                    string folder = ProfilePath(root, product);
                    Profile transfer = automatic ? profile : ManualTransfer(product, profiles);
                    if (transfer != null && !CompatibleSettings(folder, transfer.uid, origin))
                    {
                        if (automatic) return 23;
                        transfer = null;
                    }
                    transfers.Add(product, transfer);
                    string file = Path.Combine(args[0], product + ".exe");
                    if ((product == "hard" ? args[1] : args[2]) != Sha256(file)) return 25;
                }
                if (pending.Length != 0)
                {
                    if (!AppsClosed(processPrefix)) return 29;
                    try { preservedAt = PreserveLegacyRecords(root, pending); }
                    catch (InvalidDataException) { return 37; }
                    catch (IOException) { return 37; }
                    catch (UnauthorizedAccessException) { return 37; }
                }
                foreach (var product in selected)
                {
                    if (!AppsClosed(processPrefix)) return 29;
                    if (Products.Any(other => !pending.Contains(other) && !QueuesSettled(ProfilePath(root, other)))) return 30;
                    fallbackSource = null;
                    string folder = ProfilePath(root, product);
                    var start = new ProcessStartInfo(Path.Combine(args[0], product + ".exe"), "--updated /S");
                    start.UseShellExecute = false;
                    using (var installed = Process.Start(start))
                    {
                        if (!installed.WaitForExit(300000)) return 31;
                        if (installed.ExitCode != 0) return 32;
                    }
                    if (transfers[product] != null) WriteTransfer(folder, product, transfers[product]);
                }
                var after = selected.ToDictionary(product => product, InstalledPath);
                if (after.Values.Any(path => path == null || !File.Exists(path))) return 33;
                bool updatingSource = automatic || (args[5] == "restart" && source != null);
                string replacement = updatingSource && !selected.Contains(source) ? selected[0] : null;
                foreach (string product in Products)
                    if (!selected.Contains(product) && product != source) before.Remove(product);
                bool repaired = RepairShortcuts(before, after, replacement, root);
                if (args[5] == "restart")
                {
                    string product = selected.Contains(source) ? source : selected[0];
                    startedPid = Restart(product, ProfilePath(root, product));
                    if (startedPid == 0) return 33;
                }
                return repaired ? 0 : 35;
            }
            finally { mutex.ReleaseMutex(); }
        }
    }

    private static int TryInstall(string[] args)
    {
        try { return Run(args); }
        catch (WebException) { return 21; }
        catch (Exception) { return 28; }
    }

    private static string ChooseProducts()
    {
        using (var form = new Form())
        {
            form.Text = "Обновление «Взыскание СНГ»";
            form.ClientSize = new Size(420, 220);
            form.FormBorderStyle = FormBorderStyle.FixedDialog;
            form.StartPosition = FormStartPosition.CenterScreen;
            form.MaximizeBox = false;
            form.MinimizeBox = false;
            form.ShowIcon = false;
            form.TopMost = true;
            form.Font = new Font("Segoe UI", 10);

            var group = new FlowLayoutPanel { Dock = DockStyle.Fill, FlowDirection = FlowDirection.TopDown,
                                                WrapContents = false, Padding = new Padding(16) };
            group.Controls.Add(new Label { Text = "Выберите приложения для этого компьютера.",
                                           AutoSize = true, Margin = new Padding(3, 0, 3, 12) });
            var hard = new RadioButton { Text = "Хард", AutoSize = true };
            var soft = new RadioButton { Text = "Софт", AutoSize = true };
            var both = new RadioButton { Text = "Хард и Софт", AutoSize = true };
            group.Controls.Add(hard);
            group.Controls.Add(soft);
            group.Controls.Add(both);

            var buttons = new FlowLayoutPanel { Dock = DockStyle.Bottom, FlowDirection = FlowDirection.RightToLeft,
                                                 Height = 52, Padding = new Padding(12, 4, 12, 4) };
            var cancel = new Button { Text = "Отмена", DialogResult = DialogResult.Cancel, AutoSize = true };
            var accept = new Button { Text = "Установить", DialogResult = DialogResult.OK,
                                       AutoSize = true, Enabled = false };
            EventHandler selectionChanged = delegate { accept.Enabled = hard.Checked || soft.Checked || both.Checked; };
            hard.CheckedChanged += selectionChanged;
            soft.CheckedChanged += selectionChanged;
            both.CheckedChanged += selectionChanged;
            buttons.Controls.Add(cancel);
            buttons.Controls.Add(accept);
            form.Controls.Add(group);
            form.Controls.Add(buttons);
            form.CancelButton = cancel;
            form.AcceptButton = accept;
            if (form.ShowDialog() != DialogResult.OK) return null;
            return both.Checked ? "both" : soft.Checked ? "soft" : "hard";
        }
    }

    private static void ExplainFailure(int result)
    {
        string text;
        switch (result)
        {
            case 29:
                text = "Закройте Хард и Софт через значки у часов и повторите обновление.";
                break;
            case 30:
                text = "В приложении есть неотправленные операции. Отправьте их и повторите обновление.";
                break;
            case 35:
                text = "Приложения обновились. Откройте их из меню «Пуск».";
                break;
            case 37:
                text = "Не удалось создать копию записей прежней CRM. Проверьте свободное место и повторите обновление.";
                break;
            default:
                text = "Обновление остановилось. Код " + result + ".";
                break;
        }
        MessageBox.Show(text, "Обновление «Взыскание СНГ»",
                        MessageBoxButtons.OK, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button1,
                        MessageBoxOptions.DefaultDesktopOnly);
    }

    private static int InstallWithRecovery(string[] args, bool showDialogs)
    {
        int result = TryInstall(args);
        if (result != 30 || !showDialogs) return result;
        var choice = MessageBox.Show(
            "В прежней CRM есть записи или черновики. Можно сохранить проверенную копию на этом ПК и продолжить обновление.\n\n" +
            "Сохранённые записи останутся доступны для отдельного переноса. Продолжить?",
            "Сохранение записей прежней CRM", MessageBoxButtons.YesNo, MessageBoxIcon.Warning, MessageBoxDefaultButton.Button2);
        if (choice != DialogResult.Yes) return 36;
        keepLegacyRecords = true;
        return TryInstall(args);
    }

    [STAThread]
    public static int Main(string[] args)
    {
        bool interactive = args.Length == 8 && args[5] == "restart" && args[6] == "auto";
        bool showDialogs = interactive || (args.Length == 8 && args[6] == "manual");
        int result = InstallWithRecovery(args, showDialogs);
        if (interactive && (result == 20 || result == 21 || result == 23) && fallbackSource != null)
        {
            Application.EnableVisualStyles();
            string choice = ChooseProducts();
            if (choice == null) result = 36;
            else
            {
                args[6] = "manual";
                args[7] = choice;
                result = InstallWithRecovery(args, showDialogs);
            }
        }
        if (interactive && result != 0 && result != 36) ExplainFailure(result);
        if (result != 0 && fallbackSource != null)
        {
            try { startedPid = Restart(fallbackSource, fallbackProfile); }
            catch (Exception) { /* Report the original refusal. */ }
        }
#if TRANSITION_QA
        if (fixtureRoot != null)
        {
            string target = Path.Combine(fixtureRoot, "finished.json");
            string temp = target + ".tmp";
            File.WriteAllText(temp, Json.Serialize(new { code = result, launched = startedPid, archive = preservedAt }));
            File.Move(temp, target);
        }
#endif
        return result;
    }
}
