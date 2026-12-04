using Microsoft.UI.Windowing;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Controls.Primitives;
using Microsoft.UI.Xaml.Media;
using Windows.Graphics;

namespace JuiAI.ControlCenter;

public sealed partial class MainWindow
{
    private void RestoreCaptionMain()
    {
        if (exiting || lifetime.IsCancellationRequested) return;
        if (AppWindow.Presenter is OverlappedPresenter { State: OverlappedPresenterState.Minimized } presenter)
            presenter.Restore();
        AppWindow.Show(); Activate();
        if (page != "system-captions") Run(() => ShowPage("system-captions"));
    }

    private void OpenCaptionOverlay()
    {
        if (captionOverlay is { } existing)
        {
            if (AppWindow.Presenter is OverlappedPresenter parent) parent.Minimize();
            if (existing.AppWindow.Presenter is OverlappedPresenter { State: OverlappedPresenterState.Minimized } presenter)
                presenter.Restore();
            existing.Activate();
            return;
        }
        var window = new Window();
        var presenterMini = OverlappedPresenter.Create();
        presenterMini.IsAlwaysOnTop = true;
        presenterMini.IsMaximizable = false;
        window.AppWindow.SetPresenter(presenterMini);
        window.AppWindow.SetIcon(Path.Combine(AppContext.BaseDirectory, "Assets", "JuiAI-Terminal.ico"));

        var root = new Grid { RequestedTheme = ElementTheme.Dark, Padding = new Thickness(14, 6, 12, 9), RowSpacing = 3,
            Background = new SolidColorBrush(Windows.UI.Color.FromArgb(255, 29, 30, 32)) };
        root.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
        root.RowDefinitions.Add(new RowDefinition());
        var bar = new Grid { ColumnSpacing = 8 };
        bar.ColumnDefinitions.Add(new ColumnDefinition());
        bar.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        var status = Text("", 12); status.Opacity = 0.75; status.VerticalAlignment = VerticalAlignment.Center;
        var toggle = new Button { Padding = new Thickness(8, 4, 8, 4) };
        var transport = new SymbolIcon(Symbol.Play); toggle.Content = transport;
        var bilingual = new ToggleButton { Padding = new Thickness(8, 4, 8, 4) };
        var back = new Button { Content = new SymbolIcon(Symbol.Back), Padding = new Thickness(8, 4, 8, 4) };
        var buttons = Row(toggle, bilingual, back);
        Grid.SetColumn(buttons, 1); bar.Children.Add(status); bar.Children.Add(buttons);
        var original = Text("", 16); original.Opacity = 0.74;
        var translated = Text("", 22);
        var lines = Stack(original, translated); lines.Spacing = 2;
        var scroll = new ScrollViewer { Content = lines, HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled,
            VerticalScrollBarVisibility = ScrollBarVisibility.Auto };
        foreach (var (element, id) in new (FrameworkElement, string)[] {
            (toggle, "Transport"), (bilingual, "Compare"), (back, "Return"), (status, "Status"), (original, "Original"), (translated, "Translation") })
            AutomationProperties.SetAutomationId(element, "FloatingCaptions" + id);
        Grid.SetRow(scroll, 1); root.Children.Add(bar); root.Children.Add(scroll); window.Content = root;

        toggle.Click += (_, _) => { if (captionSession == null) Run(StartCaptions); else StopCaptions(); };
        bilingual.Click += (_, _) => {
            captionCompare = bilingual.IsChecked == true;
            RefreshCaptions();
            if (captionId != null) Run(SyncCaptionOptions);
        };
        back.Click += (_, _) => window.Close();
        renderCaptionOverlay = () => {
            window.Title = "Jui · " + Locale.Text("Floating captions");
            root.Language = Locale.Language;
            bool busy = captionSession != null;
            transport.Symbol = busy ? Symbol.Stop : Symbol.Play;
            toggle.IsEnabled = !busy || !captionSession!.IsCancellationRequested;
            SetButtonLabel(toggle, Locale.Text(busy ? "Stop captions" : "Start captions"));
            bilingual.IsChecked = captionCompare;
            bilingual.Content = Locale.Text("Bilingual");
            ToolTipService.SetToolTip(bilingual, Locale.Text("Show original"));
            SetButtonLabel(back, Locale.Text("Return to Terminal"));
            status.Text = CaptionStatus;
            original.Visibility = captionCompare ? Visibility.Visible : Visibility.Collapsed;
            original.Text = OriginalCaption; translated.Text = TranslatedCaption;
        };
        window.Closed += (_, _) => { captionOverlay = null; renderCaptionOverlay = null; RestoreCaptionMain(); };
        captionOverlay = window;
        renderCaptionOverlay();
        var work = DisplayArea.GetFromWindowId(AppWindow.Id, DisplayAreaFallback.Nearest).WorkArea;
        var scale = Root.XamlRoot.RasterizationScale;
        int w = Math.Min(work.Width, (int)(610 * scale)), h = Math.Min(work.Height, (int)(184 * scale));
        presenterMini.PreferredMinimumWidth = 345; presenterMini.PreferredMinimumHeight = 140;
        window.AppWindow.MoveAndResize(new RectInt32(work.X + (work.Width - w) / 2, work.Y + Math.Max(0, work.Height - h - (int)(24 * scale)), w, h));
        if (AppWindow.Presenter is OverlappedPresenter main) main.Minimize();
        window.Activate();
    }
}
