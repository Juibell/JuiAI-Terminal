using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Controls;
using System.Text.Json.Nodes;
using JuiAI.ControlCenter.Controls;
using JuiAI.ControlCenter.ViewModels;
using Windows.ApplicationModel.DataTransfer;
using Windows.Storage.Pickers;
using WinRT.Interop;

namespace JuiAI.ControlCenter;

public sealed partial class MainWindow
{
    private StackPanel? messages;
    private StackPanel? trace;
    private TextBox? input;
    private TextBox? startupDraft;
    private bool? searchThisSession;
    private static TextBox MessageBox() => new() { AcceptsReturn = true, TextWrapping = TextWrapping.Wrap, MinHeight = 86, MaxHeight = 180, PlaceholderText = Locale.Text("Message Jui"), HorizontalAlignment = HorizontalAlignment.Stretch };
    private ComboBox? mode;
    private ComboBox? chatModel;
    private CheckBox? useMemory;
    private CheckBox? useSearch;
    private TextBlock? liveText;
    private TextBlock? attachment;
    private TextBlock? chatWorkspace;
    private sealed record Draft(string Text, string Mode, string Model, bool Memory, string? Image, string FileName);
    private readonly Dictionary<string, Draft> drafts = [];
    private string? editingKey;
    private bool sending;
    private bool preheating;
    private long lastTypingPreheat;
    private long lastSpecialistHint;
    private Button? preheatButton;
    private JsonNode? PreheatPreferences => vm.State["preferences"]?.AsArray()
        .FirstOrDefault(p => p?["id"]?.ToString() == "preheat");

    private string? ChatModelId()
    {
        var selected = Selected(chatModel!);
        return selected.Length > 0 ? selected : vm.EffectiveModel("main", ChatTarget().Workspace);
    }

    private void PrepareSpecialists()
    {
        if (GamePriority || PreheatPreferences?["specialists"]?.GetValue<bool>() != true
            || (lastSpecialistHint != 0 && Environment.TickCount64 - lastSpecialistHint < 15000)) return;
        lastSpecialistHint = Environment.TickCount64;
        PrepareCpu("models/prepare-specialists");
    }

    private void PrepareRecognition(string? provider)
    {
        var key = provider switch { "cohere2" => "cohere", "firered" => "firered", _ => null };
        if (!GamePriority && key != null && PreheatPreferences?[key]?.GetValue<bool>() == true)
            PrepareCpu($"models/prepare-{key}");
    }

    private void PrepareCpu(string endpoint)
    {
        Run(async () =>
        {
            // Do not send draft text, paths or audio with a preparation hint.
            try { await vm.Client.Post($"api/v1/{endpoint}", new { }, seconds: 3); }
            catch (Exception e) when (e is HttpRequestException or OperationCanceledException or InvalidOperationException)
            {
                // A missed hint must never interrupt typing or block normal cold inference.
            }
        }, false);
    }

    private void BindPreheat(Grid toolbar, TextBlock status)
    {
        var editor = input!;
        int revision = 0;
        Button button = null!;
        void UpdateAvailability()
        {
            var id = ChatModelId();
            button.IsEnabled = !preheating && !GamePriority && id is "bonsai" or "muse15" or "qwen38";
            ToolTipService.SetToolTip(button, GamePriority ? Locale.Text("Serial GPU · Preloading off")
                : Locale.Text("Preload local model") + " · " + vm.ModelName(id));
        }
        async Task Prepare(bool typing)
        {
            var id = ChatModelId();
            if (id == null || GamePriority || preheating || editor != input || page != "chat") return;
            preheating = true;
            int attempt = ++revision;
            var icon = button.Content;
            button.IsEnabled = false;
            button.Content = new ProgressRing { IsActive = true, Width = 20, Height = 20 };
            status.Text = Locale.Text("Loading local model…");
            try
            {
                var response = await vm.Client.Post("api/v1/models/preheat", new { model_ref = id, typing }, seconds: 270);
                status.Text = ChatModelId() != id ? "" : response["status"]?.ToString() switch
                {
                    "ready" => Locale.Text("Model preloaded"),
                    "busy" => Locale.Text("Preload skipped · busy"),
                    _ => Locale.Text("Preload unavailable")
                };
            }
            catch
            {
                status.Text = Locale.Text("Preload unavailable");
                if (!typing) throw;
            }
            finally
            {
                preheating = false;
                button.Content = icon;
                UpdateAvailability();
                if (button != preheatButton && preheatButton != null)
                    preheatButton.IsEnabled = !GamePriority && ChatModelId() is "bonsai" or "muse15" or "qwen38";
                _ = ClearStatus(attempt);
            }
        }
        async Task ClearStatus(int attempt)
        {
            await Task.Delay(4500);
            if (attempt == revision && !exiting) status.Text = "";
        }
        button = new Button { Content = new SymbolIcon(Symbol.Play), VerticalAlignment = VerticalAlignment.Bottom };
        preheatButton = button;
        AutomationProperties.SetName(button, Locale.Text("Preload local model"));
        AutomationProperties.SetAutomationId(button, "ChatPreheat");
        button.Click += (_, _) => Run(() => Prepare(false));
        toolbar.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        Grid.SetColumn(button, toolbar.ColumnDefinitions.Count - 1);
        toolbar.Children.Add(button);
        chatModel!.SelectionChanged += (_, _) => { status.Text = ""; UpdateAvailability(); };
        UpdateAvailability();

        // A local translation or web specialist would have to evict a prewarmed main model.
        var delay = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(650) };
        editor.Unloaded += (_, _) => delay.Stop();
        editor.TextChanged += (_, _) =>
        {
            if (editor.FocusState == FocusState.Unfocused || string.IsNullOrWhiteSpace(editor.Text)
                || GamePriority || (PreheatPreferences?["typing"]?.GetValue<bool>() != true
                    && PreheatPreferences?["specialists"]?.GetValue<bool>() != true)) return;
            if (!delay.IsEnabled) delay.Start();
        };
        delay.Tick += (_, _) =>
        {
            delay.Stop();
            if (editor != input || page != "chat" || editor.FocusState == FocusState.Unfocused
                || string.IsNullOrWhiteSpace(editor.Text) || sending || preheating || vm.RunId != null
                || attachedImage != null || GamePriority) return;
            var draft = editor.Text.TrimStart();
            bool translation = draft.Contains("翻译") || draft.Contains("译成")
                || draft.Contains("translate", StringComparison.OrdinalIgnoreCase);
            if (!translation && PreheatPreferences?["specialists"]?.GetValue<bool>() == true
                && draft.Length >= 8 && !draft.StartsWith('@')
                && Selected(mode!) is "auto" or "smart" && Selected(performancePicker!) != "fast"
                && Selected(chatModel!).Length == 0 && ChatModelId() is "bonsai" or "qwen38" or "muse15"
                && (useSearch?.IsChecked == true || draft.Length >= 48 || draft.Contains("比较")
                    || draft.Contains("评估") || draft.Contains("然后") || draft.Contains("compare", StringComparison.OrdinalIgnoreCase)))
            {
                PrepareSpecialists();
                return;
            }
            if (PreheatPreferences?["typing"]?.GetValue<bool>() != true
                || Environment.TickCount64 - lastTypingPreheat < 30000 || ChatModelId() != "bonsai"
                || Selected(mode!) is not ("auto" or "chat")
                || (Selected(mode!) == "auto" && (vm.EffectiveModel("decision", ChatTarget().Workspace) != "bonsai"
                    || (useSearch?.IsChecked == true && Selected(performancePicker!) != "fast")
                    || translation))) return;
            lastTypingPreheat = Environment.TickCount64;
            Run(() => Prepare(true));
        };
    }

    private void RememberDraft()
    {
        if (editingKey == null || input == null) return;
        drafts[editingKey] = new(input.Text, Selected(mode!), Selected(chatModel!), useMemory!.IsChecked == true, attachedImage, attachment!.Text);
    }
    private void RestoreDraft()
    {
        editingKey = vm.ConversationId ?? "new:" + vm.WorkspaceId;
        var draft = drafts.GetValueOrDefault(editingKey);
        input!.Text = draft?.Text ?? "";
        input.SelectionStart = input.Text.Length;
        attachedImage = draft?.Image;
        attachment!.Text = draft?.FileName ?? "";
        attachment.Visibility = attachedImage == null ? Visibility.Collapsed : Visibility.Visible;
        useMemory!.IsChecked = draft?.Memory ?? true;
        mode!.SelectedItem = mode.Items.OfType<Choice>().FirstOrDefault(x => x.Id == draft?.Mode) ?? mode.Items[0];
        chatModel!.SelectedItem = chatModel.Items.OfType<Choice>().FirstOrDefault(x => x.Id == draft?.Model) ?? chatModel.Items[0];
    }
    private string? attachedImage;
    private string liveRun = "";
    private ScrollViewer? chatScroll;
    private DispatcherTimer? recordTimer;
    private string? recordingStatus;
    private (string? Conversation, string Workspace) recordingTarget;
    private (string? Conversation, string Workspace)? draftTarget;
    private string? pendingTranscript;
    private TextBlock? composerStatus;
    private Action? updateApprovalLayout;

    private (string? Conversation, string Workspace) ChatTarget() =>
        (vm.ConversationId, vm.ConversationId != null && currentConversation?["id"]?.ToString() == vm.ConversationId
            ? currentConversation["workspace_id"]!.ToString() : vm.WorkspaceId);

    private void RestoreTranscript()
    {
        if (page == "chat" && input != null && pendingTranscript != null && draftTarget == ChatTarget())
        {
            input.Text = pendingTranscript;
            pendingTranscript = null; draftTarget = null;
        }
    }

    private void SetRecordingStatus(string? key)
    {
        recordingStatus = key;
        if (composerStatus == null) return;
        composerStatus.Text = key == null ? "" : Locale.Text(key);
        composerStatus.Visibility = key == null ? Visibility.Collapsed : Visibility.Visible;
    }

    private async Task ChatPage()
    {
        var grid = new Grid { ColumnSpacing = 16 };
        BindProgress(grid);
        grid.RowDefinitions.Add(new RowDefinition());
        grid.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(210) });
        grid.ColumnDefinitions.Add(new ColumnDefinition());
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(270) });
        var history = new ListView { ItemsSource = vm.Conversations, SelectionMode = ListViewSelectionMode.Single, HorizontalContentAlignment = HorizontalAlignment.Stretch };
        history.SelectedItem = vm.Conversations.FirstOrDefault(c => c.Id == vm.ConversationId);
        history.SelectionChanged += (_, _) =>
        {
            if (history.SelectedItem is not Choice choice || choice.Id == vm.ConversationId || sending) return;
            RememberDraft();
            vm.ConversationId = choice.Id;
            RestoreDraft();
            trace?.Children.Clear();
            TrackProgress(null);
            Run(async () => { await LoadConversation(); await RefreshPendingApprovals(); });
        };
        var left = new Grid { RowSpacing = 12, Padding = new Thickness(0, 4, 12, 0), BorderThickness = new Thickness(0, 0, 1, 0), BorderBrush = BrushFor("DividerStrokeColorDefaultBrush") };
        left.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto }); left.RowDefinitions.Add(new RowDefinition());
        left.Children.Add(Text(Locale.Text("Recent conversations"), 16));
        Grid.SetRow(history, 1); left.Children.Add(history); grid.Children.Add(left);
        var center = new Grid { RowSpacing = 12 }; center.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto }); center.RowDefinitions.Add(new RowDefinition()); center.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto }); Grid.SetColumn(center, 1); grid.Children.Add(center);
        mode = Combo(Locale.Text("Routing"), new[] { new Choice("auto", Locale.Text("Automatic routing")), new("smart", Locale.Text("Smart routing")), new("chat", Locale.Text("Chat with Jui only")), new("general", "OpenClaw"), new("code", "OpenCode"), new("research", "Hermes"), new("pipeline", Locale.Text("Coordinate three agents")) });
        AutomationProperties.SetAutomationId(mode, "ChatRouting");
        chatModel = Combo(Locale.Text("Main model for this message"), new[] { new Choice("", Locale.Text("Use the default main model")) }.Concat(vm.ModelChoices("text", true)));
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetAutomationId(chatModel, "ChatTurnBrain");
        ToolTipService.SetToolTip(chatModel, Locale.Text("Applies only to the next message"));
        var toolbar = new Grid { ColumnSpacing = 12 }; toolbar.ColumnDefinitions.Add(new ColumnDefinition()); toolbar.ColumnDefinitions.Add(new ColumnDefinition()); toolbar.Children.Add(mode); Grid.SetColumn(chatModel, 1); toolbar.Children.Add(chatModel);
        mode.MinWidth = chatModel.MinWidth = 0;
        var apiModel = Command(Locale.Text("API model"), Symbol.Library, PickApiModel);
        AutomationProperties.SetAutomationId(apiModel, "ChatApiModel");
        apiModel.VerticalAlignment = VerticalAlignment.Bottom;
        toolbar.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        Grid.SetColumn(apiModel, 2);
        toolbar.Children.Add(apiModel);
        chatWorkspace = Text(Locale.Text("Workspace · ") + ControlViewModel.WorkspaceName(vm.State["workspaces"]!.AsArray().FirstOrDefault(w => w!["id"]!.ToString() == vm.WorkspaceId), vm.WorkspaceId), 12);
        var workspaceHeader = new Grid { ColumnSpacing = 8 };
        workspaceHeader.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        workspaceHeader.ColumnDefinitions.Add(new ColumnDefinition());
        workspaceHeader.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        workspaceHeader.Children.Add(new SymbolIcon(Symbol.Folder) { Height = 20, Width = 20 });
        Grid.SetColumn(chatWorkspace, 1);
        workspaceHeader.Children.Add(chatWorkspace);
        var preloadStatus = Text("", 12);
        preloadStatus.VerticalAlignment = VerticalAlignment.Center;
        preloadStatus.Foreground = BrushFor("TextFillColorSecondaryBrush");
        Grid.SetColumn(preloadStatus, 2);
        workspaceHeader.Children.Add(preloadStatus);
        preloadStatus.MaxWidth = 165;
        var speed = PerformancePicker();
        var speedLabel = Text(Locale.Text("Inference preference"), 12);
        speedLabel.VerticalAlignment = VerticalAlignment.Center;
        speedLabel.Foreground = BrushFor("TextFillColorSecondaryBrush");
        workspaceHeader.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        Grid.SetColumn(speedLabel, 3);
        workspaceHeader.Children.Add(speedLabel);
        workspaceHeader.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        Grid.SetColumn(speed, 4);
        workspaceHeader.Children.Add(speed);
        workspaceHeader.SizeChanged += (_, _) =>
            speedLabel.Visibility = workspaceHeader.ActualWidth >= 630 ? Visibility.Visible : Visibility.Collapsed;
        chatWorkspace.VerticalAlignment = VerticalAlignment.Center;
        chatWorkspace.MaxLines = 1;
        chatWorkspace.TextTrimming = TextTrimming.CharacterEllipsis;
        center.Children.Add(Stack(workspaceHeader, toolbar));
        messages = new StackPanel { Spacing = 24, Padding = new Thickness(4, 10, 10, 16) };
        chatScroll = new ScrollViewer { Content = messages, HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled }; Grid.SetRow(chatScroll, 1); center.Children.Add(chatScroll);
        input = MessageBox();
        BindPreheat(toolbar, preloadStatus);
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetAutomationId(input, "ChatInput");
        var searchConfigured = vm.State["preferences"]!.AsArray().FirstOrDefault(p => p?["id"]?.ToString() == "search")?["enabled"]?.GetValue<bool>() == true;
        useMemory = new CheckBox { Content = Locale.Text("Use memory"), IsChecked = true };
        useSearch = new CheckBox { Content = Locale.Text("Search the web"), IsChecked = searchConfigured && (searchThisSession ?? true), IsEnabled = searchConfigured };
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetAutomationId(useSearch, "ChatWebSearch");
        useSearch.Checked += (_, _) => searchThisSession = true;
        useSearch.Unchecked += (_, _) => searchThisSession = false;
        void UpdateRouteLabel()
        {
            bool smart = Selected(mode) == "smart";
            useSearch.Content = Locale.Text(smart ? "Search as needed" : "Search the web");
            ToolTipService.SetToolTip(mode, smart ? Locale.Text("Prefer local specialists for code, analysis and images. An explicit model choice takes priority.") : null);
        }
        mode.SelectionChanged += (_, _) => UpdateRouteLabel();
        attachment = Text("");
        var commands = new Grid(); commands.ColumnDefinitions.Add(new ColumnDefinition()); commands.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        commands.Children.Add(Row(useMemory, useSearch));
        var sendButton = Icon(Symbol.Send, Locale.Text("Send"), Send);
        sendButton.Style = (Style)Application.Current.Resources["AccentButtonStyle"];
        AutomationProperties.SetAutomationId(sendButton, "SendMessage");
        var buttons = Row(Icon(Symbol.Attach, Locale.Text("Add an image"), AttachImage), Icon(Symbol.Microphone, Locale.Text("Start or stop recording"), ToggleRecord), Icon(Symbol.Mute, Locale.Text("Stop reading aloud"), () => { StopSpeech(); return Task.CompletedTask; }), Icon(Symbol.Stop, Locale.Text("Stop the current task"), CancelCurrent), sendButton);
        Grid.SetColumn(buttons, 1); commands.Children.Add(buttons);
        commands.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        commands.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        commands.SizeChanged += (_, _) => Grid.SetRow(buttons, commands.ActualWidth < 565 ? 1 : 0);
        composerStatus = Text("", 13);
        SetRecordingStatus(recordingStatus);
        var composer = Stack(compactStatus!, attachment, composerStatus, input, commands);
        composer.Spacing = 8;
        composer.Padding = new Thickness(12);
        composer.Background = BrushFor("CardBackgroundFillColorDefaultBrush");
        composer.BorderBrush = BrushFor("CardStrokeColorDefaultBrush");
        composer.BorderThickness = new Thickness(1);
        composer.CornerRadius = new CornerRadius(8);
        Grid.SetRow(composer, 2); center.Children.Add(composer);
        RestoreDraft();
        if (startupDraft != null && vm.ConversationId == null)
        {
            input.Text = startupDraft.Text;
            input.Select(startupDraft.SelectionStart, startupDraft.SelectionLength);
            startupDraft = null;
        }
        trace = new StackPanel { Spacing = 10 };
        var right = new ScrollViewer { Content = Stack(Text(Locale.Text("Tasks and approvals"), 16), trace, stageList!), HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled };
        Grid.SetColumn(right, 2); grid.Children.Add(right);
        void Adapt()
        {
            var width = pageHost.ActualWidth;
            bool compact = width < 880;
            bool pending = trace.Children.OfType<FrameworkElement>().Any(x => x.Tag is string tag && tag.StartsWith("approval-"));
            bool showTrace = pending || (!compact && (stageList?.Visibility == Visibility.Visible || vm.RunId != null));
            bool showHistory = vm.Conversations.Count > 0 && width >= (showTrace ? 1140 : 895);
            left.Visibility = showHistory ? Visibility.Visible : Visibility.Collapsed;
            grid.ColumnDefinitions[0].Width = new GridLength(showHistory ? 210 : 0);
            right.Visibility = showTrace ? Visibility.Visible : Visibility.Collapsed;
            Grid.SetRow(right, compact ? 1 : 0); Grid.SetColumn(right, compact ? 1 : 2);
            right.MaxHeight = compact ? Math.Min(180, Math.Max(96, grid.ActualHeight * .27)) : double.PositiveInfinity;
            grid.ColumnDefinitions[2].Width = new GridLength(!compact && showTrace ? 258 : 0);
            chatWorkspace.MaxWidth = Math.Max(40, center.ActualWidth - speed.Width - 54);
        }
        grid.SizeChanged += (_, _) => Adapt();
        updateApprovalLayout = Adapt;
        pageHost.Children.Add(grid);
        if (vm.ConversationId != null) await LoadConversation();
        else
        {
            var empty = new StackPanel { Spacing = 10, HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Center };
            var mark = new FontIcon { Glyph = "\uE756", FontSize = 32, Foreground = BrushFor("AccentTextFillColorPrimaryBrush") };
            var title = Text(Locale.Text("New conversation"), 22);
            title.HorizontalAlignment = HorizontalAlignment.Center;
            empty.Children.Add(mark);
            empty.Children.Add(title);
            void FitPlaceholder()
            {
                mark.Visibility = chatScroll!.ActualHeight >= 165 ? Visibility.Visible : Visibility.Collapsed;
                title.Visibility = chatScroll.ActualHeight >= 110 ? Visibility.Visible : Visibility.Collapsed;
            }
            var viewport = chatScroll;
            viewport.SizeChanged += (_, _) => { if (viewport == chatScroll) FitPlaceholder(); };
            FitPlaceholder();
            if (vm.EffectiveModel("main", vm.WorkspaceId) == null)
                empty.Children.Add(Command(Locale.Text("Connect your first model"), Symbol.Add, () => QuickModels("main")));
            else
            {
                var shortcuts = Row();
                foreach (var (route, name) in new[] { ("general", "OpenClaw"), ("code", "OpenCode"), ("research", "Hermes") })
                {
                    var button = new Button { Content = name, MinWidth = 90 };
                    button.Click += (_, _) => { mode.SelectedItem = mode.Items.OfType<Choice>().First(c => c.Id == route); input.Focus(FocusState.Programmatic); };
                    shortcuts.Children.Add(button);
                }
                empty.Children.Add(shortcuts);
            }
            messages.VerticalAlignment = VerticalAlignment.Center;
            messages.Children.Add(empty);
        }
        RestoreTranscript();
        await RefreshPendingApprovals();
    }

    private async Task NewConversation()
    {
        var value = await vm.Client.Post("api/v1/conversations", new { workspace_id = vm.WorkspaceId });
        vm.ConversationId = value["id"]!.ToString(); vm.RunId = null;
        if (editingKey != null) drafts.Remove(editingKey);
        editingKey = vm.ConversationId;
    }
    private async Task LoadConversation()
    {
        if (vm.ConversationId == null || messages == null) return;
        var requested = vm.ConversationId;
        var target = messages;
        var conversation = await vm.Client.Get("api/v1/conversations/" + requested);
        if (page != "chat" || messages != target || requested != vm.ConversationId) return;
        currentConversation = conversation;
        messages.VerticalAlignment = VerticalAlignment.Top;
        RefreshModelButton();
        var workspace = vm.State["workspaces"]!.AsArray().FirstOrDefault(w => w!["id"]!.ToString() == currentConversation["workspace_id"]!.ToString());
        if (chatWorkspace != null) { chatWorkspace.Text = Locale.Text("Workspace · ") + ControlViewModel.WorkspaceName(workspace, currentConversation["workspace_id"]!.ToString()); ToolTipService.SetToolTip(chatWorkspace, workspace?["path"]?.ToString() ?? ""); }
        messages.Children.Clear(); liveText = null;
        foreach (var item in currentConversation["messages"]!.AsArray().Where(m => m?["superseded"]?.GetValue<bool>() != true)) AddMessage(item!);
        var running = currentConversation["runs"]!.AsArray().LastOrDefault(r => r?["status"]?.ToString() is "queued" or "running");
        vm.RunId = running?["id"]?.ToString();
        TrackProgress(running ?? currentConversation["runs"]!.AsArray().LastOrDefault());
        if (running != null)
        {
            liveRun = vm.RunId!;
            liveText = Text(running["output"]?.ToString() ?? "", 15);
            var model = running["reply_model"]?.ToString();
            messages.Children.Add(Stack(Text(model == null ? Locale.Text("Jui · Working") : $"Jui · {model}", 12), liveText));
        }
        chatScroll?.ChangeView(null, double.MaxValue, null);
        RestoreTranscript();
    }
    private void AddMessage(JsonNode item)
    {
        if (messages == null) return;
        var assistant = item["role"]!.ToString() == "assistant";
        var content = item["content"]?.ToString() ?? "";
        var title = assistant ? "Jui" : Locale.Text("You");
        if (assistant && item["reply_model"]?.ToString() is { Length: > 0 } model)
            title += " · " + model;
        var block = Stack(Text(title, 12), MarkdownView.Render(content));
        if (assistant)
            block.Children.Add(Row(Icon(Symbol.Copy, Locale.Text("Copy reply"), () => { var data = new DataPackage(); data.SetText(content); Clipboard.SetContent(data); return Task.CompletedTask; }), Icon(Symbol.Volume, Locale.Text("Read reply aloud"), () => Speak(content, item["run_id"]?.ToString())), Icon(Symbol.Contact, Locale.Text("Read with 3D avatar"), () => ReadWithAvatar(content, item["run_id"]?.ToString())), Icon(Symbol.Save, Locale.Text("Save to memory"), () => SaveMemoryFromText(content)), Icon(Symbol.Refresh, Locale.Text("Regenerate"), () => Regenerate(item))));
        messages.Children.Add(block);
    }
    private async Task Send()
    {
        if (sending || input == null || string.IsNullOrWhiteSpace(input.Text)) return;
        sending = true;
        var editor = input;
        var prompt = editor.Text;
        var route = Selected(mode!);
        var modelRef = Selected(chatModel!);
        var image = attachedImage;
        var memory = useMemory!.IsChecked == true;
        var search = useSearch!.IsChecked == true;
        try
        {
            StopSpeech();
            if (vm.ConversationId == null) await NewConversation();
            var id = vm.ConversationId!;
            var result = await vm.Client.Post($"api/v1/conversations/{id}/messages", new { prompt, mode = route, model_ref = string.IsNullOrEmpty(modelRef) ? null : modelRef, use_memory = memory, use_search = search, image });
            if (editingKey == id)
            {
                if (Selected(chatModel!) == modelRef) chatModel!.SelectedIndex = 0;
                if (input.Text == prompt) input.Text = "";
                if (attachedImage == image) { attachedImage = null; attachment!.Text = ""; attachment.Visibility = Visibility.Collapsed; }
                RememberDraft();
            }
            if (vm.ConversationId == id) { vm.RunId = result["id"]!.ToString(); liveRun = vm.RunId; }
            await vm.RefreshConversations();
            if (page == "chat" && vm.ConversationId == id) await LoadConversation();
        }
        finally { sending = false; }
    }
    private async Task Regenerate(JsonNode item)
    {
        var id = vm.ConversationId;
        if (id == null || sending) return;
        var original = currentConversation?["messages"]?.AsArray().LastOrDefault(m => m?["role"]?.ToString() == "user" && m["run_id"]?.ToString() == item["run_id"]?.ToString());
        if (original == null) return;
        sending = true;
        try
        {
            var modelRef = Selected(chatModel!);
            var result = await vm.Client.Post($"api/v1/conversations/{id}/messages", new
            {
                prompt = original["content"]!.ToString(), mode = Selected(mode!),
                model_ref = string.IsNullOrEmpty(modelRef) ? null : modelRef,
                use_memory = useMemory!.IsChecked == true, use_search = useSearch!.IsChecked == true,
                regenerate_run_id = item["run_id"]!.ToString()
            });
            if (id != vm.ConversationId || page != "chat") return;
            if (Selected(chatModel!) == modelRef) chatModel!.SelectedIndex = 0;
            RememberDraft();
            vm.RunId = result["id"]!.ToString();
            liveRun = vm.RunId;
            await LoadConversation();
        }
        finally { sending = false; }
    }
    private async Task CancelCurrent()
    {
        StopSpeech(); if (vm.RunId != null) await vm.Client.Post($"api/v1/runs/{vm.RunId}/cancel");
    }
    private async Task AttachImage()
    {
        var picker = new FileOpenPicker(); picker.FileTypeFilter.Add(".png"); picker.FileTypeFilter.Add(".jpg"); picker.FileTypeFilter.Add(".jpeg"); InitializeWithWindow.Initialize(picker, WindowNative.GetWindowHandle(this));
        var file = await picker.PickSingleFileAsync(); if (file == null) return;
        var bytes = await File.ReadAllBytesAsync(file.Path);
        if (bytes.Length > 2_900_000) throw new InvalidOperationException(Locale.Text("Images must be 2.9 MB or smaller."));
        attachedImage = "data:image/" + (file.FileType.ToLowerInvariant() == ".png" ? "png" : "jpeg") + ";base64," + Convert.ToBase64String(bytes);
        attachment!.Text = file.Name;
        attachment.Visibility = Visibility.Visible;
    }
    private async Task ToggleRecord()
    {
        StopSpeech();
        if (!audio.Recording)
        {
            if (recordingStatus == "Transcribing") return;
            recordingTarget = ChatTarget();
            audio.Start(inputDevice); SetRecordingStatus("Recording");
            if (!GamePriority && vm.EffectiveModel("asr", recordingTarget.Workspace) != null)
                PrepareCpu("voice/prepare?workspace_id=" + Uri.EscapeDataString(recordingTarget.Workspace));
            recordTimer = new DispatcherTimer { Interval = TimeSpan.FromSeconds(39) };
            recordTimer.Tick += (_, _) => { recordTimer.Stop(); if (audio.Recording) Run(ToggleRecord); }; recordTimer.Start(); return;
        }
        recordTimer?.Stop();
        JsonNode? completed = null;
        try
        {
            SetRecordingStatus("Transcribing");
            var target = recordingTarget;
            var wav = await audio.Stop();
            var result = await vm.Client.Transcribe(wav, target.Workspace, lifetime.Token);
            if (target == ChatTarget()) completed = result["recognition"];
            draftTarget = target; pendingTranscript = result["text"]!.ToString();
            RestoreTranscript();
        }
        finally
        {
            SetRecordingStatus(null);
            if (completed != null && page == "chat" && composerStatus != null)
            {
                composerStatus.Text = RecognitionSummary(completed);
                composerStatus.Visibility = Visibility.Visible;
            }
        }
    }
    private void StopSpeech() { speech.Cancel(); speech.Dispose(); speech = new CancellationTokenSource(); audio.StopPlayback(); }
    private async Task Speak(string text, string? runId = null)
    {
        StopSpeech(); var token = speech.Token;
        var workspace = runId == null ? ModelWorkspace : currentConversation?["workspace_id"]?.ToString() ?? vm.WorkspaceId;
        var result = await vm.Client.Speak(new { text = text[..Math.Min(600, text.Length)], workspace_id = workspace, source_run_id = runId }, token);
        if (!token.IsCancellationRequested) audio.Play(result, outputDevice);
    }
    private async Task OnEvent(JsonNode value)
    {
        var kind = value["kind"]!.ToString(); var data = value["data"]!;
        if (kind == "voice_processing") { await OnVoiceProcessingEvent(data); return; }
        var runId = data["run_id"]?.ToString();
        if (kind == "delta" && page == "chat" && runId == liveRun)
        {
            if (liveText == null) { liveText = Text(""); messages?.Children.Add(Stack(Text("Jui", 12), liveText)); }
            liveText.Text += data["text"]?.ToString(); return;
        }
        if (kind == "stage" && page == "chat" && runId == vm.RunId) Run(ReadChatProgress);
        if (kind is "approval" or "approval_changed")
        {
            if (page == "chat") await RefreshPendingApprovals();
            else if (page == "tools") await ShowPage("tools");
            if (kind == "approval" && page != "tools") ShowApprovalNotice();
        }
        if (kind == "run" && data["status"]?.ToString() is "completed" or "failed" or "cancelled")
        {
            var wasActive = runId != null && runId == vm.RunId;
            if (wasActive)
            {
                if (data["error"] != null) ShowError(data["error"]!.ToString());
                vm.RunId = null;
                if (page == "chat") await LoadConversation();
                await vm.RefreshConversations();
            }
            if (wasActive && data["status"]?.ToString() == "completed" && vm.State["preferences"]!.AsArray().First(p => p!["id"]!.ToString() == "voice")?["auto_speak"]?.GetValue<bool>() == true && page == "chat" && currentConversation?["messages"]?.AsArray().LastOrDefault() is { } latest && latest["role"]?.ToString() == "assistant")
                Run(() => Speak(latest["content"]!.ToString(), latest["run_id"]?.ToString()));
        }
        if (kind == "update")
        {
            UpdateBadge(data);
            if (page == "updates") renderUpdate?.Invoke(data);
        }
    }
    private void ShowApprovalNotice()
    {
        ShowInfo(Locale.Text("An action is awaiting approval. Open Tools and approvals to review it."));
        notice.ActionButton = Command(Locale.Text("Review approvals"), Symbol.Permissions, () => ShowPage("tools"));
    }

    private async Task RefreshPendingApprovals()
    {
        if (page != "chat" || trace == null) return;
        var approvals = (await vm.Client.Get("api/v1/approvals")).AsArray();
        if (page != "chat") return;
        foreach (var child in trace.Children.OfType<FrameworkElement>().Where(x => x.Tag is string s && s.StartsWith("approval-")).ToList()) trace.Children.Remove(child);
        foreach (var item in approvals.Where(a => a?["status"]?.ToString() == "pending"))
        {
            var value = item!;
            var panel = ApprovalPanel(value); panel.Tag = "approval-" + value["id"]; trace.Children.Add(panel);
        }
        updateApprovalLayout?.Invoke();
    }
}
