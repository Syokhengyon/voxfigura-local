// webview_host.cs —— 极简 WebView2 窗口宿主：把本地网页装进原生窗口，不依赖 pythonnet
// 编译：csc /target:winexe /out:webview_host.exe /r:... webview_host.cs
using System;
using System.IO;
using System.Drawing;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

class Program
{
    static string PickUdf(string preferred)
    {
        string exeDir = Path.GetDirectoryName(Application.ExecutablePath);
        // 优先用调用方给的自定义目录（exe 旁边 / 源码目录的 WebView2Data，不能放进 _internal 里，
        // 否则打包/更新时会被占用）。preferred 为空才退到 LOCALAPPDATA / TEMP。
        var cands = new System.Collections.Generic.List<string>();
        if (!string.IsNullOrEmpty(preferred)) cands.Add(preferred);
        cands.Add(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "VoxFiguraLocal", "WebView2"));
        cands.Add(Path.Combine(Path.GetTempPath(), "VoxFiguraLocal", "WebView2"));
        foreach (var c in cands)
        {
            try
            {
                Directory.CreateDirectory(c);
                string probe = Path.Combine(c, ".write-test");
                File.WriteAllText(probe, "ok");
                File.Delete(probe);
                return c;
            }
            catch { }
        }
        return cands[0];
    }

    [STAThread]
    static void Main(string[] args)
    {
        string url = args.Length > 0 ? args[0] : "http://127.0.0.1:8766/";
        string title = args.Length > 1 ? args[1] : "VoxFigura Local";
        string preferredUdf = args.Length > 2 ? args[2] : "";

        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);

        var form = new Form
        {
            Text = title,
            Width = 1320,
            Height = 880,
            MinimumSize = new Size(900, 600),
            StartPosition = FormStartPosition.CenterScreen
        };
        var web = new WebView2 { Dock = DockStyle.Fill };
        form.Controls.Add(web);

        string udf = PickUdf(preferredUdf);

        form.Load += async (s, e) =>
        {
            try
            {
                var env = await CoreWebView2Environment.CreateAsync(null, udf);
                await web.EnsureCoreWebView2Async(env);
                web.CoreWebView2.Navigate(url);
            }
            catch (Exception ex)
            {
                MessageBox.Show("WebView2 初始化失败：" + ex.Message, title);
                form.Close();
            }
        };
        form.FormClosed += (s, e) => Application.Exit();

        Application.Run(form);
    }
}
