namespace JuiAI.ControlCenter.Services;

internal sealed class DesktopWork(string root)
{
    private readonly string directory = Path.Combine(root, "05_Agent-Router", ".runtime");
    private int count;
    internal bool Busy => Volatile.Read(ref count) != 0;

    internal IDisposable Enter()
    {
        Directory.CreateDirectory(directory);
        var file = new FileStream(Path.Combine(directory, "desktop-work.lock"),
            FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.ReadWrite);
        Interlocked.Increment(ref count);
        return new Lease(this, file);
    }

    private sealed class Lease(DesktopWork owner, FileStream file) : IDisposable
    {
        private FileStream? handle = file;
        public void Dispose()
        {
            if (Interlocked.Exchange(ref handle, null) is not { } current) return;
            current.Dispose();
            Interlocked.Decrement(ref owner.count);
        }
    }
}
