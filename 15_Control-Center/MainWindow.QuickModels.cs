using JuiAI.ControlCenter.ViewModels;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Controls;
using System.Text.Json.Nodes;

namespace JuiAI.ControlCenter;

public sealed partial class MainWindow
{
    private string ModelWorkspace => page == "chat" ? ChatTarget().Workspace : vm.WorkspaceId;
    private string SuggestedRole => page switch
    {
        "voice-processing" or "voice" => "tts",
        "agents" => "openclaw",
        "memory" => "summary",
        _ => "main"
    };
    private static readonly (string Id, string Label)[] Positions =
    [
        ("main", "Main model"), ("decision", "Quick decisions"), ("code", "Code"),
        ("reasoning", "Reasoning review"), ("summary", "Conversation summary"),
        ("vision", "Vision"), ("asr", "Speech recognition"), ("tts", "Speech output"),
        ("openclaw", "OpenClaw"), ("opencode", "OpenCode"), ("hermes", "Hermes")
    ];

    private void RefreshModelButton()
    {
        if (!ready) return;
        var role = SuggestedRole;
        var label = Locale.Text(Positions.Single(p => p.Id == role).Label);
        var name = vm.ModelName(vm.EffectiveModel(role, ModelWorkspace));
        var workspace = vm.WorkspaceChoices().FirstOrDefault(w => w.Id == ModelWorkspace)?.Name;
        bool fixedRunner = page is "live-voice-chat" or "midi-process" or "system-captions" or "local-studio" or "voice-processing" or "music-separation";
        modelTitle.Text = fixedRunner ? Locale.Text("Workspace models") : name;
        SetButtonLabel(modelButton, $"{Locale.Text("Model and API")} · {workspace}\n{label} · {name}");
        modelButton.Visibility = Visibility.Visible;
    }

    private async Task QuickModels(string? initial = null)
    {
        var workspace = ModelWorkspace;
        var scope = Combo(Locale.Text("Apply to"), vm.WorkspaceChoices().Select(w => new Choice(w.Id, Locale.Text("Workspace · ") + w.Name))
            .Append(new Choice("", Locale.Text("Global defaults"))), workspace);
        var role = Combo(Locale.Text("Assignment"), Positions.Select(p => new Choice(p.Id, Locale.Text(p.Label))), initial ?? SuggestedRole);
        var model = Combo(Locale.Text("Model profile"), []);
        var current = Text("", 13);
        var create = new ToggleSwitch { Header = Locale.Text("Add a local or API model"), OnContent = Locale.Text("On"), OffContent = Locale.Text("Off") };
        var provider = Combo(Locale.Text("Provider connections"), []);
        var protocol = Combo(Locale.Text("Protocol"), []);
        var address = Field(Locale.Text("Endpoint URL"));
        var key = new PasswordBox { Header = Locale.Text("API key"), PasswordRevealMode = PasswordRevealMode.Hidden, MaxLength = 4096 };
        var name = Field(Locale.Text("Connection name"));
        var modelId = Field(Locale.Text("Model ID"));
        var voice = Field(Locale.Text("Voice / Voice ID"), "alloy");
        var tools = new CheckBox { Content = Locale.Text("Tool calls") };
        static Grid Pair(FrameworkElement first, FrameworkElement second)
        {
            var row = new Grid { ColumnSpacing = 12 };
            row.ColumnDefinitions.Add(new ColumnDefinition()); row.ColumnDefinitions.Add(new ColumnDefinition());
            first.MinWidth = second.MinWidth = 0;
            Grid.SetColumn(second, 1);
            row.Children.Add(first); row.Children.Add(second);
            return row;
        }
        var newConnection = Stack(Pair(protocol, name), address, key);
        var editor = Stack(Pair(provider, modelId), newConnection, voice, tools);
        var error = new InfoBar { Severity = InfoBarSeverity.Error, IsClosable = true };
        var panel = Stack(Pair(scope, role), current, model, create, editor, error);
        panel.Spacing = editor.Spacing = newConnection.Spacing = 8;
        var content = new ContentControl { Content = panel, HorizontalContentAlignment = HorizontalAlignment.Stretch, IsTabStop = false };
        var scroll = new ScrollViewer { Content = content, MinWidth = 370, MaxHeight = 530, Padding = new Thickness(0,0,12,0), HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled };
        var dialog = new ContentDialog
        {
            XamlRoot = Root.XamlRoot, RequestedTheme = ElementTheme.Dark,
            Title = Locale.Text("Model and API"), PrimaryButtonText = Locale.Text("Save"),
            CloseButtonText = Locale.Text("Cancel"),
            Content = scroll
        };
        foreach (var (element, id) in new (FrameworkElement, string)[]
        {
            (scope,"Scope"), (role,"Role"), (model,"Profile"), (create,"Create"),
            (provider,"Provider"), (protocol,"Protocol"), (name,"Name"), (address,"Endpoint"), (key,"Key"), (modelId,"Id")
        }) AutomationProperties.SetAutomationId(element, "Quick" + id);

        static void Reset(ComboBox combo, IEnumerable<Choice> items, string? selected)
        {
            combo.Items.Clear();
            foreach (var item in items) combo.Items.Add(item);
            combo.SelectedItem = combo.Items.Cast<Choice>().FirstOrDefault(c => c.Id == selected);
        }
        string? Target() => Selected(scope) == "" ? null : Selected(scope);
        void Adapt()
        {
            bool adding = create.IsOn;
            current.Visibility = adding ? Visibility.Collapsed : Visibility.Visible;
            var capability = ControlViewModel.Capability(Selected(role));
            editor.Visibility = adding ? Visibility.Visible : Visibility.Collapsed;
            newConnection.Visibility = Selected(provider) == "" ? Visibility.Visible : Visibility.Collapsed;
            voice.Visibility = capability == "tts" ? Visibility.Visible : Visibility.Collapsed;
            tools.Visibility = capability is "tools" or "text" ? Visibility.Visible : Visibility.Collapsed;
            tools.IsEnabled = capability != "tools";
            model.Visibility = adding ? Visibility.Collapsed : Visibility.Visible;
            dialog.IsPrimaryButtonEnabled = adding ? !string.IsNullOrWhiteSpace(modelId.Text) &&
                (Selected(provider) != "" || (!string.IsNullOrWhiteSpace(name.Text) && !string.IsNullOrWhiteSpace(address.Text))) : model.SelectedIndex >= 0;
        }
        void LoadModels()
        {
            string id = Selected(role);
            if (id == "") return;
            string? target = Target();
            string? selected = vm.Binding(id, target);
            current.Text = Locale.Text("In use") + " · " + vm.ModelName(vm.EffectiveModel(id, target));
            var profiles = vm.ModelChoices(ControlViewModel.Capability(id), true);
            if (target != null || id != "main")
                profiles = profiles.Prepend(new Choice("", Locale.Text(target != null ? "Inherit global settings" :
                    id is "asr" or "tts" or "vision" ? "Unconfigured" : "Inherit the model assigned to this role")));
            Reset(model, profiles, selected ?? "");
            Adapt();
        }
        void LoadProviders()
        {
            bool audioOnly = Selected(role) is "asr" or "tts";
            var connections = vm.State["providers"]!.AsArray().OfType<JsonObject>()
                .Where(p => p["enabled"]?.GetValue<bool>() == true && (p["protocol"]?.ToString() == "openai" ||
                    (!audioOnly && p["protocol"]?.ToString() is "anthropic" or "gemini")))
                .Select(p => new Choice(p["id"]!.ToString(), p["name"]!.ToString()));
            Reset(provider, connections.Prepend(new Choice("", Locale.Text("New connection"))), "");
            var protocols = new List<Choice> { new("openai", Locale.Text("OpenAI-compatible")) };
            if (!audioOnly) protocols.AddRange([new("lmstudio", "LM Studio"), new("ollama", "Ollama"),
                new("llamacpp", "llama.cpp"), new("anthropic", Locale.Text("Anthropic native")), new("gemini", Locale.Text("Gemini native"))]);
            Reset(protocol, protocols, audioOnly ? "openai" : "lmstudio");
            tools.IsChecked = ControlViewModel.Capability(Selected(role)) == "tools";
            Adapt();
        }
        protocol.SelectionChanged += (_, _) =>
        {
            key.Password = "";
            address.Text = Selected(protocol) switch
            {
                "anthropic" => "https://api.anthropic.com/v1",
                "gemini" => "https://generativelanguage.googleapis.com/v1beta",
                "ollama" => "http://127.0.0.1:11434/v1",
                "llamacpp" => "http://127.0.0.1:8080/v1",
                "openai" => "https://api.openai.com/v1",
                _ => "http://127.0.0.1:1234/v1"
            };
        };
        role.SelectionChanged += (_, _) => { LoadModels(); LoadProviders(); };
        scope.SelectionChanged += (_, _) => LoadModels();
        model.SelectionChanged += (_, _) => Adapt();
        create.Toggled += (_, _) => Adapt();
        provider.SelectionChanged += (_, _) => { key.Password = ""; Adapt(); };
        foreach (var box in new[] { name, address, modelId }) box.TextChanged += (_, _) => Adapt();
        LoadModels(); LoadProviders();
        dialog.PrimaryButtonClick += async (_, args) =>
        {
            var deferral = args.GetDeferral();
            content.IsEnabled = false;
            error.IsOpen = false;
            try
            {
                bool adding = create.IsOn;
                string? existing = adding && Selected(provider) != "" ? Selected(provider) : null;
                await vm.Client.Patch("api/v1/bindings/" + Selected(role), new
                {
                    workspace_id = Target(),
                    model_ref = !adding && Selected(model) != "" ? Selected(model) : null,
                    provider_id = existing,
                    connection = adding && existing == null ? new
                    {
                        name = name.Text.Trim(), protocol = Selected(protocol) is "anthropic" or "gemini" ? Selected(protocol) : "openai", base_url = address.Text.Trim(),
                        api_key = string.IsNullOrEmpty(key.Password) ? null : key.Password
                    } : null,
                    model_id = adding ? modelId.Text.Trim() : null,
                    tools = tools.IsChecked == true, voice = voice.Text.Trim()
                });
            }
            catch (Exception ex)
            {
                args.Cancel = true; error.Message = Locale.Text(ex.Message); error.IsOpen = true;
                DispatcherQueue.TryEnqueue(() => error.StartBringIntoView());
            }
            finally { content.IsEnabled = true; deferral.Complete(); }
        };
        try
        {
            if (await dialog.ShowAsync() != ContentDialogResult.Primary) return;
            await vm.Refresh();
            RefreshModelButton();
            if (page is "models" or "agents" or "voice" or "chat") await ShowPage(page);
            ShowInfo(Locale.Text("Assignments saved for new tasks."));
        }
        finally { key.Password = ""; }
    }
}
