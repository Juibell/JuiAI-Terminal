using JuiAI.ControlCenter.Services;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Controls;

namespace JuiAI.ControlCenter;

public sealed partial class MainWindow
{
    private Guid? sakanaJob;
    private Task? sakanaStop;
    private string sakanaPrompt = "", sakanaResult = "";
    private Action? paintSakana;

    private Expander SakanaEntry()
    {
        var header = Stack(Text("Sakana Code", 18),
            Text(Locale.Text("Ubuntu-26.04 · Sakana cloud · Read-only workspace"), 13));
        header.Spacing = 4;
        var prompt = new TextBox {
            Text = sakanaPrompt, PlaceholderText = Locale.Text("Code or question for Sakana Code"),
            MaxLength = 32000, AcceptsReturn = true, TextWrapping = TextWrapping.Wrap,
            MinHeight = 86, MaxHeight = 220
        };
        prompt.TextChanged += (_, _) => { sakanaPrompt = prompt.Text; paintSakana?.Invoke(); };
        var output = Text(sakanaResult);
        var state = Text("", 13);
        var check = Command(Locale.Text("Check"), Symbol.Refresh, async () =>
        {
            state.Text = Locale.Text("Checking local services…");
            state.Text = await SakanaCode.Run("version");
            try { state.Text += " · " + await SakanaCode.Run("doctor"); }
            catch (InvalidOperationException e) { state.Text += " · " + e.Message; }
        });
        var login = Command(Locale.Text("Sign in"), Symbol.Contact, () => SakanaCode.Open("login"));
        var open = Command(Locale.Text("Open CLI"), Symbol.OpenPane, () => SakanaCode.Open("open"));
        var send = Command(Locale.Text("Ask Sakana"), Symbol.Send, async () =>
        {
            string text = prompt.Text.Trim();
            if (text.Length == 0 || sakanaJob != null || !await Confirm("Sakana Code",
                Locale.Text("Send this input to Sakana's cloud? Usage may incur charges. Jui chat history and the current workspace are not attached."))) return;
            if (sakanaJob != null) return;
            var job = Guid.NewGuid();
            sakanaJob = job;
            sakanaResult = Locale.Text("Running");
            paintSakana?.Invoke();
            try { sakanaResult = await SakanaCode.Run("ask", job, text); }
            catch (Exception e) { sakanaResult = e.Message; }
            if (sakanaStop is { } stopRequest)
            {
                try { await stopRequest; sakanaResult = Locale.Text("Canceled"); }
                catch (Exception) { /* The stop handler reports the error. Keep the original outcome. */ }
            }
            sakanaStop = null;
            sakanaJob = null;
            paintSakana?.Invoke();
        });
        var stop = Icon(Symbol.Stop, Locale.Text("Stop the current task"), async () =>
        {
            if (sakanaJob is not Guid job || sakanaStop != null) return;
            var pending = sakanaStop = SakanaCode.Run("stop", job);
            paintSakana?.Invoke();
            try { await pending; }
            catch
            {
                if (sakanaStop == pending) sakanaStop = null;
                paintSakana?.Invoke();
                throw;
            }
        });
        void Paint()
        {
            bool active = sakanaJob != null;
            prompt.IsReadOnly = active;
            send.IsEnabled = !active && !string.IsNullOrWhiteSpace(prompt.Text);
            open.IsEnabled = login.IsEnabled = !active;
            stop.Visibility = active ? Visibility.Visible : Visibility.Collapsed;
            stop.IsEnabled = sakanaStop == null;
            var shown = active && sakanaStop != null ? Locale.Text("Stopping…") : sakanaResult;
            if (output.Text != shown) output.Text = shown;
        }
        var commands = Row(check, login, open);
        commands.SizeChanged += (_, _) =>
            commands.Orientation = commands.ActualWidth < 355 ? Orientation.Vertical : Orientation.Horizontal;
        var panel = new Expander {
            HorizontalAlignment = HorizontalAlignment.Stretch, HorizontalContentAlignment = HorizontalAlignment.Stretch,
            Header = header, IsExpanded = sakanaJob != null,
            Content = Stack(commands, state, prompt, Row(send, stop), output)
        };
        AutomationProperties.SetAutomationId(panel, "SakanaCode");
        panel.Loaded += (_, _) => { paintSakana = Paint; Paint(); };
        panel.Unloaded += (_, _) => { if (paintSakana == Paint) paintSakana = null; };
        Paint();
        return panel;
    }
}
