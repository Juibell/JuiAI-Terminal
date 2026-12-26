using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Controls;
using System.Text.Json.Nodes;
using JuiAI.ControlCenter.ViewModels;

namespace JuiAI.ControlCenter;

public sealed partial class MainWindow
{
    private ComboBox? performancePicker;
    private StackPanel? stageList;
    private TextBlock? compactStatus;
    private DispatcherTimer? progressTimer;
    private string? watchingRun;
    private int progressRevision;
    private bool readingProgress;

    private ComboBox PerformancePicker()
    {
        var pref = vm.State["preferences"]?.AsArray().FirstOrDefault(p => p?["id"]?.ToString() == "routing");
        string current = pref?["performance"]?.ToString() ?? "balanced";
        var picker = Combo("", new[] {
            new Choice("fast", Locale.Text("Fast")),
            new Choice("balanced", Locale.Text("Balanced")),
            new Choice("quality", Locale.Text("Quality first"))
        }, current);
        performancePicker = picker;
        picker.Header = null;
        picker.MinWidth = 0;
        picker.Width = 144;
        AutomationProperties.SetName(picker, Locale.Text("Inference preference"));
        AutomationProperties.SetAutomationId(picker, "ChatPerformance");
        bool saving = false;
        void Update()
        {
            bool available = Selected(mode!) is "auto" or "smart" && Selected(chatModel!).Length == 0;
            picker.IsEnabled = available && !saving && pref != null;
            ToolTipService.SetToolTip(picker, Locale.Text(!available ? "Manual routing takes priority" :
                Selected(picker) switch {
                    "fast" => "Skip optional ranking and classification",
                    "quality" => "Prefer 12B translation and local specialists",
                    _ => "Choose translation size by text length"
                }));
        }
        mode!.SelectionChanged += (_, _) => Update();
        chatModel!.SelectionChanged += (_, _) => Update();
        picker.SelectionChanged += (_, _) =>
        {
            string chosen = Selected(picker);
            if (saving || chosen == current || pref == null) return;
            saving = true;
            Update();
            Run(async () =>
            {
                try
                {
                    await vm.Client.Put("api/v1/preferences/routing", new { values = new { performance = chosen } });
                    current = chosen;
                    var active = vm.State["preferences"]?.AsArray().FirstOrDefault(p => p?["id"]?.ToString() == "routing");
                    if (active != null) active["performance"] = current;
                }
                finally
                {
                    picker.SelectedItem = picker.Items.OfType<Choice>().First(x => x.Id == current);
                    saving = false;
                    Update();
                }
            });
        };
        Update();
        return picker;
    }

    private void BindProgress(Grid host)
    {
        progressTimer?.Stop();
        watchingRun = null;
        progressRevision++;
        var timer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(1250) };
        progressTimer = timer;
        timer.Tick += (_, _) => Run(ReadChatProgress, false);
        host.Unloaded += (_, _) => timer.Stop();
        stageList = new StackPanel { Spacing = 14, Visibility = Visibility.Collapsed };
        AutomationProperties.SetAutomationId(stageList, "ChatStages");
        compactStatus = Text("", 12);
        compactStatus.Visibility = Visibility.Collapsed;
        compactStatus.Foreground = BrushFor("TextFillColorSecondaryBrush");
        compactStatus.MaxLines = 2;
        compactStatus.TextTrimming = TextTrimming.CharacterEllipsis;
        AutomationProperties.SetAutomationId(compactStatus, "ChatProgress");
    }

    private void TrackProgress(JsonNode? run)
    {
        progressRevision++;
        progressTimer?.Stop();
        watchingRun = null;
        if (run?["status"]?.ToString() is "queued" or "running")
        {
            watchingRun = run["id"]!.ToString();
            DrawProgress(new JsonObject { ["status"] = run["status"]!.ToString() });
            progressTimer?.Start();
            Run(ReadChatProgress);
        }
        else DrawProgress(run?["timing"]);
    }

    private async Task ReadChatProgress()
    {
        if (readingProgress || page != "chat" || watchingRun is not { } id || id != vm.RunId || exiting) return;
        int revision = progressRevision;
        readingProgress = true;
        try
        {
            var data = await vm.Client.Get($"api/v1/runs/{id}/progress", 4);
            if (revision != progressRevision || page != "chat" || vm.RunId != id) return;
            DrawProgress(data);
            if (data["status"]?.ToString() is "completed" or "failed" or "cancelled") progressTimer?.Stop();
        }
        catch (Exception e) when (e is HttpRequestException or OperationCanceledException or InvalidOperationException)
        {
            // The event stream restores the final state; a missed sample is not a failed task.
        }
        finally { readingProgress = false; }
    }

    private static string Duration(JsonNode? elapsed)
    {
        long ms = elapsed?.GetValue<long>() ?? 0;
        return ms switch {
            0 => Locale.Text("<1 ms"),
            < 1000 => Locale.Format("{0} ms", ms),
            _ => Locale.Format("{0:0.0} s", ms / 1000d)
        };
    }

    private void DrawProgress(JsonNode? data)
    {
        if (stageList == null || compactStatus == null) return;
        if (data == null)
        {
            stageList.Visibility = compactStatus.Visibility = Visibility.Collapsed;
            stageList.Children.Clear();
            updateApprovalLayout?.Invoke();
            return;
        }
        bool active = data["status"]?.ToString() is "queued" or "running";
        var steps = data["steps"]?.AsArray();
        var last = steps?.LastOrDefault();
        string status = Locale.Status(data["status"]?.ToString());
        var detail = active && last != null
            ? string.Join(" · ", new[] { last["model"]?.ToString(), Locale.Status(last["stage"]?.ToString()),
                Locale.Status((last["wait"] ?? last["status"])?.ToString()) }.Where(x => !string.IsNullOrEmpty(x)))
            : status;
        if (!active && last?["status"]?.ToString() == "Cache hit") detail = Locale.Text("Cache hit");
        string elapsed = Duration(data["elapsed_ms"]);
        string memory = "";
        if (data[active ? "used_mib" : "peak_mib"] is { } used)
            memory = Locale.Format(active ? "VRAM {0:0.0} GiB" : "Peak VRAM {0:0.0} GiB", used.GetValue<int>() / 1024d);
        compactStatus.Text = string.Join("   ·   ", new[] { detail, elapsed, memory }.Where(x => x.Length > 0));
        compactStatus.Visibility = Visibility.Visible;
        ToolTipService.SetToolTip(compactStatus, compactStatus.Text);

        // Reuse controls on each sample so focus and scroll position stay stable.
        int count = 0;
        if (steps != null) foreach (var step in steps)
        {
            if (step == null) continue;
            if (stageList.Children.Count == count)
            {
                var heading = Text("", 14);
                var model = Text("", 12);
                model.Foreground = BrushFor("TextFillColorSecondaryBrush");
                var state = Text("", 12);
                var row = Stack(heading, model, state);
                row.Spacing = 3;
                stageList.Children.Add(row);
            }
            var slot = (StackPanel)stageList.Children[count++];
            string agent = step["agent"]?.ToString() switch {
                "openclaw" => "OpenClaw · ", "opencode" => "OpenCode · ", "hermes" => "Hermes · ", _ => ""
            };
            var phase = step["status"]?.ToString();
            ((TextBlock)slot.Children[0]).Text = agent + Locale.Status(step["stage"]?.ToString());
            var name = (TextBlock)slot.Children[1];
            name.Text = step["model"]?.ToString() ?? "";
            name.Visibility = name.Text.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
            var label = (TextBlock)slot.Children[2];
            label.Text = Locale.Status(step["wait"]?.ToString() ?? phase) + "   ·   " + Duration(step["ms"]);
            label.Foreground = BrushFor(phase switch {
                "failed" => "SystemFillColorCautionBrush",
                "completed" or "cancelled" => "TextFillColorSecondaryBrush",
                _ => "AccentTextFillColorPrimaryBrush"
            });
        }
        while (stageList.Children.Count > count) stageList.Children.RemoveAt(count);
        stageList.Visibility = count > 0 ? Visibility.Visible : Visibility.Collapsed;
        updateApprovalLayout?.Invoke();
    }
}
