using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using System.Text.Json.Nodes;
using JuiAI.ControlCenter.ViewModels;

namespace JuiAI.ControlCenter;

public sealed partial class MainWindow
{
    private static string DisplayVersion(JsonNode? version) =>
        version?.ToString() == "unknown" ? Locale.Status("unknown") : version?.ToString() ?? "";

    private CancellationTokenSource? agentStatusLoad;
    private JsonArray? lastServices;

    private void AgentsPage()
    {
        var status = Text(Locale.Text("Checking local services…"));
        var spinner = new ProgressRing { IsActive = true, Width = 18, Height = 18 };
        var rows = new StackPanel { Spacing = 16 };
        var retry = Command(Locale.Text("Retry"), Symbol.Refresh, () => ShowPage("agents"));
        retry.Visibility = Visibility.Collapsed;
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetAutomationId(status, "AgentStatusSummary");
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetAutomationId(rows, "AgentStatusRows");
        Scrolled(Stack(Row(spinner, status, retry), rows, FreefallEntry(), SakanaEntry()));
        if (lastServices != null)
            RenderAgentRows(rows, lastServices, false);
        else
            foreach (var id in new[] { "openclaw", "opencode", "hermes" }) rows.Children.Add(Text(id, 19));

        var load = CancellationTokenSource.CreateLinkedTokenSource(lifetime.Token);
        agentStatusLoad = load;
        _ = Load();

        async Task Load()
        {
            try
            {
                var services = (await vm.Client.AgentServices(load.Token)).AsArray();
                if (load.IsCancellationRequested || agentStatusLoad != load) return;
                RenderAgentRows(rows, services, true);
                lastServices = services;
                status.Text = Locale.Text("Local service status");
            }
            catch (OperationCanceledException) when (load.IsCancellationRequested) { }
            catch (Exception error)
            {
                if (load.IsCancellationRequested || agentStatusLoad != load) return;
                status.Text = Locale.Text(lastServices == null ? "Could not load service status." : "Refresh failed. Showing the last known status.")
                    + " " + (error is OperationCanceledException ? Locale.Text("Status check timed out.") : error.Message);
                retry.Visibility = Visibility.Visible;
            }
            finally
            {
                if (agentStatusLoad == load)
                {
                    agentStatusLoad = null;
                    spinner.IsActive = false; spinner.Visibility = Visibility.Collapsed;
                }
                load.Dispose();
            }
        }
    }

    private async Task ChangeAgent(string id, string action)
    {
        await vm.Client.Post("api/v1/services/" + id, new { action });
        if (page == "agents" && desiredPage == page) await ShowPage(page);
    }

    private void RenderAgentRows(StackPanel rows, JsonArray services, bool current)
    {
        rows.Children.Clear();
        foreach (var value in services.OfType<JsonObject>())
        {
            var id = value["id"]!.ToString();
            var connection = value["timed_out"]?.GetValue<bool>() == true ? "Status check timed out." :
                value["ready"]!.GetValue<bool>() ? "Reachable" : "Disconnected";
            var owner = value["owned"]!.GetValue<bool>() ? "Managed by this app" : "Unmanaged";
            var actions = Row(Command(Locale.Text("Start"), Symbol.Play, () => ChangeAgent(id, "start")),
                Icon(Symbol.Stop, Locale.Text("Stop managed service"), async () => {
                    if (await Confirm(Locale.Text("Stop service"), Locale.Text("Stop the app-managed service ") + id)) await ChangeAgent(id, "stop"); }),
                Icon(Symbol.Refresh, Locale.Text("Restart managed service"), async () => {
                    if (await Confirm(Locale.Text("Restart service"), id)) await ChangeAgent(id, "restart"); }),
                Icon(Symbol.Document, Locale.Text("View logs"), async () => {
                    var log = await vm.Client.Get("api/v1/logs/" + id);
                    await Form(id + Locale.Text(" log"), Stack(Text(log["text"]!.ToString())), Locale.Text("Done")); }));
            actions.IsHitTestVisible = current;
            foreach (var button in actions.Children.OfType<Button>()) button.IsEnabled = current;
            var identity = Text(id == "zonos3" ? "ZONOS3-Mini" : AgentName(id), 18);
            identity.FontWeight = Microsoft.UI.Text.FontWeights.SemiBold;
            var status = Text($"{DisplayVersion(value["version"])} · {Locale.Text(connection)} · {Locale.Text(owner)}", 13);
            var details = Stack(identity, status);
            details.Spacing = 6;
            if (id != "zonos3")
            {
                var pick = Command(vm.ModelName(vm.EffectiveModel(id, vm.WorkspaceId)), Symbol.Switch, () => QuickModels(id));
                var model = (TextBlock)((StackPanel)pick.Content).Children.Last();
                model.MaxWidth = 195;
                model.TextTrimming = TextTrimming.CharacterEllipsis;
                SetButtonLabel(pick, Locale.Text("Model and API") + " · " + model.Text);
                Microsoft.UI.Xaml.Automation.AutomationProperties.SetAutomationId(pick, "AgentModel-" + id);
                details.Children.Add(pick);
            }
            var path = Text(value["path"]!.ToString(), 12);
            path.Foreground = BrushFor("TextFillColorSecondaryBrush");
            details.Children.Add(path);
            rows.Children.Add(ItemRow(details, actions));
        }
    }

    private string RecognitionSummary(JsonNode entry)
    {
        string reason = entry["reason"]?.ToString() switch
        {
            "short" => "Short recording", "long" => "Long recording", "pressure" => "GPU or memory pressure",
            "workspace" => "Workspace model", "speed" => "Speed first", "quality" => "Quality first",
            "fallback" => "Alternate local model", _ => "Use bound model"
        };
        return string.Join("   ·   ", vm.ModelName(entry["model"]?.ToString()), Locale.Text(reason),
            Locale.Format("Total: {0:0.00} s", entry["elapsed_ms"]!.GetValue<double>() / 1000));
    }

    private ScrollViewer RecognitionHistory()
    {
        var rows = Stack();
        int revision = 0;
        async Task Refresh()
        {
            var workspace = vm.WorkspaceId;
            int request = ++revision;
            var data = await vm.Client.Get("api/v1/voice/history?workspace_id=" + Uri.EscapeDataString(workspace));
            if (request != revision || workspace != vm.WorkspaceId) return;
            rows.Children.Clear();
            foreach (var item in data.AsArray().OfType<JsonObject>())
            {
                var details = new List<string> { DateTimeOffset.Parse(item["at"]!.ToString()).ToLocalTime().ToString("HH:mm:ss"),
                    Locale.Format("Audio: {0:0.0} s", item["duration_ms"]!.GetValue<double>() / 1000) };
                if (item["wait_ms"] is JsonNode wait)
                    details.Add(Locale.Format("Queue: {0:0.00} s", wait.GetValue<double>() / 1000));
                if (item["load_ms"] is JsonNode load)
                    details.Add(Locale.Format("Model load: {0:0.00} s", load.GetValue<double>() / 1000));
                if (item["peak_mib"] is JsonNode peak)
                    details.Add(Locale.Format("Sampled peak: {0:0.00} GiB", peak.GetValue<double>() / 1024));
                var title = Stack(Text(RecognitionSummary(item)), ResourceHint(string.Join("   ·   ", details)));
                title.Spacing = 4;
                rows.Children.Add(ItemRow(title, Text(Locale.Status(item["status"]?.ToString()))));
            }
            if (rows.Children.Count == 0) rows.Children.Add(ResourceHint(Locale.Text("No recognitions in this session")));
        }
        var header = ItemRow(Text(Locale.Text("This session"), 16), Icon(Symbol.Refresh, Locale.Text("Refresh"), Refresh));
        var viewer = new ScrollViewer { Content = Stack(header, rows) };
        viewer.Loaded += (_, _) => Run(Refresh, false);
        return viewer;
    }

    private int voiceTab;
    private void VoicePage()
    {
        var pivot = new Pivot();
        var search = vm.State["preferences"]!.AsArray().First(p => p!["id"]!.ToString() == "search")!;
        var connection = Combo(Locale.Text("Search connection"), vm.State["providers"]!.AsArray().Where(p => p!["protocol"]!.ToString() is "brave" or "tavily" or "searxng").Select(p => new Choice(p!["id"]!.ToString(), p["name"]!.ToString())), search["provider_id"]?.ToString());
        var enabled = new ToggleSwitch { OnContent = Locale.Text("On"), OffContent = Locale.Text("Off"), Header = Locale.Text("Search the web"), IsOn = search["enabled"]?.GetValue<bool>() ?? false };
        var language = Field(Locale.Text("Language"), search["language"]?.ToString() ?? "en"); var region = Field(Locale.Text("Region"), search["region"]?.ToString() ?? "us"); var count = Number(Locale.Text("Result count"), search["count"]?.GetValue<double>() ?? 5, 1, 10);
        void AdaptSearch()
        {
            var protocol = vm.State["providers"]!.AsArray().FirstOrDefault(p => p!["id"]!.ToString() == Selected(connection))?["protocol"]?.ToString();
            language.IsEnabled = protocol is "brave" or "searxng"; region.IsEnabled = protocol == "brave";
        }
        connection.SelectionChanged += (_, _) => AdaptSearch(); AdaptSearch();
        var test = Field(Locale.Text("Test query"), "technology news"); var results = new TextBox { IsReadOnly = true, AcceptsReturn = true, TextWrapping = TextWrapping.Wrap, MinHeight = 160, MaxHeight = 400 };
        var searchPanel = Stack(enabled, connection, language, region, count, Command(Locale.Text("Save search settings"), Symbol.Save, async () =>
        {
            if (enabled.IsOn && !await Confirm(Locale.Text("Enable search"), Locale.Text("The selected search service receives your query when you turn on web search in chat."))) return;
            await vm.Client.Put("api/v1/preferences/search", new { values = new { enabled = enabled.IsOn, provider_id = Selected(connection), language = language.Text, region = region.Text, count = (int)count.Value } }); await vm.Refresh(); ShowInfo(Locale.Text("Search settings saved."));
        }), test, Command(Locale.Text("Test search"), Symbol.Find, async () => { results.Text = (await vm.Client.Post("api/v1/search/test", new { query = test.Text })).ToJsonString(new() { WriteIndented = true }); }), results);
        pivot.Items.Add(new PivotItem { Header = Locale.Text("Web search"), Content = new ScrollViewer { Content = searchPanel } });
        var voice = vm.State["preferences"]!.AsArray().First(p => p!["id"]!.ToString() == "voice")!;
        var inputs = Combo(Locale.Text("Microphone"), audio.Inputs.Select((name, i) => new Choice(i.ToString(), name)), inputDevice.ToString());
        var outputs = Combo(Locale.Text("Playback device"), new[] { new Choice("-1", Locale.Text("System default")) }.Concat(audio.Outputs.Select((name, i) => new Choice(i.ToString(), name))), outputDevice.ToString());
        inputs.SelectionChanged += (_, _) => { if (int.TryParse(Selected(inputs), out var id)) inputDevice = id; };
        outputs.SelectionChanged += (_, _) => { if (int.TryParse(Selected(outputs), out var id)) outputDevice = id; };
        var autoSpeak = new ToggleSwitch { OnContent = Locale.Text("On"), OffContent = Locale.Text("Off"), Header = Locale.Text("Read replies aloud automatically"), IsOn = voice["auto_speak"]?.GetValue<bool>() ?? false };
        var sample = Field(Locale.Text("Preview text"), Locale.Text("Hello, I'm Jui. What would you like to work on today?"), true);
        Button VoiceBinding(string id, string label) => Command(Locale.Text(label) + " · " + vm.ModelName(vm.EffectiveModel(id, vm.WorkspaceId)), Symbol.Switch, () => QuickModels(id));
        var recognition = Combo(Locale.Text("Chat recognition mode"), new Choice[] {
            new("bound", Locale.Text("Use bound model")),
            new("auto", Locale.Text("Automatic") + " · Cohere / FireRed"),
            new("speed", Locale.Text("Speed first") + " · Cohere"),
            new("quality", Locale.Text("Quality first") + " · FireRed")
        }, voice["recognition"]?.ToString() ?? "bound");
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetAutomationId(recognition, "RecognitionMode");
        var voicePanel = Stack(VoiceBinding("asr", "Speech recognition"), recognition,
            VoiceBinding("tts", "Speech output"), inputs, outputs, autoSpeak,
            Command(Locale.Text("Save voice preferences"), Symbol.Save, async () =>
            {
                await vm.Client.Put("api/v1/preferences/voice", new { values = new {
                    auto_speak = autoSpeak.IsOn, recognition = Selected(recognition)
                } });
                await vm.Refresh();
                ShowInfo(Locale.Text("Saved."));
            }), sample, Row(Command(Locale.Text("Preview"), Symbol.Volume, () => Speak(sample.Text)),
                Icon(Symbol.Stop, Locale.Text("Stop playback"), () => { StopSpeech(); return Task.CompletedTask; })));
        pivot.Items.Add(new PivotItem { Header = Locale.Text("Voice and devices"), Content = new ScrollViewer { Content = voicePanel } });
        pivot.Items.Add(new PivotItem { Header = Locale.Text("Recognition history"), Content = RecognitionHistory() });
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetAutomationId(pivot, "VoiceTabs");
        pivot.SelectedIndex = voiceTab;
        pivot.SelectionChanged += (_, e) => { if (ReferenceEquals(e.OriginalSource, pivot) && pivot.SelectedIndex >= 0) voiceTab = pivot.SelectedIndex; };
        pageHost.Children.Add(pivot);
    }

    private StackPanel ApprovalPanel(JsonNode value)
    {
        var status = value["status"]!.ToString(); var id = value["id"]!.ToString();
        var preview = value["preview"]?.ToString() ?? "";
        var panel = Stack(Text($"{value["agent"]} · {Locale.Status(value["action"]?.ToString())}", 16), Text(Locale.Format("Task {0} · {1}", value["run_id"]?.ToString()[..8], Locale.Status(status)), 12), Text(value["workspace"]?.ToString() ?? Locale.Text("Workspace not recorded"), 12), new TextBox { Text = preview, IsReadOnly = true, AcceptsReturn = true, TextWrapping = TextWrapping.Wrap, MaxHeight = 300, FontFamily = new Microsoft.UI.Xaml.Media.FontFamily("Cascadia Mono") });
        if (value["decision"]?.ToString() == "allowlist") panel.Children.Add(Text(Locale.Text("Approved by allowlist"), 12));
        if (status == "pending")
            panel.Children.Add(Row(Command(Locale.Text("Approve once"), Symbol.Accept, async () =>
            {
                if (!await Confirm(Locale.Text("Approve action"), preview)) return;
                await vm.Client.Post($"api/v1/approvals/{id}/decision", new { accept = true }); if (page == "tools") await ShowPage("tools"); else await RefreshPendingApprovals();
            }), Command(Locale.Text("Reject"), Symbol.Cancel, async () => { await vm.Client.Post($"api/v1/approvals/{id}/decision", new { accept = false }); if (page == "tools") await ShowPage("tools"); else await RefreshPendingApprovals(); })));
        return panel;
    }
    private async Task ToolsPage()
    {
        var body = new StackPanel { Spacing = 16 }; var prefs = vm.State["preferences"]!.AsArray().First(p => p!["id"]!.ToString() == "tools")!;
        var switches = new Dictionary<string, ToggleSwitch>();
        foreach (var (id, label) in new[] { ("skip_bounded_approval", Locale.Text("No approval for listed operations")), ("workspace", Locale.Text("Workspace files (writes require approval)")), ("git", Locale.Text("Git status (read-only)")), ("desktop", Locale.Text("Restricted desktop tools")), ("commands", Locale.Text("Shell commands (approve each command, run as the current user)")) })
        {
            var toggle = new ToggleSwitch { OnContent = Locale.Text("On"), OffContent = Locale.Text("Off"), Header = label, IsOn = prefs[id]?.GetValue<bool>() ?? false }; switches[id] = toggle; body.Children.Add(toggle);
            if (id == "skip_bounded_approval")
            {
                Microsoft.UI.Xaml.Automation.AutomationProperties.SetAutomationId(toggle, "BoundedApproval");
                body.Children.Add(Text(Locale.Text("OpenClaw, Hermes and OpenCode: list or read workspace files, check disk space or Git status, and open the Jui project folder. Other agent tools ask every time. Disabled tools stay blocked."), 13));
            }
        }
        body.Children.Add(Command(Locale.Text("Save tool settings"), Symbol.Save, async () => { await vm.Client.Put("api/v1/preferences/tools", new { values = switches.ToDictionary(x => x.Key, x => x.Value.IsOn) }); await vm.Refresh(); ShowInfo(Locale.Text("Tool settings saved.")); }));
        body.Children.Add(Text(Locale.Text("Approval history"), 20));
        Scrolled(body);
        foreach (var value in (await vm.Client.Get("api/v1/approvals")).AsArray().Reverse()) body.Children.Add(ApprovalPanel(value!));
    }

    private Action<JsonNode?>? renderUpdate;
    private void UpdateBadge(JsonNode? job)
    {
        int count = UpdatePresentation.Available(job);
        updateButton.Visibility = count > 0 ? Visibility.Visible : Visibility.Collapsed;
        updateButton.Content = Row(new SymbolIcon(Symbol.Download), Text(count.ToString()));
        SetButtonLabel(updateButton, Locale.Format("Agent updates available: {0}", count));
    }
    private static readonly string[] UpdateTools = ["openclaw", "opencode", "hermes"];
    private static string AgentName(string id) => id switch { "openclaw" => "OpenClaw", "opencode" => "OpenCode", _ => "Hermes" };
    private async Task UpdatesPage()
    {
        var rows = new StackPanel { Spacing = 12 };
        var controls = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8 };
        Func<bool, Task>? start = null;
        var check = Command(Locale.Text("Check for updates"), Symbol.Refresh, () => start!(false));
        var install = Command(Locale.Text("Install stable updates"), Symbol.Download, () => start!(true));
        var actions = new ContentControl { Content = Row(check, install), IsTabStop = false };
        controls.Children.Add(actions);
        controls.Children.Add(Icon(Symbol.Document, Locale.Text("Update log"), async () => {
            var value = await vm.Client.Get("api/v1/logs/updates");
            await Form(Locale.Text("Update log"), Stack(Text(value["text"]!.ToString())), Locale.Text("Done"));
        }));
        var prefs = vm.State["preferences"]!.AsArray().FirstOrDefault(p => p?["id"]?.ToString() == "updates");
        var auto = new ToggleSwitch { IsOn = prefs?["automatic"]?.GetValue<bool>() == true, OnContent = Locale.Text("On"), OffContent = Locale.Text("Off"), IsEnabled = prefs != null };
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetAutomationId(auto, "AutomaticAgentChecks");
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetName(auto, Locale.Text("Check for Agent updates daily"));
        var stamp = Text("", 13);
        stamp.Foreground = BrushFor("TextFillColorSecondaryBrush");
        bool restoring = false;
        auto.Toggled += (_, _) =>
        {
            if (restoring) return;
            Run(async () =>
            {
                auto.IsEnabled = false;
                try
                {
                    var saved = await vm.Client.Put("api/v1/preferences/updates", new { values = new { automatic = auto.IsOn } });
                    if (prefs != null) prefs["automatic"] = saved["automatic"]!.GetValue<bool>();
                }
                catch { restoring = true; auto.IsOn = !auto.IsOn; restoring = false; throw; }
                finally { auto.IsEnabled = true; }
            });
        };
        Scrolled(Stack(ItemRow(Stack(Text(Locale.Text("Check for Agent updates daily"), 16), stamp), auto), controls, rows));
        JsonArray? targets = null;
        JsonNode? last = null;
        bool submitting = false, loaded = false;
        int revision = 0;
        start = Start;
        JsonNode? Dest(string id) => targets?.FirstOrDefault(t => t?["id"]?.ToString() == id);
        string Location(JsonNode? t) => t?["root"]?.ToString() is { Length: > 0 } p ? p : t?["entry"]?.ToString() ?? Locale.Text("Unknown");
        void Draw()
        {
            rows.Children.Clear();
            string? status = last?["status"]?.ToString();
            stamp.Text = DateTimeOffset.TryParse(last?["updated"]?.ToString(), out var checkedAt)
                ? Locale.Format("Last activity: {0}", checkedAt.ToLocalTime().ToString("g"))
                : Locale.Text("No checks recorded");
            bool active = status is "running" or "queued";
            actions.IsEnabled = loaded && !active && !submitting;
            install.IsEnabled = targets?.Any(t => t?["valid"]?.GetValue<bool>() == true) == true;
            var result = last?["result"];
            var tools = last?["tools"] ?? result?["tools"];
            if (last != null)
                rows.Children.Add(Text($"{Locale.Text(last["apply"]?.GetValue<bool>() == true ? "Install updates" : "Check for updates")} · {Locale.Status(UpdatePresentation.Status(last))}", 18));
            if (active && tools is JsonObject obj && obj.Count > 0)
            {
                int done = obj.Count(kv => kv.Value?["phase"]?.ToString() is "Updated" or "Up to date" or "Update available" or "Deferred" or "Failed");
                rows.Children.Add(Text(Locale.Format("Finished tools: {0} / {1}", done, UpdateTools.Length)));
                rows.Children.Add(new ProgressBar { Maximum = UpdateTools.Length, Value = done });
            }
            foreach (string id in UpdateTools)
            {
                var t = tools?[id]; var dest = Dest(id);
                var (phase, errorDetail) = UpdatePresentation.Tool(last, id);
                var box = Stack(Text(AgentName(id) + " · " + Locale.Text(phase), 18),
                    Text(Location(t ?? dest)));
                var before = t?["installed"] ?? result?["installed_after"]?[id] ?? result?["installed"]?[id];
                var latest = t?["latest"] ?? result?["latest_releases"]?[id];
                if (before != null || latest != null)
                    box.Children.Add(Text(Locale.Text("Installed: ") + DisplayVersion(before) + "   " + Locale.Text("Latest stable: ") + DisplayVersion(latest)));
                if (active && DateTimeOffset.TryParse(t?["since"]?.ToString(), out var since))
                    box.Children.Add(Text(Locale.Format("Stage started at {0}", since.ToLocalTime().ToString("T"))));
                if ((errorDetail ?? dest?["reason"]?.GetValue<string>()) is { Length: > 0 } detail)
                    box.Children.Add(Text(Locale.Text(detail)));
                rows.Children.Add(ItemRow(box, new SymbolIcon(phase is "Updated" or "Up to date" ? Symbol.Accept : phase == "Update available" ? Symbol.Download : phase == "Failed" ? Symbol.ReportHacked : Symbol.Sync)));
            }
            if (last?["error"]?.ToString() is { Length: > 0 } error) rows.Children.Add(Text(Locale.Text(error)));
            if (tools == null && result?["deferred"] is JsonArray deferred)
                foreach (var d in deferred) rows.Children.Add(Text(d?.ToString() ?? ""));
        }
        void Receive(JsonNode? job) { revision++; last = job; Draw(); }
        renderUpdate = Receive;
        Draw();
        try {
            int request = revision;
            var responses = await Task.WhenAll(vm.Client.Get("api/v1/updates"), vm.Client.Get("api/v1/updates/targets"));
            var history = responses[0].AsArray();
            if (revision == request) last = history.LastOrDefault();
            Draw();
            targets = responses[1].AsArray();
            loaded = true; Draw();
        } catch { Draw(); throw; }
        async Task Start(bool apply)
        {
            if (submitting || !loaded) return;
            submitting = true; Draw();
            try {
                if (apply && !await Confirm(Locale.Text("Install updates"),
                    Locale.Text("Only the original installations listed below will be updated. Unverified paths are skipped.") + "\n\n"
                    + string.Join("\n", UpdateTools.Select(id => AgentName(id) + ": " + Location(Dest(id))))
                    + "\n\n" + Locale.Text("Idle agent services managed by this app will stop before official stable updates are installed. Running external instances and uncommitted Hermes changes defer updates. Models and NVIDIA/CUDA components are excluded."))) return;
                int request = revision;
                var job = await vm.Client.Post("api/v1/updates/" + (apply ? "apply" : "check"), apply ? new { stop_owned = true } : null);
                if (revision == request) { job["apply"] = apply; Receive(job); }
            } finally { submitting = false; Draw(); }
        }
    }
    private void SettingsPage()
    {
        var language = Combo(Locale.Text("Display language"), new[] { new Choice("en-US", "English"), new Choice("zh-CN", "简体中文") }, Locale.Language);
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetAutomationId(language, "DisplayLanguage");
        language.SelectionChanged += (_, _) =>
        {
            if (language.SelectedItem is Choice choice && choice.Id != Locale.Language) Run(() => SetLanguage(choice.Id));
        };
        FrameworkElement PreheatOption(string key, string label, string automationId)
        {
            var option = new ToggleSwitch {
                IsEnabled = PreheatPreferences?[key] != null,
                IsOn = PreheatPreferences?[key]?.GetValue<bool>() == true,
                OnContent = Locale.Text("On"), OffContent = Locale.Text("Off")
            };
            Microsoft.UI.Xaml.Automation.AutomationProperties.SetName(option, label);
            Microsoft.UI.Xaml.Automation.AutomationProperties.SetAutomationId(option, automationId);
            option.Toggled += (_, _) =>
            {
                if (!option.IsEnabled) return;
                Run(async () =>
                {
                    option.IsEnabled = false;
                    try
                    {
                        var values = new Dictionary<string, bool> { [key] = option.IsOn };
                        var saved = await vm.Client.Put("api/v1/preferences/preheat", new { values });
                        if (PreheatPreferences is { } current) current[key] = saved[key]!.GetValue<bool>();
                    }
                    catch { option.IsOn = !option.IsOn; throw; }
                    finally { option.IsEnabled = true; }
                });
            };
            return ItemRow(Text(label, 16), option);
        }
        var typing = PreheatOption("typing", Locale.Text("Preload Bonsai while typing"), "PreheatWhileTyping");
        var specialists = PreheatOption("specialists", Locale.Text("Prepare Jina and Nemotron on CPU"), "PreheatSpecialists");
        var cohere = PreheatOption("cohere", Locale.Text("Prepare Cohere on CPU when recording or choosing audio"), "PreheatCohere");
        var firered = PreheatOption("firered", Locale.Text("Prepare FireRed runtime on CPU when recording or choosing audio"), "PreheatFireRed");
        Scrolled(Stack(language, typing, specialists, firered, cohere, Text("JuiAI Terminal", 24), Text("WinUI 3 · Windows App SDK 2.6.5 · .NET 10"), Text(vm.Client.Root), Text(Locale.Text("Current user · Local API · Encrypted API keys")), Command(Locale.Text("Export diagnostics"), Symbol.Download, async () => await Export("JuiAI-diagnostics", (await vm.Client.Get("api/v1/diagnostics")).ToJsonString(new() { WriteIndented = true }))), Command(Locale.Text("View backend log"), Symbol.Document, async () => { var value = await vm.Client.Get("api/v1/logs/workbench"); await Form(Locale.Text("Backend log"), Stack(Text(value["text"]!.ToString())), Locale.Text("Done")); }), Command(Locale.Text("Resume task execution"), Symbol.Refresh, async () =>
        {
            if (await Confirm(Locale.Text("Resume task execution"), Locale.Text("Stop agent services managed by this app and clear the uncertain task state after confirming that the previous action has stopped. Existing tasks will not rerun and external services will continue running.")))
            {
                foreach (var id in new[] { "openclaw", "hermes", "opencode" }) await vm.Client.Post("api/v1/services/" + id, new { action = "stop" }); await vm.Refresh(); ShowInfo(Locale.Text("Managed agents stopped. You can submit a new task."));
            }
        })));
    }
}
