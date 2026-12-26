using NAudio.Wave;
using NAudio.Wave.SampleProviders;

namespace JuiAI.ControlCenter.Services;

public sealed class AudioService(Func<IDisposable> beginWork) : IDisposable
{
    private IDisposable? captureLease, playbackLease;
    private WaveInEvent? capture;
    private MemoryStream? recording;
    private WaveFileWriter? writer;
    private TaskCompletionSource<byte[]>? recorded;
    private WaveOutEvent? player;
    private WaveFileReader? reader;
    private readonly List<AudioFileReader> mixReaders = [];
    private readonly Dictionary<string, VolumeSampleProvider> mixLevels = [];
    private Stream? playback;
    public bool Recording => capture != null;
    public IReadOnlyList<string> Inputs => Enumerable.Range(0, WaveIn.DeviceCount).Select(i => WaveIn.GetCapabilities(i).ProductName).ToArray();
    public IReadOnlyList<string> Outputs => Enumerable.Range(0, WaveOut.DeviceCount).Select(i => WaveOut.GetCapabilities(i).ProductName).ToArray();

    public void Start(int device)
    {
        StopPlayback();
        captureLease = beginWork();
        try { StartCapture(device); }
        catch { capture?.Dispose(); capture = null; writer?.Dispose(); recording?.Dispose(); captureLease.Dispose(); captureLease = null; throw; }
    }
    private void StartCapture(int device)
    {
        recording = new MemoryStream();
        writer = new WaveFileWriter(new NonClosingStream(recording), new WaveFormat(16000, 16, 1));
        recorded = new TaskCompletionSource<byte[]>(TaskCreationOptions.RunContinuationsAsynchronously);
        capture = new WaveInEvent { DeviceNumber = device, WaveFormat = new WaveFormat(16000, 16, 1), BufferMilliseconds = 100 };
        capture.DataAvailable += (_, e) =>
        {
            if (recording.Length < 16000 * 2 * 40 + 44) writer.Write(e.Buffer, 0, Math.Min(e.BytesRecorded, (int)Math.Max(0, 16000 * 2 * 40 + 44 - recording.Length)));
            else capture?.StopRecording();
        };
        capture.RecordingStopped += (_, e) =>
        {
            writer.Dispose();
            if (e.Exception != null) recorded.TrySetException(e.Exception);
            else recorded.TrySetResult(recording.ToArray());
        };
        capture.StartRecording();
    }
    public async Task<byte[]> Stop()
    {
        if (capture == null || recorded == null) throw new InvalidOperationException(Locale.Text("There is no active recording."));
        try { capture.StopRecording(); return await recorded.Task; }
        finally { capture.Dispose(); capture = null; writer = null; recording?.Dispose(); recording = null; captureLease?.Dispose(); captureLease = null; }
    }
    public void Play(byte[] wav, int device)
    {
        StopPlayback();
        try
        {
            playback = new MemoryStream(wav);
            reader = new WaveFileReader(playback);
            StartPlayer(reader, device);
        }
        catch { StopPlayback(); throw; }
    }
    public void PlayFile(string path, int device)
    {
        StopPlayback();
        try
        {
            playback = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read | FileShare.Delete);
            reader = new WaveFileReader(playback);
            StartPlayer(new SampleToWaveProvider16(reader.ToSampleProvider()), device);
        }
        catch
        {
            StopPlayback();
            throw;
        }
    }
    public void SetMixLevel(string path, float gain)
    {
        if (mixLevels.TryGetValue(path, out var level)) level.Volume = gain;
    }
    public void PlayMix(IReadOnlyDictionary<string, float> levels, int device)
    {
        StopPlayback();
        try
        {
            var mix = new MixingSampleProvider(WaveFormat.CreateIeeeFloatWaveFormat(44100, 2));
            foreach (var (path, gain) in levels)
            {
                var file = new AudioFileReader(path);
                mixReaders.Add(file);
                ISampleProvider source = file;
                if (source.WaveFormat.Channels == 1) source = new MonoToStereoSampleProvider(source);
                if (source.WaveFormat.SampleRate != 44100) source = new WdlResamplingSampleProvider(source, 44100);
                var level = new VolumeSampleProvider(source) { Volume = gain };
                mixLevels[path] = level;
                mix.AddMixerInput(level);
            }
            StartPlayer(new SampleToWaveProvider16(mix), device);
        }
        catch { StopPlayback(); throw; }
    }
    private void StartPlayer(IWaveProvider source, int device)
    {
        var lease = playbackLease = beginWork();
        player = new WaveOutEvent { DeviceNumber = device };
        player.PlaybackStopped += (_, _) => lease.Dispose();
        player.Init(source); player.Play();
    }
    public void StopPlayback()
    {
        player?.Stop(); player?.Dispose(); player = null;
        foreach (var file in mixReaders) file.Dispose();
        mixReaders.Clear();
        mixLevels.Clear();
        reader?.Dispose(); reader = null; playback?.Dispose(); playback = null;
        playbackLease?.Dispose(); playbackLease = null;
    }
    public static byte[] LoadRecording(string path)
    {
        if (new FileInfo(path).Length > 20_000_000) throw new InvalidOperationException(Locale.Text("Audio files must be 20 MB or smaller."));
        using var source = new AudioFileReader(path);
        return NormalizeRecording(source);
    }
    public static byte[] NormalizeWav(byte[] wav)
    {
        using var buffer = new MemoryStream(wav);
        using var source = new WaveFileReader(buffer);
        return NormalizeRecording(source.ToSampleProvider());
    }
    public static (TimeSpan Duration, int SampleRate) DescribeWav(byte[] wav)
    {
        using var stream = new MemoryStream(wav, writable: false);
        using var reader = new WaveFileReader(stream);
        return (reader.TotalTime, reader.WaveFormat.SampleRate);
    }
    private static byte[] NormalizeRecording(ISampleProvider samples)
    {
        if (samples.WaveFormat.Channels == 2) samples = new StereoToMonoSampleProvider(samples);
        if (samples.WaveFormat.Channels != 1) throw new InvalidOperationException(Locale.Text("Choose a mono or stereo audio file."));
        var resampled = new WdlResamplingSampleProvider(samples, 16000);
        var pcm = new SampleToWaveProvider16(resampled);
        using var output = new MemoryStream();
        using (var wav = new WaveFileWriter(new NonClosingStream(output), pcm.WaveFormat))
        {
            var buffer = new byte[8192]; int count; long total = 0;
            while ((count = pcm.Read(buffer, 0, buffer.Length)) > 0)
            {
                total += count;
                if (total > 16000 * 2 * 40) throw new InvalidOperationException(Locale.Text("Test audio must be 40 seconds or shorter."));
                wav.Write(buffer, 0, count);
            }
        }
        return output.ToArray();
    }
    public void Dispose() { capture?.StopRecording(); capture?.Dispose(); captureLease?.Dispose(); StopPlayback(); }
    private sealed class NonClosingStream(Stream inner) : Stream
    {
        public override bool CanRead => inner.CanRead;
        public override bool CanSeek => inner.CanSeek;
        public override bool CanWrite => inner.CanWrite;
        public override long Length => inner.Length;
        public override long Position { get => inner.Position; set => inner.Position = value; }
        public override void Flush() => inner.Flush();
        public override int Read(byte[] buffer, int offset, int count) => inner.Read(buffer, offset, count);
        public override long Seek(long offset, SeekOrigin origin) => inner.Seek(offset, origin);
        public override void SetLength(long value) => inner.SetLength(value);
        public override void Write(byte[] buffer, int offset, int count) => inner.Write(buffer, offset, count);
    }
}
