using System.Diagnostics;
using System.Text;

namespace JuiAI.ControlCenter.Services;

internal static class SakanaCode
{
    internal static ProcessStartInfo Command(string verb, Guid? job = null)
    {
        if (verb is not ("login" or "open" or "version" or "doctor" or "ask" or "stop") ||
            (verb is "ask" or "stop") != job.HasValue)
            throw new ArgumentException(nameof(verb));
        bool console = verb is "login" or "open";
        var start = new ProcessStartInfo(Path.Combine(Environment.SystemDirectory, "wsl.exe"))
        {
            UseShellExecute = console, CreateNoWindow = !console,
            RedirectStandardInput = !console, RedirectStandardOutput = !console,
            RedirectStandardError = !console
        };
        foreach (var arg in new[] { "-d", "Ubuntu-26.04", "--cd", "~", "--exec", "./JuiAI/bin/jui-sakana", verb })
            start.ArgumentList.Add(arg);
        if (job.HasValue) start.ArgumentList.Add(job.Value.ToString("N"));
        if (!console)
        {
            start.StandardInputEncoding = new UTF8Encoding(false);
            start.StandardOutputEncoding = start.StandardErrorEncoding = Encoding.UTF8;
        }
        return start;
    }

    internal static Task Open(string verb)
    {
        using var process = Process.Start(Command(verb));
        return Task.CompletedTask;
    }

    internal static async Task<string> Run(string verb, Guid? job = null, string? prompt = null)
    {
        using var process = Process.Start(Command(verb, job))!;
        var output = process.StandardOutput.ReadToEndAsync();
        var errors = process.StandardError.ReadToEndAsync();
        try
        {
            if (prompt != null) await process.StandardInput.WriteAsync(prompt);
        }
        catch (IOException) when (process.HasExited) { }
        finally { process.StandardInput.Close(); }
        try { await process.WaitForExitAsync().WaitAsync(TimeSpan.FromSeconds(verb == "ask" ? 630 : 25)); }
        catch (TimeoutException)
        {
            if (!process.HasExited) process.Kill();
            throw new TimeoutException(Locale.Text("Sakana Code timed out."));
        }
        var text = (await output).Trim();
        var error = await errors;
        if (verb == "stop")
        {
            if (process.ExitCode != 0)
                throw new InvalidOperationException(Locale.Text("Could not confirm that Sakana Code stopped."));
            return "";
        }
        if (process.ExitCode != 0)
        {
            if (error.Contains("sakana login") || text.Contains("sakana login"))
                throw new InvalidOperationException(Locale.Text("Sign in to Sakana Code first."));
            throw new InvalidOperationException(Locale.Text("Sakana Code failed. Check Ubuntu-26.04 and sign-in status."));
        }
        // The diagnostic output can include account and endpoint details.
        return verb == "doctor" ? Locale.Text("Ready") : text;
    }
}
