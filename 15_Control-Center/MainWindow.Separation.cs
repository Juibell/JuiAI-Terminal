using System.Text.Json.Nodes;
using JuiAI.ControlCenter.Services;
using JuiAI.ControlCenter.ViewModels;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Controls.Primitives;
using Windows.Storage;
using Windows.Storage.Pickers;
using Windows.System;
using WinRT.Interop;

namespace JuiAI.ControlCenter;

public sealed partial class MainWindow
{
    private static readonly Dictionary<string, string> StemNames = new()
    {
        ["vocals"]="Vocals", ["instrumental"]="Instrumental", ["piano"]="Piano",
        ["drums"]="Drums", ["bass"]="Bass", ["keys"]="Keys",
        ["ac_guitar"]="Acoustic guitar", ["e_guitar"]="Electric guitar", ["strings"]="Strings",
        ["wind"]="Winds", ["pitched_perc"]="Pitched percussion", ["sitar"]="Sitar", ["sfx"]="Sound effects"
    };
    private string[] separationInputs = [];
    private readonly HashSet<string> separationStems = ["vocals", "instrumental"];
    private string separationFormat = "wav32";
    private string? separationOutput;
    private bool separationSubmitting;
    private Action? renderSeparation;
    private JsonNode? SeparationJob => studioJobs.GetValueOrDefault("deformer");

    private async Task SeparationPage()
    {
        var catalog = await vm.Client.Get(StudioApi + "status");
        var item = catalog["items"]!.AsArray().FirstOrDefault(i => i?["id"]?.ToString() == "deformer");
        if (catalog["jobs"]!.AsArray().FirstOrDefault(j => j?["tool"]?.ToString() == "deformer") is {} current)
            studioJobs["deformer"] = current;
        bool available = item?["ready"]?.GetValue<bool>() == true;
        separationOutput ??= Path.Combine(vm.Client.Root, "14_Workspace");
        var input = VoicePathField(Locale.Text("Input audio"), Locale.Text("Select up to 20 recordings"));
        var folder = VoicePathField(Locale.Text("Output location"), "");
        var pick = Command(Locale.Text("Choose audio"), Symbol.OpenFile, async () =>
        {
            var picker = new FileOpenPicker { SuggestedStartLocation = PickerLocationId.MusicLibrary };
            foreach (var ext in DettatoService.Extensions) picker.FileTypeFilter.Add(ext);
            InitializeWithWindow.Initialize(picker, WindowNative.GetWindowHandle(this));
            var files = await picker.PickMultipleFilesAsync();
            if (files.Count > 20) throw new InvalidOperationException(Locale.Text("Select up to 20 recordings"));
            if (files.Count > 0) separationInputs = files.Select(f => f.Path).ToArray();
            renderSeparation?.Invoke();
        });
        var browse = Command(Locale.Text("Change location"), Symbol.Folder, async () =>
        {
            separationOutput = await PickFolder() ?? separationOutput;
            renderSeparation?.Invoke();
        });
        var format = Combo(Locale.Text("Export format"), [
            new Choice("wav32", Locale.Text("WAV · 32-bit float")),
            new Choice("wav24", "WAV · 24-bit PCM"), new Choice("flac", "FLAC · 24-bit")], separationFormat);
        format.SelectionChanged += (_, _) => separationFormat = Selected(format);
        var checks = new Dictionary<string, CheckBox>();
        var grid = new Grid { ColumnSpacing = 8 };
        foreach (var (stem, label) in StemNames)
        {
            var check = new CheckBox { Content = Locale.Text(label), IsChecked = separationStems.Contains(stem), MinWidth = 0 };
            check.Click += (_, _) =>
            {
                if (check.IsChecked == true) separationStems.Add(stem); else separationStems.Remove(stem);
                renderSeparation?.Invoke();
            };
            checks.Add(stem, check);
            grid.Children.Add(check);
        }
        void Arrange(double width)
        {
            int columns = Math.Clamp((int)(width / 176), 1, 5);
            if (columns == grid.ColumnDefinitions.Count) return;
            grid.ColumnDefinitions.Clear();
            grid.RowDefinitions.Clear();
            for (int i = 0; i < columns; i++) grid.ColumnDefinitions.Add(new ColumnDefinition());
            for (int i = 0; i < checks.Count; i++)
            {
                if (i % columns == 0) grid.RowDefinitions.Add(new RowDefinition { Height = GridLength.Auto });
                Grid.SetColumn((FrameworkElement)grid.Children[i], i % columns);
                Grid.SetRow((FrameworkElement)grid.Children[i], i / columns);
            }
        }
        Arrange(760);
        grid.SizeChanged += (_, e) => Arrange(e.NewSize.Width);
        Button Preset(string label, params string[] stems)
        {
            var btn = new Button { Content = Locale.Text(label) };
            btn.Click += (_, _) =>
            {
                separationStems.Clear();
                separationStems.UnionWith(stems);
                foreach (var (id, check) in checks) check.IsChecked = separationStems.Contains(id);
                renderSeparation?.Invoke();
            };
            return btn;
        }
        var presets = Row(Preset("Vocals + instrumental", "vocals", "instrumental"),
            Preset("12 stems", StemNames.Keys.Where(k => k != "instrumental").ToArray()), Preset("Clear stems"));
        var options = new ContentControl { HorizontalContentAlignment = HorizontalAlignment.Stretch,
            Content = Stack(VoiceProcessingColumns(input, pick, GridLength.Auto),
            VoiceProcessingColumns(folder, browse, GridLength.Auto),
            VoiceProcessingColumns(format, presets, GridLength.Auto), grid) };
        var status = Text("");
        var progress = new ProgressBar { Maximum = 100 };
        var results = Stack();
        var start = new Button { Content = Locale.Text("Separate music"), Style = (Style)Application.Current.Resources["AccentButtonStyle"] };
        var cancel = new Button { Content = Locale.Text("Cancel") };
        AutomationProperties.SetAutomationId(start, "DeformerStart");
        AutomationProperties.SetAutomationId(status, "DeformerStatus");
        var header = Stack(Text("Meta DeFormer-M", 22), Text(Locale.Text("Local GPU · 44.1 kHz stereo · CC BY-NC 4.0"), 13));
        header.Spacing = 3;
        var form = Stack(header, options, VoiceProcessingColumns(status, Row(start, cancel), GridLength.Auto), progress, results);
        AudioForm(form, 960);
        void Render()
        {
            var job = SeparationJob;
            bool busy = separationSubmitting || StudioPending(job);
            options.IsEnabled = !busy;
            input.Text = string.Join("  ·  ", separationInputs.Select(p => Path.GetFileName(p)));
            ToolTipService.SetToolTip(input, string.Join("\n", separationInputs));
            folder.Text = separationOutput;
            start.IsEnabled = !busy && available && separationInputs.Length > 0 && separationStems.Count > 0;
            cancel.Visibility = progress.Visibility = busy ? Visibility.Visible : Visibility.Collapsed;
            cancel.IsEnabled = !separationSubmitting && job?["status"]?.ToString() != "cancelling";
            int pct = job?["progress"]?.GetValue<int>() ?? 0;
            progress.Value = pct;
            progress.IsIndeterminate = busy && pct == 0;
            status.Text = !available ? Locale.Text("DeFormer-M is unavailable") + ": " + item?["missing"]
                : Locale.Format("{0} recordings · {1} outputs", separationInputs.Length, separationInputs.Length * separationStems.Count);
            results.Children.Clear();
            if (separationSubmitting || job == null) return;
            switch (job["status"]?.ToString())
            {
                case "queued": status.Text = Locale.Text("Waiting for exclusive GPU access"); break;
                case "cancelling": status.Text = Locale.Text("Canceling task…"); break;
                case "cancelled": results.Children.Add(Text(Locale.Text("Canceled"))); break;
                case "failed": results.Children.Add(Text(job["error"]!.ToString())); break;
                case "running":
                    status.Text = job["track"]?.GetValue<int>() is > 0
                        ? Locale.Format("Recording {0}/{1} · {2}%", job["track"], job["count"], pct)
                        : Locale.Text("Loading DeFormer-M");
                    if (job["eta"]?.GetValue<int>() is > 0) status.Text += Locale.Format(" · ~{0} s left on this recording", job["eta"]);
                    break;
                case "completed": SeparationResults(results, job); break;
            }
        }
        start.Click += (_, _) => Run(async () =>
        {
            if (separationSubmitting || StudioPending(SeparationJob)) return;
            audio.StopPlayback();
            separationSubmitting = true;
            renderSeparation?.Invoke();
            try
            {
                var job = await vm.Client.Post(StudioApi + "jobs", new { tool = "deformer", mode = "separate",
                    audio_files = separationInputs, output_dir = separationOutput, audio_format = separationFormat, stems = separationStems.ToArray() });
                studioJobs["deformer"] = job;
                Run(() => WatchJob(job));
            }
            finally { separationSubmitting = false; renderSeparation?.Invoke(); }
        });
        cancel.Click += (_, _) => Run(async () =>
        {
            if (SeparationJob is not {} job || !StudioPending(job)) return;
            cancel.IsEnabled = false;
            try { await vm.Client.Post(StudioApi + "jobs/" + job["id"] + "/cancel"); }
            finally { renderSeparation?.Invoke(); }
        });
        renderSeparation = Render;
        Render();
        if (SeparationJob is { } active && StudioPending(active)) Run(() => WatchJob(active));
    }

    private void SeparationResults(StackPanel results, JsonNode job)
    {
        var files = job["files"]!.AsArray().OfType<JsonObject>().ToArray();
        var sources = files.Select(f => f["source"]!.ToString()).Distinct().ToArray();
        var choose = Combo(Locale.Text("Last export"), sources.Select((p, i) => new Choice(p, $"{i+1:00} · {Path.GetFileName(p)}")));
        var directory = job["folder"]!.ToString();
        var open = Command(Locale.Text("Open output folder"), Symbol.Folder, async () =>
        {
            if (!await Launcher.LaunchFolderAsync(await StorageFolder.GetFolderFromPathAsync(directory)))
                throw new InvalidOperationException(Locale.Text("Could not open the output folder."));
        });
        AutomationProperties.SetAutomationId(open, "DeformerOpen");
        var mixer = Stack();
        results.Children.Add(VoiceProcessingColumns(choose, open, GridLength.Auto));
        results.Children.Add(mixer);
        void Rebuild()
        {
            audio.StopPlayback();
            mixer.Children.Clear();
            var source = Selected(choose);
            var tracks = files.Where(f => f["source"]!.ToString() == source)
                .ToDictionary(f => f["stem"]!.ToString(), f => f["path"]!.ToString());
            var controls = new Dictionary<string, (Slider gain, ToggleButton mute, ToggleButton solo)>();
            Dictionary<string, float> Levels()
            {
                bool soloing = controls.Values.Any(c => c.solo.IsChecked == true);
                return controls.ToDictionary(k => k.Key, k => k.Value.mute.IsChecked == true ||
                    (soloing && k.Value.solo.IsChecked != true) ? 0f : (float)(k.Value.gain.Value / 100));
            }
            void RefreshMix()
            {
                foreach (var (path, gain) in Levels()) audio.SetMixLevel(path, gain);
            }
            var play = Command(Locale.Text("Play mix"), Symbol.Play, () =>
            {
                audio.PlayMix(Levels(), outputDevice);
                return Task.CompletedTask;
            });
            var original = Command(Locale.Text("Original"), Symbol.Audio, () =>
            {
                audio.PlayMix(new Dictionary<string, float> { [source] = 1f }, outputDevice);
                return Task.CompletedTask;
            });
            var stop = Icon(Symbol.Stop, Locale.Text("Stop preview"), () => { audio.StopPlayback(); return Task.CompletedTask; });
            mixer.Children.Add(VoiceProcessingColumns(Text(Locale.Format("{0} files · Peak reserved: {1} MiB", files.Length, job["peak_mib"]), 13),
                Row(original, play, stop), GridLength.Auto));
            foreach (var (stem, path) in tracks)
            {
                var label = Locale.Text(StemNames[stem]);
                var gain = new Slider { Minimum = 0, Maximum = 100, Value = 100, MinWidth = 60, VerticalAlignment = VerticalAlignment.Center };
                AutomationProperties.SetName(gain, label);
                gain.ValueChanged += (_, _) => RefreshMix();
                ToggleButton Toggle(string letter, string name)
                {
                    var toggle = new ToggleButton { Content = letter, MinWidth = 36 };
                    ToolTipService.SetToolTip(toggle, Locale.Text(name));
                    AutomationProperties.SetName(toggle, label + " · " + Locale.Text(name));
                    toggle.Click += (_, _) => RefreshMix();
                    return toggle;
                }
                var mute = Toggle("M", "Mute stem");
                mute.IsChecked = stem == "instrumental" && tracks.Keys.Any(k => k is not ("vocals" or "instrumental"));
                var solo = Toggle("S", "Solo stem");
                controls.Add(path, (gain, mute, solo));
                var midi = Command("MIDI", Symbol.MusicInfo, async () =>
                {
                    if (midiCancellation != null) throw new InvalidOperationException(Locale.Text("Stop the active test first."));
                    midiInput = path;
                    midiOutput = Path.GetDirectoryName(path);
                    midiResult = null; midiError = null; midiStatus = "Ready to transcribe";
                    await ShowPage("midi-process");
                });
                AutomationProperties.SetAutomationId(midi, "DeformerMidi-" + stem);
                var title = Text(label);
                title.Width = 132;
                title.VerticalAlignment = VerticalAlignment.Center;
                var left = new Grid { ColumnSpacing = 8 };
                left.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
                left.ColumnDefinitions.Add(new ColumnDefinition());
                left.Children.Add(title);
                Grid.SetColumn(gain, 1);
                left.Children.Add(gain);
                mixer.Children.Add(VoiceProcessingColumns(left, Row(mute, solo, midi), GridLength.Auto));
            }
        }
        choose.SelectionChanged += (_, _) => Rebuild();
        Rebuild();
    }
}
