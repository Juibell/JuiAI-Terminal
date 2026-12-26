using JuiAI.ControlCenter.ViewModels;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Controls;
using System.Text.Json.Nodes;

namespace JuiAI.ControlCenter;

public sealed partial class MainWindow
{
    private static readonly string[] ResourceModels = ["bonsai", "muse15", "qwen38"];
    private bool resourceSampleReady;
    private bool GamePriority => vm.State["preferences"]?.AsArray()
        .FirstOrDefault(p => p?["id"]?.ToString() == "resources")?["game_priority"]?.GetValue<bool>() == true;
    private string resourceGroup = "chat";

    private TextBlock ResourceHint(string text)
    {
        var label = Text(text, 12);
        label.Foreground = BrushFor("TextFillColorSecondaryBrush");
        return label;
    }

    private void ResourcePage()
    {
        resourceSampleReady = false;
        var title = Text(Locale.Format("GPU {0} · Dedicated memory", 0), 18);
        var amount = Text(Locale.Text("Reading GPU memory"), 24);
        var capacity = new ProgressBar { Maximum = 100, Height = 6 };
        var available = ResourceHint("");
        AutomationProperties.SetAutomationId(available, "ResourceMemoryDetails");
        var game = new ToggleSwitch { IsOn = GamePriority, IsEnabled = false,
            OnContent = Locale.Text("On"), OffContent = Locale.Text("Off"), Header = Locale.Text("Game priority") };
        AutomationProperties.SetAutomationId(game, "GamePriority");
        ToolTipService.SetToolTip(game, Locale.Text("6 GiB reserve · One GPU task at a time · No preloading"));
        var heading = new Grid { ColumnSpacing = 12 };
        heading.ColumnDefinitions.Add(new ColumnDefinition());
        heading.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        heading.Children.Add(Stack(title, amount));
        Grid.SetColumn(game, 1);
        heading.Children.Add(game);
        var stats = Stack(heading, capacity, available);
        stats.Spacing = 7;
        var list = Stack();
        list.Spacing = 0;
        var categories = Combo("", new[] {
            new Choice("chat", Locale.Text("Local chat models")),
            new("voice", Locale.Text("Voice, music and captions")),
            new("media", Locale.Text("Images and video")),
            new("tools", Locale.Text("3D, translation and tools"))
        }, resourceGroup);
        categories.Header = null;
        categories.Width = 240;
        categories.HorizontalAlignment = HorizontalAlignment.Left;
        AutomationProperties.SetAutomationId(categories, "ResourceGroup");
        AutomationProperties.SetName(categories, Locale.Text("Model or tool"));
        var workloads = Stack();
        workloads.Spacing = 0;
        var controls = new ContentControl { Content = list, HorizontalContentAlignment = HorizontalAlignment.Stretch };
        var note = ResourceHint("");
        note.Visibility = Visibility.Collapsed;
        var activityPanel = Stack();
        activityPanel.Spacing = 8;
        AutomationProperties.SetAutomationId(activityPanel, "GpuActivityPanel");
        var activity = new ContentControl { Content = activityPanel, HorizontalContentAlignment = HorizontalAlignment.Stretch };
        FrameworkElement picker = categories;
        string router = System.IO.Path.Combine(vm.Client.Root, "05_Agent-Router");
        string python = System.IO.File.Exists(System.IO.Path.Combine(router, "bundled-python.txt"))
            ? System.IO.Path.Combine(router, "python", "pythonw.exe")
            : System.IO.Path.Combine(router, ".venv", "Scripts", "pythonw.exe");
        if (System.IO.File.Exists(python) && System.IO.File.Exists(System.IO.Path.Combine(router, "model_center", "launch.py")))
        {
            var downloads = Command(Locale.Text("Model center"), Symbol.Download, () =>
            {
                using var launcher = System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo(python)
                {
                    WorkingDirectory = router, Arguments = "-B -m model_center.launch",
                    UseShellExecute = false, CreateNoWindow = true
                });
                return Task.CompletedTask;
            });
            AutomationProperties.SetAutomationId(downloads, "OpenModelCenter");
            picker = ItemRow(categories, downloads);
        }
        var content = Stack(stats, note, activity, Stack(picker, controls));
        content.Spacing = 18;
        content.Padding = new Thickness(0, 10, 8, 24);
        var closingPage = CancellationTokenSource.CreateLinkedTokenSource(lifetime.Token);
        var token = closingPage.Token;
        var renderers = new Dictionary<string, Action<JsonNode, bool>>();
        var workloadsByKey = new Dictionary<string, Action<JsonNode, bool>>();
        var names = new Dictionary<string, string>();
        bool syncing = false;
        bool runningAction = false;
        int version = 0;
        Action<JsonNode> renderActivity = null!;
        renderActivity = GpuActivity(activityPanel, names, (label, ticket) => Execute(label, "cancel-ticket", ticket));
        void SelectGroup()
        {
            resourceGroup = Selected(categories);
            controls.Content = resourceGroup == "chat" ? list : workloads;
            foreach (var row in workloads.Children.OfType<FrameworkElement>())
                row.Visibility = row.Tag?.ToString() == resourceGroup ? Visibility.Visible : Visibility.Collapsed;
        }
        categories.SelectionChanged += (_, _) => SelectGroup();
        game.Toggled += (_, _) =>
        {
            if (!syncing && game.IsEnabled)
                Run(() => Execute("game_priority", "setting", game.IsOn.ToString()));
        };

        void Notice(string? label)
        {
            note.Text = label == null ? "" : Locale.Text(label);
            note.Visibility = label == null ? Visibility.Collapsed : Visibility.Visible;
        }

        async Task Refresh()
        {
            int request = ++version;
            try
            {
                if (workloadsByKey.Count == 0)
                {
                    var catalog = await vm.Client.ResourceCatalog(token);
                    if (token.IsCancellationRequested || request != version) return;
                    foreach (var item in catalog.AsArray().OfType<JsonObject>())
                    {
                        var id = item["id"]!.ToString();
                        names[id] = Locale.Text(item["name"]!.ToString());
                        workloadsByKey[id] = WorkloadRow(workloads, item, (op, value) => Execute(id, op, value));
                    }
                    SelectGroup();
                }
                var snapshot = await vm.Client.ResourceStatus(token);
                if (request != version || token.IsCancellationRequested) return;
                var gpu = snapshot["gpu"]!;
                bool priority = gpu["game_priority"]!.GetValue<bool>();
                syncing = true;
                game.IsOn = priority;
                syncing = false;
                if (vm.State["preferences"]?.AsArray().FirstOrDefault(p => p?["id"]?.ToString() == "resources") is { } prefs)
                    prefs["game_priority"] = priority;
                game.IsEnabled = true;
                int total = gpu["total"]!.GetValue<int>(), free = gpu["free"]!.GetValue<int>();
                amount.Text = total == 0 ? Locale.Text("VRAM reading unavailable")
                    : Locale.Format("{0:0.0} / {1:0.0} GiB used", (total - free) / 1024d, total / 1024d);
                capacity.Value = total > 0 ? 100d * (total - free) / total : 0;
                capacity.ShowError = gpu["pressure"]!.GetValue<bool>();
                var details = new List<string>();
                if (total != 0) details.Add(Locale.Format("{0:0.0} GiB free", free / 1024d));
                details.Add(Locale.Format("{0:0.0} GiB reserved", gpu["reserve"]!.GetValue<int>() / 1024d));
                if (priority) details.Add(Locale.Text("Serial GPU · Preloading off"));
                if (!priority && snapshot["specialist_cpu"]?.ToString() is "preparing" or "ready")
                    details.Add(Locale.Text(snapshot["specialist_cpu"]!.ToString() == "ready"
                        ? "Jina / Nemotron · CPU ready" : "Jina / Nemotron · Preparing CPU runtime"));
                if (!priority && snapshot["cohere_cpu"]?.ToString() is "preparing" or "ready")
                    details.Add(Locale.Text(snapshot["cohere_cpu"]!.ToString() == "ready"
                        ? "Cohere · CPU ready" : "Cohere · Preparing on CPU"));
                if (!priority && snapshot["firered_cpu"]?.ToString() is "preparing" or "ready")
                    details.Add(Locale.Text(snapshot["firered_cpu"]!.ToString() == "ready"
                        ? "FireRed · CPU runtime ready" : "FireRed · Preparing CPU runtime"));
                if (snapshot["host_mib"] is JsonNode host)
                    details.Add(Locale.Format("System headroom: {0:0.0} GiB", host.GetValue<int>() / 1024d));
                available.Text = string.Join("    ·    ", details);
                var active = snapshot["jobs"]!["active"]!.AsArray();
                var waiting = snapshot["jobs"]!["waiting"]!.AsArray();
                renderActivity(snapshot["jobs"]!);
                foreach (var model in snapshot["models"]!.AsArray())
                    renderers[model!["id"]!.ToString()](model, priority || runningAction || active.Count + waiting.Count > 0);
                foreach (var (id, render) in workloadsByKey)
                    render(snapshot["workloads"]![id]!, priority);
                resourceSampleReady = true;
                if (note.Text == Locale.Text("Resource status unavailable")) Notice(null);
            }
            catch (OperationCanceledException) when (token.IsCancellationRequested) { }
            catch (Exception)
            {
                if (token.IsCancellationRequested || request != version) return;
                Notice("Resource status unavailable");
                activity.IsEnabled = false;
                controls.IsEnabled = false;
                game.IsEnabled = false;
                resourceSampleReady = false;
            }
            if (request == version && resourceSampleReady) controls.IsEnabled = activity.IsEnabled = true;
        }

        async Task Execute(string id, string operation, string? policy)
        {
            if (runningAction || token.IsCancellationRequested) return;
            runningAction = true;
            ++version;
            controls.IsEnabled = false;
            activity.IsEnabled = false;
            game.IsEnabled = false;
            try
            {
                Notice(null);
                if (operation == "setting")
                    await vm.Client.Put("api/v1/preferences/resources", new { values = new Dictionary<string, bool> { [id] = bool.Parse(policy!) } });
                else if (operation == "cancel-ticket")
                {
                    if (await Confirm(Locale.Text("Cancel task"), Locale.Format("Stop the task using {0}?", id))
                        && !token.IsCancellationRequested)
                    {
                        var result = await vm.Client.Post($"api/v1/resources/tasks/{policy}/cancel");
                        if (result["status"]?.ToString() == "inactive") Notice("This GPU stage has already ended.");
                    }
                }
                else if (operation == "cancel")
                {
                    if (await Confirm(Locale.Text("Cancel task"), Locale.Format("Cancel the current {0} task?", names[id])))
                    {
                        string service = id == "voice-processing" ? "api/v1/voice-processing/" : StudioApi;
                        await vm.Client.Post($"{service}jobs/{policy}/cancel");
                    }
                }
                else if (operation == "close-voice")
                    await vm.Client.Post("api/v1/services/zonos3", new { action = "stop" });
                else if (operation == "policy")
                    await vm.Client.Put("api/v1/preferences/retention", new { values = new Dictionary<string, string> { [id] = policy! } });
                else
                {
                    bool preload = operation == "preload";
                    Notice(preload ? "Loading local model…" : "Releasing GPU memory");
                    var result = preload ? await vm.Client.Post("api/v1/models/preheat", new { model_ref = id }, 270)
                        : await vm.Client.Post($"api/v1/resources/{id}/release");
                    Notice(result["status"]?.ToString() switch {
                        "busy" => preload ? "Preload skipped · busy" : "Model busy",
                        "ready" or "releasing" or "idle" => null,
                        _ => "Preload unavailable"
                    });
                }
            }
            catch { Notice(null); throw; }
            finally
            {
                runningAction = false;
                if (!token.IsCancellationRequested) await Refresh();
            }
        }

        foreach (var id in ResourceModels)
            renderers[id] = ResourceRow(list, id, (operation, value) => Execute(id, operation, value));
        content.Unloaded += (_, _) => { if (!token.IsCancellationRequested) closingPage.Cancel(); };
        content.Loaded += async (_, _) =>
        {
            try
            {
                while (!token.IsCancellationRequested)
                {
                    if (!runningAction) await Refresh();
                    await Task.Delay(2500, token);
                }
            }
            catch (OperationCanceledException) when (token.IsCancellationRequested) { }
            finally { closingPage.Dispose(); }
        };
        Scrolled(content);
    }

    private Action<JsonNode> GpuActivity(StackPanel panel, Dictionary<string, string> names,
        Func<string, string, Task> cancel)
    {
        var counts = ResourceHint("");
        var live = Stack();
        var history = Stack();
        live.Spacing = history.Spacing = 0;
        var recent = new Expander { Content = history, HorizontalAlignment = HorizontalAlignment.Stretch,
            HorizontalContentAlignment = HorizontalAlignment.Stretch, Visibility = Visibility.Collapsed };
        AutomationProperties.SetAutomationId(recent, "GpuRecent");
        panel.Children.Add(counts);
        panel.Children.Add(live);
        panel.Children.Add(recent);

        string Label(JsonNode item)
        {
            string key = item["key"]!.ToString();
            string name = ResourceModels.Contains(key) ? vm.ModelName(key) : names.GetValueOrDefault(key, key switch {
                "local" => Locale.Text("Local inference"), "tts" => Locale.Text("Speech synthesis"),
                "service-stop" => Locale.Text("Stop service"), _ => key
            });
            return item["id"]?.ToString() is { Length: >= 6 } id ? $"{name}  ·  #{id[..6]}" : name;
        }

        // Keep buttons (and keyboard focus) stable during duration-only refreshes.
        var rows = new Dictionary<string, (Grid Row, TextBlock Detail, Button Stop)>();
        string lastHistory = "";
        return jobs =>
        {
            var active = jobs["active"]!.AsArray();
            var waiting = jobs["waiting"]!.AsArray();
            counts.Text = Locale.Text("GPU activity") + "    ·    " + Locale.Format("Running: {0}", active.Count)
                + "    ·    " + Locale.Format("Queued: {0}", waiting.Count);
            var seen = new HashSet<string>();
            int index = 0;
            foreach (var item in active.Concat(waiting).OfType<JsonObject>())
            {
                var ticket = item["id"]?.ToString() ?? $"legacy-{index}";
                seen.Add(ticket);
                if (!rows.TryGetValue(ticket, out var row))
                {
                    var label = Label(item);
                    var stop = Icon(Symbol.Stop, Locale.Text("Cancel task") + " · " + label, () => cancel(label, ticket));
                    AutomationProperties.SetAutomationId(stop, "StopGpu-" + ticket);
                    var details = ResourceHint("");
                    var lines = Stack(Text(label, 14), details);
                    lines.Spacing = 3;
                    var grid = ItemRow(lines, stop);
                    grid.Padding = new Thickness(0, 7, 0, 7);
                    rows[ticket] = row = (grid, details, stop);
                }
                if (index >= live.Children.Count || live.Children[index] != row.Row)
                {
                    if (live.Children.Contains(row.Row)) live.Children.Remove(row.Row);
                    live.Children.Insert(index, row.Row);
                }
                row.Stop.Visibility = item["cancellable"]?.GetValue<bool>() == true ? Visibility.Visible : Visibility.Collapsed;
                row.Detail.Text = GpuStageDetail(item, index < active.Count ? 0 : index - active.Count + 1);
                row.Detail.Foreground = BrushFor(index < active.Count ? "AccentTextFillColorPrimaryBrush" : "TextFillColorSecondaryBrush");
                index++;
            }
            foreach (var stale in rows.Keys.Where(k => !seen.Contains(k)).ToArray())
            {
                live.Children.Remove(rows[stale].Row);
                rows.Remove(stale);
            }
            live.Visibility = index > 0 ? Visibility.Visible : Visibility.Collapsed;
            var ended = jobs["recent"]?.AsArray();
            string newest = ended?.FirstOrDefault()?["id"]?.ToString() ?? "";
            if (lastHistory == newest) return;
            lastHistory = newest;
            history.Children.Clear();
            recent.Visibility = string.IsNullOrEmpty(newest) ? Visibility.Collapsed : Visibility.Visible;
            if (ended == null) return;
            recent.Header = Locale.Format("Recent GPU stages ({0})", ended.Count);
            history.Spacing = 12;
            foreach (var item in ended.OfType<JsonObject>())
            {
                var entry = Stack(Text(Label(item)), ResourceHint(GpuStageDetail(item, 0)));
                entry.Spacing = 3;
                history.Children.Add(entry);
            }
        };
    }

    private static string GpuStageDetail(JsonNode item, int place)
    {
        string? outcome = item["outcome"]?.ToString();
        var phase = outcome switch {
            "released" => Locale.Text("GPU stage ended"), "failed" => Locale.Text("Failed"),
            "cancelled" => Locale.Text("Task cancelled"), _ when place > 0 => Locale.Format("Queue {0}", place),
            _ => Locale.Text(item["background"]?.GetValue<bool>() == true ? "GPU maintenance" : "Running")
        };
        var labels = new List<string> { phase };
        if (item["realtime"]?.GetValue<bool>() == true) labels.Add(Locale.Text("Live priority"));
        int wait = item["wait_seconds"]?.GetValue<int>() ?? 0;
        if (wait > 0 || place > 0) labels.Add(Locale.Format("Wait: {0} s", wait));
        if (place == 0 && item["admitted"]?.GetValue<bool>() != false)
            labels.Add(Locale.Format("Run: {0} s", item["seconds"]!.GetValue<int>()));
        if (item["peak_mib"] is JsonNode peak)
            labels.Add(Locale.Format("Sampled peak: {0:0.00} GiB", peak.GetValue<double>() / 1024d));
        string? reason = item["reason"]?.ToString() switch {
            "memory" => "Waiting for free VRAM", "system-memory" => "Waiting for free system memory",
            "exclusive" => "Waiting for exclusive GPU access", "telemetry" => "VRAM reading unavailable", _ => null
        };
        if (place > 0 && reason != null) labels.Add(Locale.Text(reason));
        return string.Join("   ·   ", labels);
    }

    private async Task OpenWorkload(string id, string destination)
    {
        if (destination == "local-studio") requestedStudioTool = id;
        if (destination == "debug")
        {
            string provider = id == "zonos" ? "zonos3" : id;
            var model = vm.State["models"]!.AsArray().FirstOrDefault(m =>
                m?["provider_id"]?.ToString() == provider && m["enabled"]?.GetValue<bool>() == true);
            if (model == null || !vm.State["providers"]!.AsArray().Any(p =>
                p?["id"]?.ToString() == provider && p["enabled"]?.GetValue<bool>() == true))
            {
                ShowInfo(Locale.Text("Unconfigured"));
                return;
            }
            await OpenModelDebug(model["id"]!.ToString());
            return;
        }
        await ShowPage(destination);
    }

    private Action<JsonNode, bool> WorkloadRow(StackPanel panel, JsonObject info, Func<string, string?, Task> execute)
    {
        string id = info["id"]!.ToString();
        var name = Text(Locale.Text(info["name"]!.ToString()), 15);
        var detail = ResourceHint("");
        var description = Stack(name, detail);
        description.Spacing = 4;
        string? job = null;
        bool syncing = false, closeVoice = false;
        var enabled = new ToggleSwitch { IsEnabled = false, OnContent = Locale.Text("On"), OffContent = Locale.Text("Off") };
        AutomationProperties.SetAutomationId(enabled, "Workload-" + id);
        AutomationProperties.SetName(enabled, name.Text + " · " + Locale.Text("Allow new GPU tasks"));
        ToolTipService.SetToolTip(enabled, Locale.Text("Allow new GPU tasks"));
        enabled.Toggled += (_, _) =>
        {
            if (!syncing) Run(() => execute("setting", enabled.IsOn.ToString()));
        };
        var state = Text("", 13);
        state.Width = 110;
        state.VerticalAlignment = VerticalAlignment.Center;
        var stop = Icon(Symbol.Stop, Locale.Text("Cancel task"), () =>
            closeVoice ? execute("close-voice", null) : job == null ? Task.CompletedTask : execute("cancel", job));
        stop.Visibility = Visibility.Collapsed;
        var open = Icon(Symbol.Forward, Locale.Text("Open workspace"), () => OpenWorkload(id, info["page"]!.ToString()));
        AutomationProperties.SetAutomationId(open, "OpenWorkload-" + id);
        var row = ItemRow(description, Row(state, enabled, stop, open));
        row.Tag = info["group"]!.ToString();
        panel.Children.Add(row);
        return (data, priority) =>
        {
            var status = data["state"]!.ToString();
            bool installed = info["installed"]!.GetValue<bool>();
            bool shared = (data["shared"] ?? info["shared"])!.GetValue<bool>() && !priority;
            int budgetMiB = (data["budget_mib"] ?? info["budget_mib"])!.GetValue<int>();
            string budget = Locale.Format(budgetMiB > info["budget_mib"]!.GetValue<int>()
                ? "Concurrency budget: {0:0.0} GiB" : "Budget: {0:0.0} GiB", budgetMiB / 1024d);
            detail.Text = Locale.Text(shared ? "Shared when VRAM permits" : "Exclusive GPU") + "   ·   " + budget;
            if (data["peak_mib"] is JsonNode peak)
                detail.Text += "   ·   " + Locale.Format("Sampled peak: {0:0.00} GiB", peak.GetValue<double>() / 1024d);
            if (data["dedicated_mib"] is JsonNode memory)
                detail.Text += $"   ·   {Locale.Text("Process VRAM")}: {memory.GetValue<double>() / 1024d:0.00} GiB";
            syncing = true;
            enabled.IsOn = data["enabled"]!.GetValue<bool>();
            syncing = false;
            enabled.IsEnabled = true;
            state.Text = Locale.Text(status switch
            {
                "running" => "Running", "queued" => "Queued", "loaded" => "Loaded",
                _ when !enabled.IsOn => "Disabled", _ when !installed => "Unavailable",
                _ => "On demand"
            });
            state.Foreground = BrushFor(status is "running" or "loaded" ? "AccentTextFillColorPrimaryBrush" : "TextFillColorSecondaryBrush");
            job = data["job_id"]?.ToString();
            closeVoice = id == "zonos" && status == "loaded";
            stop.Visibility = job != null || closeVoice ? Visibility.Visible : Visibility.Collapsed;
            SetButtonLabel(stop, Locale.Text(closeVoice ? "Release VRAM" : "Cancel task"));
        };
    }

    private Action<JsonNode, bool> ResourceRow(StackPanel list, string id, Func<string, string?, Task> execute)
    {
        var name = Text(vm.ModelName(id), 15);
        var budget = ResourceHint("");
        var state = Text("", 14);
        AutomationProperties.SetAutomationId(state, "ResourceState-" + id);
        var process = ResourceHint("");
        var usage = Text("", 14);
        var timing = Text("", 14);
        var policy = Combo(Locale.Text("Retention"), new[] {
            new Choice("adaptive", Locale.Text("Adaptive")),
            new Choice("quick", Locale.Text("Quick release · 8 s")),
            new Choice("keep", Locale.Text("Keep while idle"))
        });
        policy.Header = ResourceHint(Locale.Text("Retention"));
        policy.MinWidth = 0;
        policy.IsEnabled = false;
        AutomationProperties.SetAutomationId(policy, "Retention-" + id);
        ToolTipService.SetToolTip(policy, Locale.Text("Yield to queued tasks and low memory"));
        string? saved = null;
        policy.SelectionChanged += (_, _) =>
        {
            var selected = Selected(policy);
            if (saved != null && selected != saved && selected != "") Run(() => execute("policy", selected));
        };
        Button ActionButton(Symbol icon, string label, string action)
        {
            var button = new Button { Content = new SymbolIcon(icon), IsEnabled = false };
            AutomationProperties.SetName(button, Locale.Text(label));
            ToolTipService.SetToolTip(button, Locale.Text(label));
            button.Click += (_, _) => Run(() => execute(action, null));
            return button;
        }
        var preload = ActionButton(Symbol.Play, "Preload local model", "preload");
        var release = ActionButton(Symbol.Stop, "Release VRAM", "release");
        ToolTipService.SetToolTip(release, Locale.Text("Stop keeping this model warm and let it sleep when idle"));
        AutomationProperties.SetAutomationId(preload, "Preload-" + id);
        AutomationProperties.SetAutomationId(release, "Release-" + id);
        var actions = Row(preload, release);
        actions.VerticalAlignment = VerticalAlignment.Bottom;
        var options = new Grid { ColumnSpacing = 10 };
        options.ColumnDefinitions.Add(new ColumnDefinition());
        options.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        options.Children.Add(policy);
        Grid.SetColumn(actions, 1);
        options.Children.Add(actions);

        var grid = new Grid { ColumnSpacing = 12, Padding = new Thickness(0, 10, 0, 11),
            BorderThickness = new Thickness(0, 0, 0, 1), BorderBrush = BrushFor("DividerStrokeColorDefaultBrush") };
        for (int i = 0; i < 3; ++i) grid.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        for (int i = 0; i < 5; ++i) grid.ColumnDefinitions.Add(new ColumnDefinition());
        var values = new[] { Stack(name, budget), Stack(state, process),
            Stack(ResourceHint(Locale.Text("Process VRAM")), usage), Stack(ResourceHint(Locale.Text("Last load")), timing) };
        ToolTipService.SetToolTip(values[2], Locale.Text("Dedicated memory across adapters, measured by Windows"));
        ToolTipService.SetToolTip(values[3], Locale.Text("Last server start or explicit wake in this session"));
        foreach (var item in values)
        {
            item.Spacing = 4;
            item.VerticalAlignment = VerticalAlignment.Center;
            grid.Children.Add(item);
        }
        grid.Children.Add(options);
        void Arrange(double width)
        {
            var wide = width >= 770;
            var narrow = width < 535;
            var widths = wide ? new[] { -1, 96, 91, 76, 276 }
                : narrow ? new[] { -1, -1, 0, 0, 0 } : new[] { 100, 90, -1, 122, 0 };
            grid.ColumnSpacing = narrow ? 6 : 12;
            for (int i = 0; i < 5; i++)
                grid.ColumnDefinitions[i].Width = widths[i] < 0 ? new GridLength(1, GridUnitType.Star) : new GridLength(widths[i]);
            for (int i = 0; i < 4; i++)
            {
                Grid.SetRow(values[i], wide ? 0 : i / 2);
                Grid.SetColumn(values[i], wide ? i : !narrow && i == 1 ? 3 : i % 2);
                Grid.SetColumnSpan(values[i], !wide && !narrow && i == 0 ? 3 : 1);
                values[i].Margin = new Thickness(0, !wide && i >= 2 ? 8 : 0, 0, 0);
            }
            Grid.SetRow(options, wide ? 0 : narrow ? 2 : 1);
            Grid.SetColumn(options, wide ? 4 : narrow ? 0 : 2);
            Grid.SetColumnSpan(options, wide ? 1 : 2);
            options.MaxWidth = 276;
            options.Margin = new Thickness(0, wide ? 0 : 6, 0, 0);
            options.Width = narrow ? double.NaN : 276;
            options.HorizontalAlignment = narrow ? HorizontalAlignment.Stretch : HorizontalAlignment.Right;
        }
        grid.SizeChanged += (_, _) => Arrange(grid.ActualWidth);
        Arrange(pageHost.ActualWidth);
        list.Children.Add(grid);
        return (data, busy) =>
        {
            string status = data["state"]!.ToString();
            bool enabled = data["enabled"]!.GetValue<bool>();
            var active = status == "warm" || status == "loaded";
            state.Text = Locale.Text(status switch {
                "warm" => "Kept warm", "loaded" => "Loaded", "loading" => "Warming up",
                "sleeping" => "Sleeping", "external" => "External service", "releasing" => "Releasing",
                "stopped" => enabled ? "Not loaded" : "Disabled", _ => "Status unknown"
            });
            state.Foreground = BrushFor(active ? "AccentTextFillColorPrimaryBrush" : "TextFillColorSecondaryBrush");
            process.Text = data["pid"] == null ? "" : "PID " + data["pid"];
            process.Visibility = process.Text.Length == 0 ? Visibility.Collapsed : Visibility.Visible;
            budget.Text = Locale.Format("Budget: {0:0.0} GiB", data["budget_mib"]!.GetValue<int>() / 1024d);
            usage.Text = data["dedicated_mib"] is JsonNode mib ? $"{mib.GetValue<double>() / 1024d:0.00} GiB" : "–";
            timing.Text = data["load_ms"] is JsonNode ms ? $"{ms.GetValue<int>() / 1000d:0.00} s" : "–";
            if (!policy.IsDropDownOpen)
            {
                saved = data["policy"]!.ToString();
                policy.SelectedItem = policy.Items.OfType<Choice>().Single(x => x.Id == saved);
            }
            policy.IsEnabled = enabled && !GamePriority && status != "external";
            preload.IsEnabled = enabled && !busy && status is "stopped" or "sleeping" or "loaded";
            release.IsEnabled = !busy && status == "warm";
        };
    }
}
