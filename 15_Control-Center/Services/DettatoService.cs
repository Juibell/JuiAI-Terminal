using System.Diagnostics;
using System.Text.Json.Nodes;

namespace JuiAI.ControlCenter.Services;

internal sealed record MidiTrack(string Name, int Notes, bool Drums);
internal sealed record MidiResult(string File, double Seconds, bool DrumsSkipped, MidiTrack[] Tracks);

internal sealed class DettatoService(string projectRoot)
{
    internal static readonly string[] Extensions = [".wav", ".mp3", ".flac", ".ogg", ".m4a", ".aiff", ".aif", ".opus"];
    private readonly string home = Path.Combine(projectRoot, "02_Models", "Dettato");
    private string Python => Path.Combine(home, ".venv", "Scripts", "python.exe");
    private string Weights => Path.Combine(home, "weights");
    internal bool Ready => File.Exists(Python) && new[] { "dettato", "dettato-evidence", "dettato-grouper", "dettato-drums" }
        .All(name => File.Exists(Path.Combine(Weights, name, "config.json")) && File.Exists(Path.Combine(Weights, name, "model.safetensors")));

    internal async Task<MidiResult> ConvertAsync(string input, string folder, CancellationToken token)
    {
        token.ThrowIfCancellationRequested();
        if (!Ready) throw new InvalidOperationException(Locale.Format("Dettato is not ready. Run {0}.", @"02_Models\Dettato\Install-Dettato.ps1"));
        input = Path.GetFullPath(input);
        if (!File.Exists(input) || !Extensions.Contains(Path.GetExtension(input), StringComparer.OrdinalIgnoreCase))
            throw new InvalidOperationException(Locale.Text("Choose a supported local audio file."));
        if (!Directory.Exists(folder)) throw new DirectoryNotFoundException(Locale.Text("The output folder does not exist."));
        string stem = Path.GetFileNameWithoutExtension(input), id = Guid.NewGuid().ToString("N");
        string staging = Path.Combine(folder, ".dettato-" + id), result = Path.Combine(folder, $"MIDI-{DateTime.Now:yyyyMMdd-HHmmss}-{id[..8]}");
        string mid = Path.Combine(staging, stem + ".mid"), json = Path.Combine(staging, stem + ".json");
        var start = new ProcessStartInfo(Python) { WorkingDirectory = home, UseShellExecute = false,
            CreateNoWindow = true, RedirectStandardOutput = true, RedirectStandardError = true,
            StandardOutputEncoding = System.Text.Encoding.UTF8, StandardErrorEncoding = System.Text.Encoding.UTF8 };
        foreach (string arg in new[] { "-I", "-X", "utf8", "-m", "dettato", "--device", "cpu", "-o", staging, "--", input })
            start.ArgumentList.Add(arg);
        start.Environment["DETTATO_WEIGHTS"] = Weights;
        start.Environment["HF_HUB_OFFLINE"] = "1";
        start.Environment["OMP_NUM_THREADS"] = start.Environment["MKL_NUM_THREADS"] = "4";
        Directory.CreateDirectory(staging);
        try
        {
            using var process = Process.Start(start) ?? throw new InvalidOperationException(Locale.Text("Could not start Dettato."));
            var stdout = process.StandardOutput.ReadToEndAsync();
            var stderr = process.StandardError.ReadToEndAsync();
            try { await process.WaitForExitAsync(token); }
            catch (OperationCanceledException)
            {
                try { if (!process.HasExited) process.Kill(entireProcessTree: true); } catch (InvalidOperationException) { }
                await process.WaitForExitAsync();
                await Task.WhenAll(stdout, stderr);
                throw;
            }
            var logs = await Task.WhenAll(stdout, stderr);
            if (process.ExitCode != 0)
            {
                var detail = string.Join("\n", logs).Trim();
                throw new InvalidOperationException(Locale.Format("Dettato transcription failed: {0}", detail.Length > 650 ? detail[^650..] : detail));
            }
            var summary = JsonNode.Parse(await System.IO.File.ReadAllTextAsync(json, token))!;
            var tracks = summary["tracks"]!.AsArray().Select(t => new MidiTrack(t!["name"]!.GetValue<string>(),
                t["notes"]!.GetValue<int>(), t["is_drum"]!.GetValue<bool>())).ToArray();
            using (var file = System.IO.File.OpenRead(mid))
            {
                byte[] header = new byte[4];
                file.ReadExactly(header);
                if (!header.AsSpan().SequenceEqual("MThd"u8)) throw new InvalidDataException(Locale.Text("The output is not a valid MIDI file."));
            }
            var completed = new MidiResult(Path.Combine(result, stem + ".mid"), summary["seconds"]!.GetValue<double>(),
                summary["drums"] is JsonValue, tracks);
            token.ThrowIfCancellationRequested();
            Directory.Move(staging, result);
            return completed;
        }
        finally
        {
            if (Directory.Exists(staging))
            {
                File.Delete(mid); File.Delete(json);
                Directory.Delete(staging);
            }
        }
    }
}
