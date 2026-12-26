using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Controls;
using System.Text.Json.Nodes;

namespace JuiAI.ControlCenter;

public sealed partial class MainWindow
{
    private string guideModel = "gemma";

    private Grid FreefallEntry()
    {
        var title = Text("Freefall", 18);
        title.FontWeight = Microsoft.UI.Text.FontWeights.SemiBold;
        var details = Stack(title, Text(Locale.Text("Desktop guide · Local vision models · On demand"), 13));
        details.Spacing = 6;
        var open = Command(Locale.Text("Open Freefall"), Symbol.OpenPane, async () =>
        {
            if (studioSubmitting || studioJobs.Values.Any(j =>
                StudioPending(j) && j?["mode"]?.ToString() is "game-play" or "turn-live"))
            {
                ShowInfo(Locale.Text("Wait for the current task to finish."));
                return;
            }
            studioTool = "freefall";
            studioJobs.TryGetValue(studioTool, out studioJob);
            studioMode = studioJob?["mode"]?.ToString() ?? "preview-window";
            studioText = studioInput = comparisonImage = "";
            await ShowPage("local-studio");
        });
        AutomationProperties.SetAutomationId(open, "OpenFreefall");
        return ItemRow(details, open);
    }

    private async Task<string?> ChooseFreefallWindow()
    {
        var items = (await vm.Client.Get(StudioApi + "freefall/windows")).AsArray();
        if (items.Count == 0)
        {
            ShowInfo(Locale.Text("No visible windows. Restore a window or choose a screenshot."));
            return null;
        }
        var list = new ListView { SelectionMode = ListViewSelectionMode.Single, MaxHeight = 330 };
        AutomationProperties.SetAutomationId(list, "FreefallWindows");
        foreach (var item in items.OfType<JsonObject>())
        {
            var title = new TextBlock { Text = item["title"]!.ToString(), TextTrimming = TextTrimming.CharacterEllipsis };
            ToolTipService.SetToolTip(title, title.Text);
            var app = new TextBlock { Text = item["name"]!.ToString(), FontSize = 12,
                Foreground = BrushFor("TextFillColorSecondaryBrush") };
            var label = Stack(title, app);
            label.Spacing = 2;
            list.Items.Add(new ListViewItem { Tag = item["id"]!.ToString(), Content = label,
                HorizontalContentAlignment = HorizontalAlignment.Stretch, Padding = new Thickness(10, 6, 10, 6) });
        }
        var dialog = new ContentDialog
        {
            XamlRoot = Root.XamlRoot, RequestedTheme = ElementTheme.Dark, Title = Locale.Text("Choose a window"),
            Content = Stack(Text(Locale.Text("Capture one frame of this window for local guidance. No clicks or typing.")), list),
            PrimaryButtonText = Locale.Text("Capture and analyze"), CloseButtonText = Locale.Text("Cancel"),
            IsPrimaryButtonEnabled = false, DefaultButton = ContentDialogButton.Close
        };
        list.SelectionChanged += (_, _) => dialog.IsPrimaryButtonEnabled = list.SelectedItem != null;
        return await dialog.ShowAsync() == ContentDialogResult.Primary
            ? (list.SelectedItem as ListViewItem)?.Tag as string : null;
    }
}
