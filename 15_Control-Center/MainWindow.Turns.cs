using System.Text.Json.Nodes;
using System.Threading.Channels;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Controls;
using NAudio.Wave;

namespace JuiAI.ControlCenter;

public sealed partial class MainWindow
{
    private bool simulateReply;
    private CancellationTokenSource? turnCapture;

    private void AddTurnOptions(StackPanel fields, Action refresh)
    {
        if (studioMode == "turn-audio")
        {
            var sample = Path.Combine(vm.Client.Root, @"02_Models\realtime1-mini-atd\examples\sample_speech.wav");
            if (File.Exists(sample))
            {
                var load = Command(Locale.Text("Use example audio"), Symbol.Audio, () =>
                {
                    studioInput = sample;
                    studioJob = null;
                    refresh();
                    return Task.CompletedTask;
                });
                AutomationProperties.SetAutomationId(load, "TurnSample");
                fields.Children.Add(load);
            }
        }
        var test = new CheckBox { Content = Locale.Text("Simulate Jui speaking at the start"), IsChecked = simulateReply };
        test.Click += (_, _) => { simulateReply = test.IsChecked == true; studioJob = null; refresh(); };
        fields.Children.Add(test);
    }

    private void AddTurnResults(StackPanel panel, JsonNode job)
    {
        if (job["mode"]?.ToString() == "turn-live" && job["status"]?.ToString() == "running")
        {
            if (job["stage"]?.ToString() == "stopping") return;
            if (job["stage"]?.ToString() != "ready")
                panel.Children.Add(Text(Locale.Text("Warming up · microphone off")));
            else if (turnCapture == null)
            {
                var start = Command(Locale.Text("Start microphone"), Symbol.Microphone,
                    () => ListenForTurns(job["id"]!.ToString()));
                AutomationProperties.SetAutomationId(start, "TurnListen");
                panel.Children.Add(start);
            }
            else panel.Children.Add(Text(Locale.Text("Microphone on · local detection"), 16));
        }
        if (job["atd"] is JsonObject stats)
            panel.Children.Add(Text(stats["chunks"]!.GetValue<int>() == 0 ? Locale.Text("No audio received") :
                Locale.Format("{0} chunks · median processing {1:0.0} ms per 320 ms",
                stats["chunks"]!.GetValue<int>(), stats["step_ms"]!.GetValue<double>())));
        if (job["turns"] is not JsonArray ticks || ticks.Count == 0) return;
        var lines = new List<string>();
        foreach (var tick in ticks.OfType<JsonArray>().Reverse())
        {
            string label = tick[1]?.ToString() switch
            {
                "background_user_silent" => "Silence",
                "background_user_speak" => "Speaking",
                "background_third_party" => "Background conversation",
                "user_turn_taken" => tick[2]!.GetValue<bool>() ? "Interruption" : "Speech onset",
                "user_backchannel" => "Brief acknowledgment",
                "user_turn_end_eager" => "Possible turn end",
                "user_turn_resumed" => "Speech resumed",
                "user_turn_end" => "Turn ended",
                _ => "Unknown"
            };
            lines.Add($"{TimeSpan.FromSeconds(tick[0]!.GetValue<double>()):mm\\:ss\\.ff}    {Locale.Text(label)}");
        }
        var timeline = Text(string.Join(Environment.NewLine, lines), 15);
        AutomationProperties.SetAutomationId(timeline, "TurnTimeline");
        panel.Children.Add(timeline);
    }

    private async Task ListenForTurns(string id)
    {
        if (turnCapture != null || audio.Recording || page != "local-studio" ||
            studioJob?["id"]?.ToString() != id || studioJob["status"]?.ToString() != "running") return;
        using var session = CancellationTokenSource.CreateLinkedTokenSource(lifetime.Token);
        turnCapture = session;
        try
        {
            var samples = Channel.CreateBounded<byte[]>(16);
            using var mic = new WaveInEvent { DeviceNumber = inputDevice, WaveFormat = new WaveFormat(16000,16,1), BufferMilliseconds = 80 };
            mic.DataAvailable += (_, e) =>
            {
                if (!samples.Writer.TryWrite(e.Buffer.AsSpan(0, e.BytesRecorded).ToArray()))
                    samples.Writer.TryComplete(new InvalidOperationException("Audio stream is out of sync"));
            };
            mic.RecordingStopped += (_, e) => samples.Writer.TryComplete(e.Exception);
            mic.StartRecording();
            renderStudio?.Invoke();
            // 320 ms of PCM16 per step, plus the encoder's 15 ms lookahead once.
            var frame = new byte[10720];
            int used = 0, sequence = 0;
            await foreach (var block in samples.Reader.ReadAllAsync(session.Token))
            {
                for (int pos = 0; pos < block.Length;)
                {
                    session.Token.ThrowIfCancellationRequested();
                    int count = Math.Min(block.Length - pos, frame.Length - used);
                    Buffer.BlockCopy(block, pos, frame, used, count);
                    used += count;
                    pos += count;
                    if (used != frame.Length) continue;
                    await vm.Client.SendTurnFrame(id, sequence++, frame, session.Token);
                    if (sequence == 1875) return;
                    if (sequence == 1) frame = new byte[10240];
                    used = 0;
                }
            }
        }
        finally
        {
            turnCapture = null;
            if (studioJob?["id"]?.ToString() == id && studioJob["status"]?.ToString() == "running")
            {
                studioJob["stage"] = "stopping";
                if (!lifetime.IsCancellationRequested)
                    await vm.Client.Post(StudioApi+"jobs/"+id+"/cancel", seconds: 5);
            }
            renderStudio?.Invoke();
        }
    }
}
