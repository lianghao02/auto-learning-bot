using System;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

namespace AdminEfficiencyPilot
{
    static class Program
    {
        [STAThread]
        static void Main()
        {
            try
            {
                string baseDir = AppDomain.CurrentDomain.BaseDirectory;
                string currentDir = Path.Combine(baseDir, "current");
                string runtimePythonw = Path.Combine(currentDir, "runtime", "pythonw.exe");
                string uiScript = Path.Combine(currentDir, "ui.py");
                string dataDir = Path.Combine(baseDir, "data");
                string logsDir = Path.Combine(dataDir, "logs");
                string configPath = Path.Combine(dataDir, "config.json");
                string configExample = Path.Combine(currentDir, "config.json.example");

                try
                {
                    if (!Directory.Exists(dataDir))
                    {
                        Directory.CreateDirectory(dataDir);
                    }
                    if (!Directory.Exists(logsDir))
                    {
                        Directory.CreateDirectory(logsDir);
                    }
                    if (!File.Exists(configPath) && File.Exists(configExample))
                    {
                        File.Copy(configExample, configPath, false);
                    }
                }
                catch (UnauthorizedAccessException)
                {
                    MessageBox.Show(
                        "目前資料夾沒有寫入權限（例如位於 C:\\Program Files 或唯讀網路磁碟）。\n\n請將整個資料夾移至「桌面」或「D 槽」等可寫入位置後再執行。",
                        "行政效能領航員 - 資料夾權限不足",
                        MessageBoxButtons.OK,
                        MessageBoxIcon.Warning
                    );
                    return;
                }

                if (!File.Exists(runtimePythonw) || !File.Exists(uiScript))
                {
                    MessageBox.Show(
                        "找不到程式執行核心（current\\runtime\\pythonw.exe 或 current\\ui.py）。\n\n請確認您已將壓縮檔「完整解壓縮」至本機資料夾，而非直接在壓縮檔內開啟執行。",
                        "行政效能領航員 - 啟動錯誤",
                        MessageBoxButtons.OK,
                        MessageBoxIcon.Error
                    );
                    return;
                }

                ProcessStartInfo startInfo = new ProcessStartInfo
                {
                    FileName = runtimePythonw,
                    Arguments = "-B -s ui.py",
                    WorkingDirectory = currentDir,
                    UseShellExecute = false,
                    CreateNoWindow = true
                };

                Process proc = Process.Start(startInfo);
                if (proc != null && proc.WaitForExit(1500) && proc.ExitCode != 0)
                {
                    string errLog = Path.Combine(logsDir, "startup_error.log");
                    string hint = File.Exists(errLog)
                        ? "詳細錯誤已寫入：data\\logs\\startup_error.log"
                        : "可能是防毒軟體封鎖或缺少系統元件，請嘗試重新解壓完整壓縮檔。";
                    MessageBox.Show(
                        "程式啟動失敗（退出代碼 " + proc.ExitCode + "）。\n\n" + hint,
                        "行政效能領航員 - 啟動失敗",
                        MessageBoxButtons.OK,
                        MessageBoxIcon.Error
                    );
                }
            }
            catch (Exception ex)
            {
                MessageBox.Show(
                    "啟動過程發生未預期錯誤：\n" + ex.Message,
                    "行政效能領航員 - 錯誤",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error
                );
            }
        }
    }
}
