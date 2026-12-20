using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

[assembly: AssemblyTitle("娱乐档案")]
[assembly: AssemblyProduct("娱乐档案")]
[assembly: AssemblyDescription("个人娱乐档案 Windows 启动器")]

internal static class Launcher
{
    [STAThread]
    private static void Main()
    {
        try
        {
            string project = AppDomain.CurrentDomain.BaseDirectory;
            string script = Path.Combine(project, "desktop.ps1");
            if (!File.Exists(script))
            {
                MessageBox.Show("请将娱乐档案.exe 放在项目目录中，与 desktop.ps1 放在一起。",
                    "娱乐档案", MessageBoxButtons.OK, MessageBoxIcon.Error);
                return;
            }

            var start = new ProcessStartInfo
            {
                FileName = Path.Combine(Environment.SystemDirectory, @"WindowsPowerShell\v1.0\powershell.exe"),
                Arguments = "-NoProfile -STA -WindowStyle Hidden -ExecutionPolicy Bypass -File \"" + script + "\"",
                WorkingDirectory = project,
                UseShellExecute = false,
                CreateNoWindow = true
            };
            using (Process console = Process.Start(start)) { }
        }
        catch (Exception error)
        {
            MessageBox.Show("无法打开娱乐档案控制台。\r\n" + error.Message,
                "娱乐档案", MessageBoxButtons.OK, MessageBoxIcon.Error);
        }
    }
}
