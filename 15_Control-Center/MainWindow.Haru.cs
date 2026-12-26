using System.Text.Json.Nodes;
using Microsoft.UI.Text;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Automation.Peers;
using Microsoft.UI.Xaml.Controls;
using Windows.System;

namespace JuiAI.ControlCenter;

public sealed partial class MainWindow
{
    private const string HaruApi = "api/v1/haru";
    private CancellationTokenSource? haruPageLifetime;

    private void LeaveHaruPage()
    {
        haruPageLifetime?.Cancel();
        haruPageLifetime?.Dispose();
        haruPageLifetime = null;
    }

    private void HaruPage()
    {
        haruPageLifetime = CancellationTokenSource.CreateLinkedTokenSource(lifetime.Token);
        var token = haruPageLifetime.Token;
        JsonNode? state = null;
        string? error = null;
        string? submitting = null;
        bool watching = false;
        bool openWhenReady = false;
        bool statusUnavailable = false;
        int revision = 0;

        var title = Text("Haru-4B", 26);
        title.FontWeight = FontWeights.SemiBold;
        var status = Text("", 15);
        var missing = Text("", 13);
        var progress = new ProgressBar { IsIndeterminate = true };
        var feedback = new InfoBar { Severity = InfoBarSeverity.Error, IsClosable = false };
        var start = new Button
        {
            Content = Locale.Text("Start and open voice chat"),
            Style = (Style)Application.Current.Resources["AccentButtonStyle"]
        };
        var open = new Button { Content = Locale.Text("Open voice chat") };
        var stop = new Button { Content = Locale.Text("Stop Haru") };
        foreach (var (element, id) in new (FrameworkElement, string)[]
        {
            (start, "HaruStart"), (open, "HaruOpen"), (stop, "HaruStop"), (status, "HaruStatus")
        })
            AutomationProperties.SetAutomationId(element, id);
        AutomationProperties.SetLiveSetting(status, AutomationLiveSetting.Polite);

        AudioForm(Stack(
            VoiceProcessingCard(Stack(
                title,
                Text(Locale.Text("Talk with Haru-4B in real time on this computer.")),
                Text(Locale.Text("Start opens the local voice page in your browser. Allow microphone access there when you are ready to talk."), 13),
                Text(Locale.Text("Use wired headphones to reduce echo and audio delay."), 13))),
            VoiceProcessingCard(Stack(status, missing, progress, feedback, Row(start, open, stop),
                Text(Locale.Text("Stop Haru when you finish to release GPU memory."), 13)))), 780);

        string? Phase() => state?["status"]?.ToString();
        bool Transitioning() => Phase() is "starting" or "stopping";

        void Render()
        {
            string? phase = Phase();
            bool available = state?["available"]?.GetValue<bool>() == true;
            bool working = submitting != null || (!statusUnavailable && Transitioning());
            status.Text = Locale.Text((submitting ?? (statusUnavailable ? "unreachable" : phase)) switch
            {
                "start" or "starting" => "Starting Haru-4B…",
                "stop" or "stopping" => "Stopping Haru-4B…",
                "running" => "Haru-4B is ready for voice chat.",
                "failed" => "Haru-4B could not run.",
                "stopped" when !available => "Haru-4B is unavailable.",
                "stopped" => "Haru-4B is stopped.",
                "unreachable" => "Could not read Haru-4B status. Select Refresh to try again.",
                _ => "Checking Haru-4B status…"
            });
            var files = state?["missing"] as JsonArray;
            missing.Visibility = !available && files is { Count: > 0 } ? Visibility.Visible : Visibility.Collapsed;
            if (missing.Visibility == Visibility.Visible)
                missing.Text = Locale.Format("Missing local files: {0}", string.Join(", ", files!.Select(file => file?.ToString())));
            progress.Visibility = working ? Visibility.Visible : Visibility.Collapsed;
            start.IsEnabled = submitting == null && available && (phase is "stopped" or "failed");
            open.IsEnabled = submitting == null && phase == "running" && HaruBrowserPage(state?["url"]?.ToString()) != null;
            stop.IsEnabled = submitting == null && (phase is "starting" or "running");
            feedback.Message = error ?? state?["error"]?.ToString() ?? "";
            feedback.IsOpen = !string.IsNullOrWhiteSpace(feedback.Message);
        }

        async Task OpenIfReady()
        {
            if (!openWhenReady || submitting != null || token.IsCancellationRequested) return;
            if (Phase() == "running")
            {
                openWhenReady = false;
                try { await OpenHaruPage(state?["url"]?.ToString()); }
                catch (InvalidOperationException exception) { error = exception.Message; }
                if (!token.IsCancellationRequested) Render();
            }
            else if (!Transitioning())
                openWhenReady = false;
        }

        async Task ReadStatus()
        {
            var requestedRevision = revision;
            var latest = await vm.Client.HaruStatus(token);
            if (token.IsCancellationRequested || revision != requestedRevision || submitting != null) return;
            state = latest;
            error = null;
            statusUnavailable = false;
            Render();
            await OpenIfReady();
        }

        async Task Watch(bool readFirst = false)
        {
            if (watching || token.IsCancellationRequested) return;
            watching = true;
            try
            {
                if (readFirst) await ReadStatus();
                while (Transitioning() && !token.IsCancellationRequested)
                {
                    await Task.Delay(800, token);
                    if (submitting == null) await ReadStatus();
                }
            }
            catch (OperationCanceledException) when (token.IsCancellationRequested) { }
            catch (Exception exception) when (exception is HttpRequestException or InvalidOperationException or OperationCanceledException)
            {
                if (!token.IsCancellationRequested)
                {
                    openWhenReady = false;
                    statusUnavailable = true;
                    error = exception.Message;
                    Render();
                }
            }
            finally { watching = false; }
        }

        async Task Change(string action)
        {
            if (submitting != null || token.IsCancellationRequested) return;
            openWhenReady = action == "start";
            revision++;
            submitting = action;
            error = null;
            Render();
            try
            {
                state = await vm.Client.Post($"{HaruApi}/{action}", seconds: 10);
                statusUnavailable = false;
            }
            catch (Exception exception) when (exception is HttpRequestException or InvalidOperationException or OperationCanceledException)
            {
                openWhenReady = false;
                error = exception.Message;
                return;
            }
            finally
            {
                submitting = null;
                if (!token.IsCancellationRequested) Render();
            }
            await OpenIfReady();
            await Watch();
        }

        start.Click += (_, _) => Run(() => Change("start"));
        stop.Click += (_, _) => Run(() => Change("stop"));
        open.Click += (_, _) => Run(async () =>
        {
            if (token.IsCancellationRequested) return;
            await ReadStatus();
            if (!token.IsCancellationRequested && Phase() == "running")
                await OpenHaruPage(state?["url"]?.ToString());
        });
        Render();
        Run(() => Watch(readFirst: true), false);
    }

    private static Uri? HaruBrowserPage(string? url) => url switch
    {
        "http://localhost:8998/" or "http://127.0.0.1:8998/" => new Uri(url),
        _ => null
    };

    private static async Task OpenHaruPage(string? url)
    {
        var page = HaruBrowserPage(url);
        if (page == null || !await Launcher.LaunchUriAsync(page))
            throw new InvalidOperationException(Locale.Text("Could not open the local Haru voice page."));
    }
}
