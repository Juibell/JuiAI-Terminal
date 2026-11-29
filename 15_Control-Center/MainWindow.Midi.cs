using JuiAI.ControlCenter.Services;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Controls;
using Windows.Storage;
using Windows.Storage.Pickers;
using Windows.System;
using WinRT.Interop;

namespace JuiAI.ControlCenter;

public sealed partial class MainWindow
{
    private string? midiInput, midiOutput;
    private string midiStatus = "Waiting for audio";
    private string? midiError;
    private MidiResult? midiResult;
    private CancellationTokenSource? midiCancellation;
    private Task? midiWork;
    private Action? renderMidi;

    private void MidiPage()
    {
        var service = new DettatoService(vm.Client.Root);
        midiOutput ??= Path.Combine(vm.Client.Root, "14_Workspace");
        var title = Text("Dettato", 24);
        var available = service.Ready;
        var runtime = Text(available ? Locale.Text("Multitrack transcription · Local CPU") : Locale.Format("Dettato is not ready. Run {0}.", @"02_Models\Dettato\Install-Dettato.ps1"), 13);
        var input = VoicePathField(Locale.Text("Input audio"), Locale.Text("Choose a recording"));
        var folder = VoicePathField(Locale.Text("Output location"), "");
        var selectFile = Command(Locale.Text("Choose audio"), Symbol.OpenFile, async () =>
        {
            var picker = new FileOpenPicker { SuggestedStartLocation = PickerLocationId.MusicLibrary };
            foreach (var ext in DettatoService.Extensions) picker.FileTypeFilter.Add(ext);
            InitializeWithWindow.Initialize(picker, WindowNative.GetWindowHandle(this));
            if (await picker.PickSingleFileAsync() is { } file)
            {
                midiInput = file.Path; midiResult = null; midiError = null; midiStatus = "Ready to transcribe";
            }
            renderMidi?.Invoke();
        });
        var selectFolder = Command(Locale.Text("Change location"), Symbol.Folder, async () =>
        {
            midiOutput = await PickFolder() ?? midiOutput; renderMidi?.Invoke();
        });
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetAutomationId(input, "MidiInput");
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetAutomationId(selectFile, "MidiChooseFile");
        Microsoft.UI.Xaml.Automation.AutomationProperties.SetAutomationId(selectFolder, "MidiChooseFolder");
        var status = Text("", 14);
        var progress = new ProgressBar { IsIndeterminate = true };
        var start = new Button { Content = Locale.Text("Start transcription"), Style = (Style)Application.Current.Resources["AccentButtonStyle"] };
        var cancel = new Button { Content = Locale.Text("Cancel transcription") };
        var results = Stack();
        var body = Stack(title, runtime, VoiceProcessingColumns(input, selectFile, GridLength.Auto),
            VoiceProcessingColumns(folder, selectFolder, GridLength.Auto), Row(start, cancel), status, progress, results);
        AudioForm(body, 900);

        void Render()
        {
            bool busy = midiCancellation != null;
            input.Text = midiInput ?? ""; folder.Text = midiOutput ?? "";
            selectFile.IsEnabled = selectFolder.IsEnabled = !busy;
            start.IsEnabled = !busy && available && midiInput != null;
            cancel.Visibility = progress.Visibility = busy ? Visibility.Visible : Visibility.Collapsed;
            cancel.IsEnabled = busy && !midiCancellation!.IsCancellationRequested;
            status.Text = midiError ?? Locale.Text(midiStatus);
            results.Children.Clear();
            if (midiResult is not { } result) return;
            results.Children.Add(Text(Locale.Format("Results · {0:0.0} s · Tracks: {1} · Notes: {2}", result.Seconds, result.Tracks.Length, result.Tracks.Sum(t => t.Notes)), 17));
            results.Children.Add(Text(Path.GetFileName(result.File)));
            results.Children.Add(Row(
                Command(Locale.Text("Open MIDI"), Symbol.Play, async () =>
                {
                    if (!await Launcher.LaunchFileAsync(await StorageFile.GetFileFromPathAsync(result.File)))
                        throw new InvalidOperationException(Locale.Text("No application is available to open MIDI files."));
                }),
                Command(Locale.Text("Open output folder"), Symbol.Folder, async () =>
                {
                    if (!await Launcher.LaunchFolderAsync(await StorageFolder.GetFolderFromPathAsync(Path.GetDirectoryName(result.File)!)))
                        throw new InvalidOperationException(Locale.Text("Could not open the output folder."));
                })));
            foreach (var track in result.Tracks)
                results.Children.Add(ItemRow(Text(track.Drums ? Locale.Format("{0} · Percussion", track.Name) : track.Name), Text(Locale.Format("Notes: {0}", track.Notes), 13)));
            if (result.Tracks.Length == 0) results.Children.Add(Text(Locale.Text("No notes detected."), 13));
            if (result.DrumsSkipped) results.Children.Add(Text(Locale.Text("Drum transcription skipped: source sample rate below 40 kHz."), 13));
        }
        start.Click += (_, _) =>
        {
            if (!closing && midiCancellation == null && midiInput != null && midiOutput != null)
                midiWork = ConvertMidi(service, midiInput, midiOutput);
        };
        cancel.Click += (_, _) => { midiCancellation?.Cancel(); midiStatus = "Cancelling transcription…"; renderMidi?.Invoke(); };
        renderMidi = Render; Render();
    }

    private async Task ConvertMidi(DettatoService service, string input, string folder)
    {
        using var cts = CancellationTokenSource.CreateLinkedTokenSource(lifetime.Token);
        midiCancellation = cts; midiResult = null; midiError = null; midiStatus = "Transcribing tracks…"; renderMidi?.Invoke();
        try { using var work = desktopWork.Enter(); midiResult = await service.ConvertAsync(input, folder, cts.Token); midiStatus = "Transcription complete"; }
        catch (OperationCanceledException) { midiStatus = "Transcription cancelled"; }
        catch (Exception error) { midiError = error.Message; }
        finally { midiCancellation = null; renderMidi?.Invoke(); }
    }
}
