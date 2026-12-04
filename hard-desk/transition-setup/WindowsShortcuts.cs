using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;

internal static class WindowsShortcuts
{
    private static readonly StringComparer Paths = StringComparer.OrdinalIgnoreCase;

    private static string Label(string product)
    {
        return product == "hard" ? "Взыскание Хард" : "Взыскание Софт";
    }

    internal static bool Repair(IDictionary<string, string> before, IDictionary<string, string> installed,
                                string replacement, string fixture)
    {
        string desktop, menu, taskbar;
#if TRANSITION_QA
        desktop = Path.Combine(fixture, "Desktop");
        menu = Path.Combine(fixture, "Programs");
        taskbar = Path.Combine(fixture, "Taskbar");
#else
        desktop = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
        menu = Environment.GetFolderPath(Environment.SpecialFolder.Programs);
        taskbar = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData),
                              @"Microsoft\Internet Explorer\Quick Launch\User Pinned\TaskBar");
#endif
        object instance = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell", true));
        dynamic shell = instance;
        bool success = true;
        try
        {
            var targets = new Dictionary<string, string>(Paths);
            foreach (var item in before)
            {
                if (item.Value == null) continue;
                if (installed.ContainsKey(item.Key)) targets[item.Value] = installed[item.Key];
                else if (replacement != null) targets[item.Value] = installed[replacement];
            }
            foreach (var item in installed) targets[item.Value] = item.Value;

            foreach (var folder in new[] { desktop, menu, taskbar }.Where(path => !String.IsNullOrEmpty(path)).Distinct(Paths))
            {
                var parents = new Stack<string>();
                parents.Push(folder);
                while (parents.Count != 0)
                {
                    string current = parents.Pop();
                    try
                    {
                        if (!Directory.Exists(current) || (File.GetAttributes(current) & FileAttributes.ReparsePoint) != 0) continue;
                        TransitionGate.CheckPath(current);
                        if (Paths.Equals(folder, menu))
                            foreach (string child in Directory.GetDirectories(current)) parents.Push(child);
                        foreach (string link in Directory.GetFiles(current, "*.lnk"))
                            if (Rewrite(shell, link, targets, null, null) == LinkResult.Failed) success = false;
                    }
                    catch (IOException) { success = false; }
                    catch (UnauthorizedAccessException) { success = false; }
                }
            }

            foreach (var item in installed)
            foreach (string directory in new[] { desktop, menu }.Where(path => !String.IsNullOrEmpty(path)).Distinct(Paths))
            {
                try
                {
                    TransitionGate.CheckPath(directory);
                    Directory.CreateDirectory(directory);
                    string name = Label(item.Key);
                    string primary = Path.Combine(directory, name + ".lnk");
                    var result = Rewrite(shell, primary, targets, item.Value, name);
                    if (result == LinkResult.Collision)
                        result = Rewrite(shell, Path.Combine(directory, name + " (Rimborso).lnk"), targets, item.Value, name);
                    if (result != LinkResult.Ready) success = false;
                }
                catch (IOException) { success = false; }
                catch (UnauthorizedAccessException) { success = false; }
            }
        }
        finally { Marshal.FinalReleaseComObject(instance); }
        return success;
    }

    private enum LinkResult { Ready, Collision, Failed }

    private static LinkResult Rewrite(dynamic shell, string path, IDictionary<string, string> targets, string canonical, string label)
    {
        object instance = null;
        try
        {
            TransitionGate.CheckPath(path);
            bool exists = File.Exists(path);
            instance = shell.CreateShortcut(path);
            dynamic shortcut = instance;
            string current = shortcut.TargetPath;
            string target;
            if (exists && (String.IsNullOrEmpty(current) || !targets.TryGetValue(current, out target)))
                return canonical == null ? LinkResult.Ready : LinkResult.Collision;
            if (!exists && canonical == null) return LinkResult.Ready;
            if (canonical != null) target = canonical;
            else target = targets[current];
            if (Paths.Equals(current, target) && canonical == null) return LinkResult.Ready;
            shortcut.TargetPath = target;
            shortcut.WorkingDirectory = Path.GetDirectoryName(target);
            shortcut.IconLocation = target + ",0";
            if (!Paths.Equals(current, target) && (string)shortcut.Arguments != "--tray") shortcut.Arguments = "";
            if (label != null) shortcut.Description = label;
            shortcut.Save();
            Marshal.FinalReleaseComObject(instance);
            instance = null;
            instance = shell.CreateShortcut(path);
            dynamic saved = instance;
            return Paths.Equals((string)saved.TargetPath, target) ? LinkResult.Ready : LinkResult.Failed;
        }
        catch (IOException) { return LinkResult.Failed; }
        catch (UnauthorizedAccessException) { return LinkResult.Failed; }
        catch (COMException) { return LinkResult.Failed; }
        finally { if (instance != null && Marshal.IsComObject(instance)) Marshal.FinalReleaseComObject(instance); }
    }
}
