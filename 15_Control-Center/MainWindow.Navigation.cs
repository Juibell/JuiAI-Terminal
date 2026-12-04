using JuiAI.ControlCenter.ViewModels;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Controls;

namespace JuiAI.ControlCenter;

public sealed partial class MainWindow
{
    private readonly ShellNavigation routes = new();
    private readonly NavigationView tabs = new()
    {
        PaneDisplayMode = NavigationViewPaneDisplayMode.Top, IsSettingsVisible = false,
        IsPaneToggleButtonVisible = false, IsTitleBarAutoPaddingEnabled = false,
        IsBackButtonVisible = NavigationViewBackButtonVisible.Collapsed
    };
    private readonly Dictionary<string, NavigationViewItem> areaItems = [];
    private string? tabArea;
    private string? pendingLaunchPage;
    private bool pendingFloatingCaptions;

    private void BuildAreas()
    {
        syncingNavigation = true;
        try
        {
            navigation.MenuItems.Clear();
            navigation.FooterMenuItems.Clear();
            areaItems.Clear();
            tabArea = null;
            foreach (var area in ShellNavigation.Areas)
            {
                var symbol = area.Id switch
                {
                    "conversations" => Symbol.Message, "workspace" => Symbol.Folder,
                    "models" => Symbol.Library, "audio" => Symbol.MusicInfo, "settings" => Symbol.Setting,
                    _ => throw new ArgumentOutOfRangeException(nameof(area))
                };
                var item = NavItem(area.Id, area.Label, "Area-");
                item.Icon = new SymbolIcon(symbol);
                (area.Id == "settings" ? navigation.FooterMenuItems : navigation.MenuItems).Add(item);
                areaItems.Add(area.Id, item);
            }
        }
        finally { syncingNavigation = false; }
    }

    private static NavigationViewItem NavItem(string id, string label, string prefix)
    {
        var item = new NavigationViewItem { Tag = id, Content = Locale.Text(label) };
        AutomationProperties.SetAutomationId(item, prefix + id);
        return item;
    }

    private void SelectRoute(string id)
    {
        var area = routes.Visit(id);
        syncingNavigation = true;
        try
        {
            navigation.SelectedItem = areaItems[area.Id];
            if (area.Id != tabArea)
            {
                tabs.MenuItems.Clear();
                foreach (var tab in area.Tabs) tabs.MenuItems.Add(NavItem(tab.Page, tab.Label, "Tab-"));
                tabArea = area.Id;
            }
            tabs.SelectedItem = tabs.MenuItems.Cast<NavigationViewItem>().Single(t => Equals(t.Tag, id));
            pageTitle.Text = Locale.Text(area.Label);
            AutomationProperties.SetName(tabs, pageTitle.Text);
        }
        finally { syncingNavigation = false; }
    }

    internal void HandleLaunch(string arguments)
    {
        var flags = arguments.Split(' ', StringSplitOptions.RemoveEmptyEntries);
        bool selectLumine = flags.Contains("--lumine") && !studioSubmitting && !StudioPending(studioJob);
        if (selectLumine) { studioTool="lumine2"; studioMode="game-play"; studioInput=""; studioJob=null; }
        bool floating = flags.Contains("--floating-captions");
        string? target = floating || flags.Contains("--captions") ? "system-captions" : flags.Contains("--studio") ? "local-studio" : flags.Contains("--midi") ? "midi-process" : flags.Contains("--debug") ? "debug" : null;
        if (target == null) return;
        if (!ready) { pendingLaunchPage = target; pendingFloatingCaptions = floating; }
        else if (floating) Run(async () => { if (target != page || target != desiredPage) await ShowPage(target); OpenCaptionOverlay(); });
        else if (selectLumine || target != page || target != desiredPage) Run(() => ShowPage(target));
    }
}
