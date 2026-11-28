using System.Text;
using JuiAI.ControlCenter.Services;

internal static class MidiChecks
{
    internal static async Task Run(string root)
    {
        var service = new DettatoService(root);
        if (!service.Ready) throw new Exception("Missing Dettato environment");
        string run = Path.Combine(root, "12_Logs", "Dettato-QA", Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(run);
        string input = Path.Combine(run, "合成旋律 C major.wav");
        int[] pitches = [60, 64, 67, 72, 67, 64, 60, 72];
        const int rate = 44100, length = rate / 2;
        int size = pitches.Length * length * 2;
        using (var writer = new BinaryWriter(File.Create(input)))
        {
            writer.Write("RIFF"u8); writer.Write(36 + size); writer.Write("WAVEfmt "u8);
            writer.Write(16); writer.Write((short)1); writer.Write((short)1); writer.Write(rate);
            writer.Write(rate * 2); writer.Write((short)2); writer.Write((short)16);
            writer.Write("data"u8); writer.Write(size);
            foreach (int pitch in pitches)
            {
                double freq = 440 * Math.Pow(2, (pitch - 69) / 12d);
                for (int i = 0; i < length; i++)
                {
                    double t = i / (double)rate, p = 2 * Math.PI * freq * t;
                    double signal = Math.Sin(p) + .4 * Math.Sin(2 * p) + .2 * Math.Sin(3 * p);
                    writer.Write((short)(t < .42 ? 12500 * Math.Min(t / .008, 1) * Math.Exp(-5 * t) * signal : 0));
                }
            }
        }
        using (var cancellation = new CancellationTokenSource(250))
        {
            try { await service.ConvertAsync(input, run, cancellation.Token); throw new Exception("Cancellation ignored"); }
            catch (OperationCanceledException) { }
        }
        if (Directory.EnumerateDirectories(run).Any()) throw new Exception("Cancelled output was not cleaned up");
        var result = await service.ConvertAsync(input, run, CancellationToken.None);
        if (Math.Abs(result.Seconds - 4) > .02 || result.DrumsSkipped || !result.Tracks.Any(t => !t.Drums && t.Notes > 0))
            throw new Exception("Unexpected transcription summary");
        Console.WriteLine($"{result.File}: {result.Seconds}s, {result.Tracks.Length} tracks, {result.Tracks.Sum(t => t.Notes)} notes");
    }
}
