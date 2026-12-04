using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Automation.Peers;
using Microsoft.UI.Xaml.Automation.Provider;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Input;
using Microsoft.UI.Xaml.Media;
using Microsoft.UI.Xaml.Media.Imaging;
using Windows.Graphics.Imaging;
using Windows.Storage.Streams;
using System.Runtime.InteropServices.WindowsRuntime;
using System.Text.Json;
using System.Text.Json.Nodes;
using NAudio.Wave;

namespace JuiAI.ControlCenter;

public sealed partial class MainWindow
{
    private async Task StudioUiSmoke()
    {
        var directory = Directory.CreateDirectory(Path.Combine(vm.Client.Root,"12_Logs","ControlCenter-QA",Locale.Language)).FullName;
        FrameworkElement? Find(DependencyObject parent, string id) {
            for(int i=0; i<VisualTreeHelper.GetChildrenCount(parent);i++) {
                var child=VisualTreeHelper.GetChild(parent,i);
                if(child is FrameworkElement e && AutomationProperties.GetAutomationId(e)==id) return e;
                if(Find(child,id) is { } nested) return nested;
            }
            return null;
        }
        await Task.Delay(600);
        if (StudioPending(studioJob)) return;
        if (Environment.GetCommandLineArgs().Contains("--lumine")) {
            for(int i=0;i<100 && Find(pageHost,"LumineGameWindow") is not ComboBox {IsEnabled:true};i++) await Task.Delay(50);
            if(Find(pageHost,"LumineGameWindow") is not ComboBox {IsEnabled:true})
                throw new InvalidOperationException("Game window enumeration did not complete");
            if(Find(pageHost,"LumineLibrary") is not Expander gameLibrary || Find(pageHost,"LumineAddGame") is not Button)
                throw new InvalidOperationException("Game library controls missing");
            gameLibrary.IsExpanded=true;
            await Task.Delay(300);
            await Snapshot(Path.Combine(directory,"lumine-library.png"));
            gameLibrary.IsExpanded=false;
            if(studioTool!="lumine2" || studioMode!="game-play" || Find(pageHost,"LumineStartGame") is not Button { IsEnabled:false } ||
               Find(pageHost,"StudioMode") is not ComboBox modes || modes.Items.Count!=5)
                throw new InvalidOperationException("Lumine2 operations or start guard unavailable");
            await Snapshot(Path.Combine(directory,"lumine-game.png"));
            modes.SelectedItem=modes.Items.OfType<ViewModels.Choice>().Single(c=>c.Id=="frame-compare");
            await Task.Delay(300);
            if(studioMode!="frame-compare" || Find(pageHost,"LumineInstruction") is not TextBox || Find(pageHost,"StudioRun") is not Button {IsEnabled:false})
                throw new InvalidOperationException("Comparison fields unavailable");
            await Snapshot(Path.Combine(directory,"lumine-comparison.png"));
            if(Find(pageHost,"StudioMode") is ComboBox ops) ops.SelectedItem=ops.Items.OfType<ViewModels.Choice>().Single(c=>c.Id=="game-play");
            return;
        }
        if(Find(pageHost,"StudioText") is not TextBox entry || Find(pageHost,"StudioRun") is not Button run)
            throw new InvalidOperationException("Local runner controls missing");
        entry.Text="The meeting starts at nine tomorrow morning.";
        for(int i=0;!run.IsEnabled && i<20;i++) await Task.Delay(50);
        ((IInvokeProvider)new ButtonAutomationPeer(run)).Invoke();
        for(int i=0;i<600 && studioJob?["status"]?.ToString() is not ("completed" or "failed");i++)
            await Task.Delay(500);
        if(studioJob?["status"]?.ToString()!="completed" || string.IsNullOrWhiteSpace(studioJob["result"]?.ToString()))
            throw new InvalidOperationException("Local runner smoke failed: "+studioJob?["error"]);
        await Task.Delay(400); await Snapshot(Path.Combine(directory,"local-studio.png"));
        await File.WriteAllTextAsync(Path.Combine(directory,"local-studio-smoke.json"), studioJob.ToJsonString());
    }
    private async Task MidiUiSmoke()
    {
        var directory = Path.Combine(vm.Client.Root, "12_Logs", "ControlCenter-QA", Locale.Language);
        Directory.CreateDirectory(directory);
        void CheckFields()
        {
            var viewer = (ScrollViewer)pageHost.Children.Single();
            var bounds = new Dictionary<string, Windows.Foundation.Rect>();
            void Visit(DependencyObject parent)
            {
                for (int i = 0; i < VisualTreeHelper.GetChildrenCount(parent); i++)
                {
                    var node = VisualTreeHelper.GetChild(parent, i);
                    if (node is FrameworkElement e && AutomationProperties.GetAutomationId(e) is "MidiInput" or "MidiChooseFile" or "MidiChooseFolder")
                        bounds[AutomationProperties.GetAutomationId(e)] = e.TransformToVisual(viewer).TransformBounds(new(0, 0, e.ActualWidth, e.ActualHeight));
                    Visit(node);
                }
            }
            Visit(viewer);
            if (bounds.Count != 3 || bounds["MidiInput"].Left > 3 ||
                bounds.Values.Any(b => b.Left < -1 || b.Right > viewer.ActualWidth + 1 || b.Width < 40))
                throw new InvalidOperationException("MIDI controls outside viewport: " + string.Join(", ", bounds));
        }
        await Task.Delay(500);
        CheckFields();
        await Snapshot(Path.Combine(directory, "midi-process.png"));
        AppWindow.Resize(new Windows.Graphics.SizeInt32(1800, 1000));
        await Task.Delay(500); CheckFields();
        await Snapshot(Path.Combine(directory, "midi-process-wide.png"));
        AppWindow.Resize(new Windows.Graphics.SizeInt32(960, 720));
        await Task.Delay(500);
        CheckFields();
        await Snapshot(Path.Combine(directory, "midi-process-narrow.png"));
        AppWindow.Resize(new Windows.Graphics.SizeInt32(1360, 900));
        var service = new Services.DettatoService(vm.Client.Root);
        if (!service.Ready) return;
        var run = Directory.CreateDirectory(Path.Combine(directory, "midi-check-" + Guid.NewGuid().ToString("N")));
        var source = Path.Combine(run.FullName, "test-tone.wav");
        using (var writer = new WaveFileWriter(source, new WaveFormat(44100, 16, 1)))
            for (int i = 0; i < 44100 * 3; i++)
                writer.WriteSample((float)(0.3 * Math.Sin(2 * Math.PI * (i / 44100 % 2 == 0 ? 440 : 660) * i / 44100)));
        midiWork = ConvertMidi(service, source, run.FullName);
        if (midiCancellation == null) throw new InvalidOperationException("MIDI worker did not start.");
        await CloseRequested();
        if (exiting || !AppWindow.IsVisible || midiCancellation?.IsCancellationRequested != false)
            throw new InvalidOperationException("Close interrupted an active MIDI job.");
        try
        {
            await vm.Client.Get("api/v1/shutdown/status");
            throw new InvalidDataException("Backend reported idle during MIDI conversion.");
        }
        catch (InvalidOperationException e) when (e.Message == Locale.Text("Tasks are still active. Nothing was stopped.")) { }
        await ShowPage("settings"); await ShowPage("midi-process");
        await midiWork;
        if (midiResult == null || !File.Exists(midiResult.File)) throw new InvalidOperationException(midiError ?? "MIDI conversion was interrupted.");
        await File.WriteAllTextAsync(Path.Combine(directory, "midi-navigation-result.json"), JsonSerializer.Serialize(new {
            passed = true, windowCloseRefused = true, controllerStopRefused = true,
            tracks = midiResult.Tracks.Length, midiFile = midiResult.File, finishedUtc = DateTimeOffset.UtcNow
        }));
    }

    private async Task UiSmoke()
    {
        var directory = Path.Combine(vm.Client.Root, "12_Logs", "ControlCenter-QA", Locale.Language);
        Directory.CreateDirectory(directory);
        var results = new List<object>();
        try { await CheckRouteActions(results); }
        catch (Exception error)
        {
            await File.WriteAllTextAsync(Path.Combine(directory, "navigation-failure.txt"), error.ToString());
            await Snapshot(Path.Combine(directory, "navigation-failure.png"));
            throw;
        }
        foreach (var id in new[] { "chat", "history", "agents", "models", "debug", "workspace", "memory", "voice", "voice-processing", "midi-process", "tools", "updates", "settings" })
        {
            await ShowPage(id); await Task.Delay(400);
            if (navigation.SelectedItem is not NavigationViewItem area || tabs.SelectedItem is not NavigationViewItem tab ||
                !Equals(tab.Tag, id) || routes.Resume((string)area.Tag) != id || pageHost.Children.Count == 0)
                throw new InvalidOperationException("Route selection mismatch: " + id);
            await Snapshot(Path.Combine(directory, id + ".png"));
            results.Add(new { page = id, width = Root.ActualWidth, height = Root.ActualHeight, rendered = pageHost.Children.Count > 0 });
        }
        AppWindow.Resize(new Windows.Graphics.SizeInt32(960, 720)); await Task.Delay(300);
        await ShowPage("settings");
        await Task.Delay(300);
        await Snapshot(Path.Combine(directory, "settings-narrow.png"));
        results.Add(new { page = "settings-narrow", scale = Root.XamlRoot.RasterizationScale, width = Root.ActualWidth, mode = navigation.DisplayMode.ToString() });
        await ShowPage("chat");
        messages!.Children.Clear();
        messages.Children.Add(Controls.MarkdownView.Render(Locale.Text("# JuiAI Terminal\n\nLong text and native Markdown layout test. This paragraph exercises word wrapping in a narrow window.\n\n**Bold**, *italic*, and `inline code`.\n\n- First item\n- Second item\n\n```python\nprint('JuiAI Terminal')\n```\n\n") + new string('W', 180)));
        await Task.Delay(400); await Snapshot(Path.Combine(directory, "chat-narrow-long-text.png"));
        results.Add(new { page = "chat-narrow", width = Root.ActualWidth, height = Root.ActualHeight, rendered = pageHost.Children.Count > 0 });
        await ShowPage("debug"); await Task.Delay(400); await Snapshot(Path.Combine(directory, "debug-narrow.png"));
        results.Add(new { page = "debug-narrow", width = Root.ActualWidth, height = Root.ActualHeight, rendered = pageHost.Children.Count > 0 });
        await ShowPage("voice-processing"); await Task.Delay(400); await Snapshot(Path.Combine(directory, "voice-processing-narrow.png"));
        results.Add(new { page = "voice-processing-narrow", width = Root.ActualWidth, height = Root.ActualHeight, rendered = pageHost.Children.Count > 0 });
        await File.WriteAllTextAsync(Path.Combine(directory, "native-ui-results.json"), JsonSerializer.Serialize(results, new JsonSerializerOptions { WriteIndented = true }));
        AppWindow.Resize(new Windows.Graphics.SizeInt32(1360, 900));
        if (Environment.GetCommandLineArgs().Contains("--voice-smoke")) await VoiceSmoke(directory);
        else { await ShowPage("chat"); ShowInfo(Locale.Text("Native interface checks completed.")); }
    }

    private async Task CheckRouteActions(List<object> results)
    {
        static IEnumerable<T> Children<T>(DependencyObject root) where T : FrameworkElement
        {
            for (int i = 0; i < VisualTreeHelper.GetChildrenCount(root); i++)
            {
                var child = VisualTreeHelper.GetChild(root, i);
                if (child is T item) yield return item;
                foreach (var nested in Children<T>(child)) yield return nested;
            }
        }
        async Task ClickTo(Button button, string target)
        {
            ((IInvokeProvider)new ButtonAutomationPeer(button)).Invoke();
            for (int i = 0; i < 100 && page != target; i++) await Task.Delay(50);
            await navigationLock.WaitAsync();
            try { if (page != target || !Equals((tabs.SelectedItem as NavigationViewItem)?.Tag, target)) throw new InvalidOperationException("Navigation action failed: " + target); }
            finally { navigationLock.Release(); }
        }
        await ShowPage("history"); await Task.Delay(200);
        var list = Children<ListView>(pageHost).First();
        if (list.Items.Count > 0)
        {
            list.SelectedIndex = 0;
            var id = ((ViewModels.Choice)list.SelectedItem).Id;
            await ClickTo(Children<Button>(pageHost).First(b => AutomationProperties.GetName(b) == Locale.Text("Continue conversation")), "chat");
            if (currentConversation?["id"]?.ToString() != id) throw new InvalidOperationException("Wrong history item opened.");
            results.Add(new { action = "history-continue", passed = true });
        }
        await ShowPage("models");
        var pivot = (Pivot)pageHost.Children[0]; pivot.SelectedIndex = 1;
        await Task.Delay(400);
        if (Children<Button>(pivot).FirstOrDefault(b => AutomationProperties.GetName(b) == Locale.Text("Test model")) is { } test)
        {
            await ClickTo(test, "debug");
            // Pivot realizes its selected page on the next layout pass.
            for (int i = 0; i < 40 && !Children<ComboBox>(pageHost).Any(c => Selected(c) == debugPreset); i++) await Task.Delay(50);
            if (string.IsNullOrEmpty(debugPreset) || !Children<ComboBox>(pageHost).Any(c => Selected(c) == debugPreset))
                throw new InvalidOperationException("Debug profile was not selected.");
            results.Add(new { action = "profile-debug", passed = true });
        }
        await ShowPage("memory");
        await OnEvent(new JsonObject { ["kind"] = "approval", ["data"] = new JsonObject() });
        await ClickTo((Button)notice.ActionButton!, "tools");
        results.Add(new { action = "approval-notice", passed = true });
        await ShowPage("midi-process"); await ShowPage("memory");
        navigation.SelectedItem = areaItems["audio"];
        await navigationLock.WaitAsync(); navigationLock.Release();
        if (page != "midi-process") throw new InvalidOperationException("Audio tab was not restored.");
        var tab = (NavigationViewItem)tabs.SelectedItem;
        if (!tab.Focus(FocusState.Keyboard) || FocusManager.FindNextElement(FocusNavigationDirection.Next, new FindNextElementOptions { SearchRoot = Root }) == null)
            throw new InvalidOperationException("Subnavigation is not keyboard accessible.");
        results.Add(new { action = "resume-audio-and-keyboard-focus", passed = true });
    }

    private IEnumerable<string> LocalDebugProfiles(string capability)
    {
        var providers = vm.State["providers"]!.AsArray();
        var localIds = providers.Where(p => p?["enabled"]?.GetValue<bool>() == true && p["local"]?.GetValue<bool>() == true)
            .Select(p => p!["id"]!.ToString()).ToHashSet();
        return vm.State["models"]!.AsArray().Where(m => m?["enabled"]?.GetValue<bool>() == true &&
                localIds.Contains(m["provider_id"]!.ToString()) && m["capabilities"]!.AsArray().Any(c => c?.ToString() == capability))
            .Select(m => m!["id"]!.ToString());
    }

    private async Task VoiceSmoke(string directory)
    {
        var results = new JsonArray();
        byte[]? firstAudio = null;
        int voiceIndex = 0;
        foreach (var model in LocalDebugProfiles("tts").Take(3))
        {
            debugPreset = model; await ShowPage("debug"); await Task.Delay(200);
            var (value, wav) = await debugSpeechSmoke!("Hello, Jui. Let's get started.");
            results.Add(value);
            if (wav is { Length: > 44 })
            {
                firstAudio ??= wav;
                using var stream = new MemoryStream(wav); using var reader = new WaveFileReader(stream);
                await Task.Delay(reader.TotalTime + TimeSpan.FromMilliseconds(300));
            }
            await Snapshot(Path.Combine(directory, $"voice-{++voiceIndex}.png"));
        }
        if (firstAudio != null && voiceIndex > 1)
        {
            results.Add(await debugCompareSmoke!());
            await Snapshot(Path.Combine(directory, "debug-a-b.png"));
        }
        if (firstAudio != null && LocalDebugProfiles("asr").FirstOrDefault() is { } asr)
        {
            debugPreset = asr; await ShowPage("debug");
            results.Add(await debugAsrSmoke!(firstAudio));
            await Snapshot(Path.Combine(directory, "debug-asr-result.png"));
        }
        foreach (var (mode, prompt) in new[] { ("text", "Reply with exactly: Hello, Jui."), ("tools", "Call debug_echo once with the text Hello, Jui.") })
        {
            if (LocalDebugProfiles(mode).FirstOrDefault() is not { } model) continue;
            debugPreset = model; await ShowPage("debug");
            results.Add(await debugTextSmoke!(mode, prompt));
            await Snapshot(Path.Combine(directory, $"debug-{mode}-result.png"));
        }
        await File.WriteAllTextAsync(Path.Combine(directory, "model-debug-live-results.json"), results.ToJsonString(new() { WriteIndented = true }));
        if (results.Count == 0) ShowInfo(Locale.Text("No enabled local model profiles were available for testing."));
        else if (results.All(r => r?["status"]?.ToString().StartsWith(Locale.Text("Completed")) == true)) ShowInfo(Locale.Text("Model tests completed."));
        else ShowError(Locale.Text("Some model tests did not finish. See the local test results."));
    }

    private async Task Snapshot(string path)
    {
        var bitmap = new RenderTargetBitmap(); await bitmap.RenderAsync(Root);
        var pixels = await bitmap.GetPixelsAsync();
        using var stream = new InMemoryRandomAccessStream();
        var encoder = await BitmapEncoder.CreateAsync(BitmapEncoder.PngEncoderId, stream);
        encoder.SetPixelData(BitmapPixelFormat.Bgra8, BitmapAlphaMode.Premultiplied, (uint)bitmap.PixelWidth, (uint)bitmap.PixelHeight, 96, 96, pixels.ToArray());
        await encoder.FlushAsync();
        stream.Seek(0); using var reader = new DataReader(stream.GetInputStreamAt(0)); await reader.LoadAsync((uint)stream.Size);
        var data = new byte[stream.Size]; reader.ReadBytes(data); await File.WriteAllBytesAsync(path, data);
    }
}
