using System.ComponentModel;
using System.Runtime.CompilerServices;
using System.Collections.ObjectModel;
using System.Text.Json.Nodes;
using JuiAI.ControlCenter.Services;

namespace JuiAI.ControlCenter.ViewModels;

public sealed record Choice(string Id, string Name)
{
    public override string ToString() => Name;
}

public sealed class ControlViewModel : INotifyPropertyChanged
{
    public JuiClient Client { get; }
    public ControlViewModel(JuiClient? client = null) => Client = client ?? new JuiClient();
    public JsonNode State { get; private set; } = new JsonObject();
    public ObservableCollection<Choice> Conversations { get; } = [];
    public string? ConversationId { get; set; }
    public string? RunId { get; set; }
    private string status = Locale.Text("Connecting");
    public string Status { get => status; set { status = value; Changed(); } }
    public string WorkspaceId => State["workspace_id"]?.ToString() ?? "default";
    public string? MainModelId => State["roles"]?["bindings"]?["main"]?.ToString();
    public string MainModelName => State["models"]?.AsArray()
        .FirstOrDefault(model => model?["id"]?.ToString() == MainModelId)?["name"]?.ToString()
        ?? MainModelId ?? Locale.Text("Unconfigured");
    public event PropertyChangedEventHandler? PropertyChanged;
    private void Changed([CallerMemberName] string? name = null) => PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(name));
    public async Task Refresh()
    {
        State = await Client.Get("api/v1/state");
        Changed(nameof(State));
    }
    public async Task SetMainModel(string modelId)
    {
        State["roles"] = await Client.Patch("api/v1/roles/main", new { model_ref = modelId });
        Changed(nameof(State));
    }
    public async Task RefreshConversations()
    {
        var items = (await Client.Get("api/v1/conversations")).AsArray().OrderByDescending(x => x?["favorite"]?.GetValue<bool>() ?? false).ThenByDescending(x => x?["updated"]?.ToString()).ToList();
        Conversations.Clear();
        foreach (var item in items)
        {
            var title = item!["title_is_placeholder"]?.GetValue<bool>() == true ? Locale.Text("New chat") : item["title"]?.ToString();
            var prefix = item["favorite"]?.GetValue<bool>() == true ? "★ " : "";
            Conversations.Add(new Choice(item["id"]!.ToString(), prefix + title));
        }
    }
    public static string Capability(string role) => role switch
    {
        "asr" or "tts" or "vision" => role,
        "openclaw" or "opencode" or "hermes" => "tools",
        _ => "text"
    };
    public string? Binding(string role, string? workspace)
    {
        var source = workspace == null ? State["roles"] : State["workspace_roles"]?.AsArray().FirstOrDefault(r => r?["id"]?.ToString() == workspace);
        return source?[Capability(role) == "tools" ? "agents" : "bindings"]?[role]?.ToString();
    }
    public string? EffectiveModel(string role, string? workspace)
    {
        var direct = Binding(role, workspace) ?? Binding(role, null);
        if (!string.IsNullOrEmpty(direct)) return direct;
        return role switch
        {
            "opencode" => EffectiveModel("code", workspace),
            "hermes" => EffectiveModel("reasoning", workspace),
            "openclaw" or "code" or "decision" or "reasoning" or "summary" => EffectiveModel("main", workspace),
            _ => null
        };
    }
    public string ModelName(string? id) => State["models"]?.AsArray().FirstOrDefault(m => m?["id"]?.ToString() == id)?["name"]?.ToString()
        ?? id ?? Locale.Text("Unconfigured");
    public IEnumerable<Choice> ModelChoices(string? capability = null, bool source = false)
    {
        foreach (var m in State["models"]?.AsArray().OfType<JsonObject>() ?? [])
        {
            if (m["enabled"]?.GetValue<bool>() != true || (capability != null && !m["capabilities"]!.AsArray().Any(x => x?.ToString() == capability))) continue;
            var provider = State["providers"]?.AsArray().FirstOrDefault(p => p?["id"]?.ToString() == m["provider_id"]?.ToString());
            if (State["providers"] != null && provider?["enabled"]?.GetValue<bool>() != true) continue;
            var prefix = source ? Locale.Text(provider?["local"]?.GetValue<bool>() == true ? "Local" : "External API") + " · " : "";
            yield return new Choice(m["id"]!.ToString(), prefix + m["name"] + (source && provider != null ? "  /  " + provider["name"] : ""));
        }
    }
    public static string WorkspaceName(JsonNode? workspace, string fallback)
    {
        string? name = workspace?["name"]?.ToString();
        if (workspace?["id"]?.ToString() == "default" && name == "Jui Workspace") return Locale.Text("Jui Workspace");
        return name ?? fallback;
    }

    public IEnumerable<Choice> WorkspaceChoices() => State["workspaces"]?.AsArray().Select(w => new Choice(w!["id"]!.ToString(), WorkspaceName(w, w["id"]!.ToString()))) ?? [];
}
