namespace JuiAI.ControlCenter.ViewModels;

internal sealed record ShellTab(string Page, string Label);
internal sealed record ShellArea(string Id, string Label, params ShellTab[] Tabs);

internal sealed class ShellNavigation
{
    internal static readonly ShellArea[] Areas =
    [
        new("conversations", "Conversations", new("chat", "Chat"), new("history", "History")),
        new("workspace", "Workspace", new("workspace", "Files and Git"), new("memory", "Memory")),
        new("models", "Models and agents", new("models", "Models and connections"), new("agents", "Agents"), new("debug", "Test model"), new("local-studio", "Local runner")),
        new("audio", "Audio studio", new("voice-processing", "Audio processing"), new("system-captions", "System captions"), new("midi-process", "MIDI Process")),
        new("settings", "Settings", new("settings", "General and diagnostics"), new("voice", "Search and voice"), new("tools", "Tools and approvals"), new("updates", "Check for updates"))
    ];
    private readonly Dictionary<string, string> lastPage = [];
    internal string Resume(string area) => lastPage.GetValueOrDefault(area) ?? Areas.Single(a => a.Id == area).Tabs[0].Page;
    internal ShellArea Visit(string page)
    {
        var area = Areas.Single(a => a.Tabs.Any(t => t.Page == page));
        lastPage[area.Id] = page;
        return area;
    }
}
