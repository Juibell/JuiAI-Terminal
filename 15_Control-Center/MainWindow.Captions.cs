using System.Text.Json.Nodes;
using JuiAI.ControlCenter.ViewModels;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Controls;

namespace JuiAI.ControlCenter;

public sealed partial class MainWindow
{
    private const string CaptionApi = "api/v1/system-captions";
    private static readonly Choice[] CaptionLanguages = [new("cmn", "简体中文"), new("eng", "English"),
        new("jpn", "日本語"), new("kor", "한국어"), new("fra", "Français"), new("deu", "Deutsch"), new("spa", "Español")];
    private readonly Button captionIndicator = new() { Visibility = Visibility.Collapsed };
    private readonly SemaphoreSlim captionSettingsLock = new(1, 1);
    private Action? renderCaptions;
    private CancellationTokenSource? captionSession;
    private string? captionId, captionError;
    private string captionTarget = "cmn", captionSource = "eng", captionPhase = "stopped", captionDevice = "";
    private bool captionLive = true, captionCompare = true, captionDenoise = true;
    private JsonNode? captionPair;
    private Window? captionOverlay;
    private Action? renderCaptionOverlay;

    private void RefreshCaptions()
    {
        renderCaptions?.Invoke();
        renderCaptionOverlay?.Invoke();
    }

    private JsonNode? VisiblePair => !captionLive && captionPair?["draft"]?.GetValue<bool>() == true ? null : captionPair;
    private string OriginalCaption => captionCompare && VisiblePair?["source"]?.ToString() == captionSource ? VisiblePair?["original"]?.ToString() ?? "" : "";
    private string TranslatedCaption => VisiblePair?["text"]?.ToString() ?? "";
    private string CaptionStatus => captionError ?? Locale.Text(captionPhase switch {
        "loading" => "Loading local caption model…", "stopping" => "Stopping captions…", "overload" => "Audio backlog: skipped a segment",
        "listening" when VisiblePair != null => VisiblePair["draft"]?.GetValue<bool>() == true ? "Live · provisional" : "Final caption",
        "listening" => "Listening to system playback", _ => "Stopped" });

    private void StopCaptions()
    {
        if (captionSession == null) return;
        captionPhase = "stopping"; captionSession.Cancel(); RefreshCaptions();
    }

    private void CaptionsPage()
    {
        var target = Combo(Locale.Text("Translate to"), CaptionLanguages.Take(2), captionTarget);
        var source = Combo(Locale.Text("Spoken language"), CaptionLanguages, captionSource);
        var live = new CheckBox { Content = Locale.Text("Live translation"), IsChecked = captionLive };
        var compare = new CheckBox { Content = Locale.Text("Show original"), IsChecked = captionCompare };
        var denoise = new CheckBox { Content = Locale.Text("Speech denoising"), IsChecked = captionDenoise };
        var popout = Command(Locale.Text("Floating captions"), Symbol.NewWindow, () => { OpenCaptionOverlay(); return Task.CompletedTask; });
        var start = new Button { Content = Locale.Text("Start captions"), Style = (Style)Application.Current.Resources["AccentButtonStyle"] };
        var stop = new Button { Content = Locale.Text("Stop captions") };
        var status = Text("", 14);
        var original = Text("", 19); original.Opacity = 0.78;
        var translated = Text("", 28);
        foreach (var (element, name) in new (FrameworkElement, string)[] { (start, "Start"), (stop, "Stop"), (live, "Live"),
            (compare, "Compare"), (denoise, "Denoise"), (popout, "Popout"), (original, "Original"), (translated, "Translation"), (status, "Status") })
            AutomationProperties.SetAutomationId(element, "Captions" + name);
        AudioForm(Stack(Text(Locale.Text("System captions"), 24), Text(Locale.Text("System playback · SeamlessM4T v2 Large · Local GPU"), 13),
            Row(source, target), Row(live, compare, denoise), Row(start, stop, popout), status, original, translated), 920);

        void Render()
        {
            bool busy = captionSession != null;
            start.IsEnabled = target.IsEnabled = !busy;
            stop.IsEnabled = busy && !captionSession!.IsCancellationRequested;
            source.IsEnabled = captionCompare;
            compare.IsChecked = captionCompare;
            original.Visibility = captionCompare ? Visibility.Visible : Visibility.Collapsed;
            original.Text = OriginalCaption; translated.Text = TranslatedCaption;
            status.Text = CaptionStatus + (captionDevice.Length == 0 ? "" : " · " + captionDevice);
        }
        start.Click += (_, _) => Run(StartCaptions);
        stop.Click += (_, _) => StopCaptions();
        target.SelectionChanged += (_, _) => captionTarget = Selected(target);
        void Changed()
        {
            captionLive = live.IsChecked == true; captionCompare = compare.IsChecked == true;
            captionDenoise = denoise.IsChecked == true;
            captionSource = Selected(source);
            if (!captionLive && captionPair?["draft"]?.GetValue<bool>() == true) captionPair = null;
            RefreshCaptions();
            if (captionId != null) Run(SyncCaptionOptions);
        }
        source.SelectionChanged += (_, _) => Changed();
        live.Click += (_, _) => Changed();
        compare.Click += (_, _) => Changed();
        denoise.Click += (_, _) => Changed();
        renderCaptions = Render; Render();
    }

    private async Task SyncCaptionOptions()
    {
        var id = captionId;
        await captionSettingsLock.WaitAsync();
        try
        {
            if (id != null && id == captionId && captionSession is { IsCancellationRequested: false })
                await vm.Client.Patch($"{CaptionApi}/{id}", new { live = captionLive, source = captionCompare ? captionSource : null, denoise = captionDenoise });
        }
        finally { captionSettingsLock.Release(); }
    }

    private async Task StartCaptions()
    {
        if (captionSession != null) return;
        using var session = CancellationTokenSource.CreateLinkedTokenSource(lifetime.Token);
        captionSession = session; captionError = null; captionPhase = "loading";
        captionIndicator.Visibility = Visibility.Visible; RefreshCaptions();
        try
        {
            var state = await vm.Client.Post(CaptionApi, new { target = captionTarget, source = captionCompare ? captionSource : null, live = captionLive, denoise = captionDenoise }, 12);
            captionId = state["id"]!.GetValue<string>();
            await SyncCaptionOptions();
            while (!session.IsCancellationRequested)
            {
                captionPhase = state["phase"]!.GetValue<string>();
                if (captionPhase == "error") throw new InvalidOperationException(Locale.Text(state["error"]!.ToString()));
                if (captionPhase == "stopped") break;
                captionDevice = state["device"]!.ToString();
                captionPair = state["caption"];
                RefreshCaptions();
                state = await vm.Client.CaptionEvents(captionId, state["revision"]!.GetValue<long>(), session.Token);
            }
        }
        catch (OperationCanceledException) when (session.IsCancellationRequested) { }
        catch (Exception error) { captionError = Locale.Text(error.Message); ShowError(captionError); }
        finally
        {
            try { if (captionId != null) await vm.Client.Delete($"{CaptionApi}/{captionId}"); }
            finally
            {
                captionSession = null; captionId = null; captionPair = null; captionDevice = ""; captionPhase = "stopped";
                captionIndicator.Visibility = Visibility.Collapsed; RefreshCaptions();
            }
        }
    }
}
