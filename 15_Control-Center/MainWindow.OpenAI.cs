using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Controls;
using System.Text.Json.Nodes;
using JuiAI.ControlCenter.ViewModels;
using Windows.Storage.Pickers;
using WinRT.Interop;

namespace JuiAI.ControlCenter;

public sealed partial class MainWindow
{
    private const string OpenAIEndpoint = "https://api.openai.com/v1";

    private async Task PickApiModel()
    {
        var target = chatModel;
        if (target == null) return;
        var providers = vm.State["providers"]!.AsArray().OfType<JsonObject>()
            .Where(p => p["local"]?.GetValue<bool>() == false && p["enabled"]?.GetValue<bool>() == true
                && p["protocol"]?.ToString() is "openai" or "anthropic" or "gemini")
            .OrderByDescending(IsOpenAI).ToList();
        if (providers.Count == 0)
        {
            ShowInfo(Locale.Text("Enable an API connection in Models and connections."));
            return;
        }
        var source = Combo(Locale.Text("Provider connections"),
            providers.Select(p => new Choice(p["id"]!.ToString(), p["name"]!.ToString())));
        var id = Field(Locale.Text("Model ID"));
        id.MaxLength = 300;
        var models = new ListView { MaxHeight = 235, SelectionMode = ListViewSelectionMode.Single };
        var address = Text("", 13);
        var report = Text("", 13);
        var dialog = new ContentDialog
        {
            XamlRoot = Root.XamlRoot, RequestedTheme = ElementTheme.Dark,
            Title = Locale.Text("API model"), IsPrimaryButtonEnabled = false,
            PrimaryButtonText = Locale.Text("Use for next message"), CloseButtonText = Locale.Text("Cancel")
        };
        var profiles = vm.State["models"]!.AsArray().OfType<JsonObject>()
            .Where(m => m["enabled"]?.GetValue<bool>() == true &&
                m["capabilities"]!.AsArray().Any(c => c?.ToString() == "text")).ToList();
        List<string> available = [];
        void Filter()
        {
            var query = id.Text.Trim();
            dialog.IsPrimaryButtonEnabled = query.Length > 0 && !query.Any(char.IsWhiteSpace)
                && !query.StartsWith("sk-", StringComparison.OrdinalIgnoreCase);
            models.ItemsSource = available.Where(m => m.Contains(query, StringComparison.OrdinalIgnoreCase)).ToArray();
        }
        void Reset()
        {
            address.Text = providers.First(p => p["id"]!.ToString() == Selected(source))["base_url"]!.ToString();
            available = profiles.Where(m => m["provider_id"]!.ToString() == Selected(source))
                .Select(m => m["model_id"]!.ToString()).Distinct().ToList();
            id.Text = "";
            report.Text = "";
            Filter();
        }
        source.SelectionChanged += (_, _) => Reset();
        id.TextChanged += (_, _) => Filter();
        models.SelectionChanged += (_, _) => { if (models.SelectedItem is string name) id.Text = name; };
        var fetch = Command(Locale.Text("List models"), Symbol.Refresh, async () =>
        {
            string provider = Selected(source);
            report.Text = Locale.Text("Loading models…");
            try
            {
                var result = await vm.Client.Post($"api/v1/providers/{provider}/probe", new { generate = false }, 20);
                if (provider != Selected(source)) return;
                var ids = result["models"]!.AsArray().Select(m => m?.ToString() ?? "").Where(m => m.Length is > 0 and <= 300);
                available = available.Concat(ids).Distinct().Order().ToList();
                report.Text = Locale.Text("Select a chat-compatible model. API usage may incur charges.");
                Filter();
            }
            catch (Exception) when (provider == Selected(source))
            {
                report.Text = Locale.Text("Could not list models. Check the connection or enter the model ID.");
            }
        });
        Reset();
        dialog.Content = Stack(source, address, id, fetch, models, report,
            Text(Locale.Text("New model IDs are saved as chat profiles. Default assignments stay unchanged."), 13));
        if (await dialog.ShowAsync() != ContentDialogResult.Primary) return;
        string selected = Selected(source), modelId = id.Text.Trim();
        var profile = profiles.FirstOrDefault(m => m["provider_id"]!.ToString() == selected &&
            m["model_id"]!.ToString() == modelId);
        if (profile == null)
        {
            var created = await vm.Client.Post("api/v1/models", new {
                name = modelId[..Math.Min(100, modelId.Length)], provider_id = selected,
                model_id = modelId, capabilities = new[] { "text" }, context = 32768,
                max_tokens = 4096, temperature = 1.0
            });
            await vm.Refresh();
            profile = created.AsObject();
        }
        if (target != chatModel || page != "chat") return;
        string key = profile["id"]!.ToString();
        var option = target.Items.OfType<Choice>().FirstOrDefault(c => c.Id == key);
        if (option == null)
        {
            option = vm.ModelChoices("text", true).Single(c => c.Id == key);
            target.Items.Add(option);
        }
        target.SelectedItem = option;
    }

    private static bool IsOpenAI(JsonObject connection) =>
        connection["protocol"]?.ToString() == "openai" &&
        connection["base_url"]?.ToString().TrimEnd('/') == OpenAIEndpoint;

    private Button OpenAIKeyButton(JsonObject? connection)
    {
        bool saved = connection?["has_key"]?.GetValue<bool>() == true;
        var button = Command(Locale.Text(saved ? "Replace API key" : "Set API key"), Symbol.Permissions,
            () => OpenAIKeyDialog(connection));
        AutomationProperties.SetAutomationId(button, "OpenAIKey");
        return button;
    }

    private async Task OpenAIKeyDialog(JsonObject? connection)
    {
        if (connection != null && !IsOpenAI(connection)) return;
        var key = new PasswordBox { Header = Locale.Text("New API key"), PasswordRevealMode = PasswordRevealMode.Hidden };
        AutomationProperties.SetAutomationId(key, "OpenAISecret");
        var error = new InfoBar { Severity = InfoBarSeverity.Error, IsClosable = false };
        var dialog = new ContentDialog
        {
            XamlRoot = Root.XamlRoot, RequestedTheme = ElementTheme.Dark,
            Title = Locale.Text("OpenAI API key"), PrimaryButtonText = Locale.Text("Save"),
            CloseButtonText = Locale.Text("Cancel"), IsPrimaryButtonEnabled = false
        };
        var import = Command(Locale.Text("Import from .txt"), Symbol.OpenFile, async () =>
        {
            var picker = new FileOpenPicker();
            picker.FileTypeFilter.Add(".txt");
            InitializeWithWindow.Initialize(picker, WindowNative.GetWindowHandle(this));
            if (await picker.PickSingleFileAsync() is not { } file) return;
            key.Password = "";
            try
            {
                await using var stream = await file.OpenStreamForReadAsync();
                if (stream.Length > 8192) throw new InvalidDataException();
                using var reader = new StreamReader(stream);
                var text = (await reader.ReadToEndAsync()).Trim();
                if (!Valid(text)) throw new InvalidDataException();
                key.Password = text;
            }
            catch (Exception ex) when (ex is IOException or InvalidDataException or UnauthorizedAccessException)
            {
                error.Message = Locale.Text("Select a text file containing only one OpenAI API key.");
                error.IsOpen = true;
            }
        });
        static bool Valid(string value) => value.Length is >= 24 and <= 4096 &&
            value.StartsWith("sk-", StringComparison.Ordinal) &&
            value.All(c => char.IsAsciiLetterOrDigit(c) || c is '-' or '_');
        key.PasswordChanged += (_, _) =>
        {
            dialog.IsPrimaryButtonEnabled = Valid(key.Password.Trim());
            error.IsOpen = key.Password.Length > 0 && !dialog.IsPrimaryButtonEnabled;
            if (error.IsOpen) error.Message = Locale.Text("Enter a single OpenAI API key starting with sk-.");
        };
        dialog.Content = Stack(Text((connection?["name"]?.ToString() ?? "OpenAI") + " · " + OpenAIEndpoint),
            Text(Locale.Text(connection?["has_key"]?.GetValue<bool>() == true
                ? "Key saved · Replacement applies to new tasks" : "No key saved"), 13), key, import, error);
        try
        {
            if (await dialog.ShowAsync() != ContentDialogResult.Primary) return;
            var body = new { name = connection?["name"]?.ToString() ?? "OpenAI", protocol = "openai",
                base_url = OpenAIEndpoint, api_key = key.Password.Trim(), enabled = connection?["enabled"]?.GetValue<bool>() ?? true };
            if (connection == null) await vm.Client.Post("api/v1/providers", body);
            else await vm.Client.Put("api/v1/providers/" + connection["id"], body);
        }
        finally { key.Password = ""; }
        await ReloadPage();
        ShowInfo(Locale.Text("OpenAI API key saved for this Windows user."));
    }
}
