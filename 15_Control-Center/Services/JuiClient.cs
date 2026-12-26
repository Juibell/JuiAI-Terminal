using System.Net.Http.Headers;
using System.Net.NetworkInformation;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json.Nodes;
using System.Diagnostics;

namespace JuiAI.ControlCenter.Services;

public sealed class JuiClient : IDisposable
{
    private readonly HttpClient http;
    private readonly object eventLock = new();
    private CancellationTokenSource? eventConnection;
    private Process? connectedBackend;
    public string Root { get; } = FindRoot();
    public bool OwnsBackend { get; private set; }
    public JuiClient(HttpMessageHandler? handler = null)
    {
        http = new HttpClient(new LanguageHandler(handler ?? new HttpClientHandler { UseProxy = false, AllowAutoRedirect = false }));
        http.Timeout = Timeout.InfiniteTimeSpan;
        http.BaseAddress = new Uri("http://127.0.0.1:12394/");
    }
    private sealed class LanguageHandler(HttpMessageHandler inner) : DelegatingHandler(inner)
    {
        protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken token)
        {
            request.Headers.AcceptLanguage.Add(new StringWithQualityHeaderValue(Locale.Language));
            return base.SendAsync(request, token);
        }
    }

    public static string FindRoot()
    {
        var directory = new DirectoryInfo(AppContext.BaseDirectory);
        while (directory != null)
        {
            if (File.Exists(Path.Combine(directory.FullName, "05_Agent-Router", "settings.json"))) return directory.FullName;
            directory = directory.Parent;
        }
        throw new InvalidOperationException(Locale.Text("Keep the app inside the extracted JuiAI Terminal project folder."));
    }

    internal static bool MayHaveListener(int port)
    {
        try { return IPGlobalProperties.GetIPGlobalProperties().GetActiveTcpListeners().Any(ep => ep.Port == port); }
        catch (NetworkInformationException) { return true; } // Still probe if the table is unavailable.
    }

    public async Task Connect()
    {
        var settings = JsonNode.Parse(await File.ReadAllTextAsync(Path.Combine(Root, "05_Agent-Router", "settings.json")))!;
        var address = new Uri($"http://127.0.0.1:{settings["port"]}/");
        if (http.BaseAddress != address) http.BaseAddress = address;
        JsonNode? health = null;
        string? launchId = null;
        if (MayHaveListener(http.BaseAddress.Port))
        {
            try { health = await Get("api/health", 3); } catch (HttpRequestException) { } catch (TaskCanceledException) { }
        }
        if (health == null)
        {
            launchId = Guid.NewGuid().ToString();
            await Script("Start-Jui.ps1", "-Native -LaunchId " + launchId);
            health = await Get("api/health", 10);
        }
        if (health?["control_api"]?.GetValue<int>() != 1 || health["native"]?.GetValue<bool>() != true)
            throw new InvalidOperationException(Locale.Text("The legacy web workbench is running. Close it normally, then open JuiAI Terminal."));
        var encrypted = await File.ReadAllBytesAsync(Path.Combine(Root, "05_Agent-Router", ".runtime", "vault", "desktop-auth.bin"));
        var token = Encoding.UTF8.GetString(ProtectedData.Unprotect(encrypted, null, DataProtectionScope.CurrentUser));
        http.DefaultRequestHeaders.Authorization = new AuthenticationHeaderValue("Bearer", token);
        http.DefaultRequestHeaders.Add("X-Jui-Request", "1");
        try
        {
            var file = Path.Combine(Root, "05_Agent-Router", ".runtime", "workbench-process.json");
            var record = JsonNode.Parse(await File.ReadAllTextAsync(file));
            if (record?["Pid"]?.GetValue<int>() is int pid)
            {
                var process = Process.GetProcessById(pid);
                if (process.StartTime.ToUniversalTime().Ticks == record["StartTicks"]?.GetValue<long>())
                {
                    connectedBackend = process;
                    OwnsBackend = launchId != null && record["LaunchId"]?.ToString() == launchId;
                }
                else process.Dispose();
            }
        }
        catch (Exception e) when (e is IOException or ArgumentException or InvalidOperationException or System.Text.Json.JsonException or System.ComponentModel.Win32Exception)
        { /* No verified process handle: fail closed if the server later becomes unreachable. */ }
    }

    internal async Task RequestExit()
    {
        try
        {
            var guard = await Get("api/v1/shutdown/status", 5);
            if (guard["guard_version"]?.GetValue<int>() != 1 || guard["idle"]?.GetValue<bool>() != true)
                throw new InvalidOperationException(Locale.Text("Cannot verify that the controller is idle. Nothing was stopped."));
            if (OwnsBackend) await Post("api/v1/shutdown", seconds: 5);
        }
        catch (HttpRequestException e) when (e.InnerException is System.Net.Sockets.SocketException { SocketErrorCode: System.Net.Sockets.SocketError.ConnectionRefused } && connectedBackend?.HasExited == true)
        { /* The verified controller has already exited; only the idle window remains. */ }
        catch (Exception e) when (e is HttpRequestException or OperationCanceledException)
        { throw new InvalidOperationException(Locale.Text("Cannot verify that the controller is idle. Nothing was stopped."), e); }
    }

    public async Task Script(string file, string arguments)
    {
        var start = new ProcessStartInfo("powershell.exe")
        {
            UseShellExecute = false, CreateNoWindow = true,
            Arguments = $"-NoProfile -ExecutionPolicy Bypass -File \"{Path.Combine(Root, file)}\" {arguments}"
        };
        // Let Windows PowerShell discover its own modules when launched from PowerShell 7.
        start.Environment.Remove("PSModulePath");
        using var process = Process.Start(start) ?? throw new InvalidOperationException(Locale.Text("Could not start the local service."));
        await process.WaitForExitAsync();
        if (process.ExitCode != 0) throw new InvalidOperationException(Locale.Text("Service startup failed. Check the local JuiAI Terminal logs."));
    }

    public Task<JsonNode> Get(string path, int seconds = 120) => Send(HttpMethod.Get, path, null, seconds);
    internal Task<JsonNode> ResourceStatus(CancellationToken token) =>
        Send(HttpMethod.Get, "api/v1/resources", null, 9, token);
    internal Task<JsonNode> ResourceCatalog(CancellationToken token) =>
        Send(HttpMethod.Get, "api/v1/resources/catalog", null, 15, token);
    internal Task<JsonNode> AgentServices(CancellationToken token) =>
        Send(HttpMethod.Get, "api/v1/services", null, 8, token);
    internal Task<JsonNode> CaptionEvents(string id, long after, CancellationToken token)
        => Send(HttpMethod.Get, $"api/v1/system-captions/{id}?after={after}", null, 15, token);
    internal Task<JsonNode> HaruStatus(CancellationToken token) =>
        Send(HttpMethod.Get, "api/v1/haru/status", null, 8, token);
    internal Task<JsonNode> AvatarStatus(CancellationToken token) =>
        Send(HttpMethod.Get, "api/v1/avatar/status", null, 10, token);
    internal Task<JsonNode> AnimateAvatar(object body, CancellationToken token) =>
        Send(HttpMethod.Post, "api/v1/avatar/generate", body, 330, token);
    public Task<JsonNode> Post(string path, object? body = null, int seconds = 180) => Send(HttpMethod.Post, path, body ?? new { }, seconds);
    public Task<JsonNode> SendTurnFrame(string id, int sequence, byte[] pcm, CancellationToken token) =>
        Send(HttpMethod.Post, $"api/v1/local-studio/jobs/{id}/turn-frame", new { sequence, pcm }, 5, token);
    public Task<JsonNode> Put(string path, object body) => Send(HttpMethod.Put, path, body);
    public Task<JsonNode> Patch(string path, object body) => Send(HttpMethod.Patch, path, body);
    public Task<JsonNode> Delete(string path) => Send(HttpMethod.Delete, path);

    private async Task<JsonNode> Send(HttpMethod method, string path, object? body = null, int seconds = 180, CancellationToken cancellation = default)
    {
        using var timeout = CancellationTokenSource.CreateLinkedTokenSource(cancellation);
        timeout.CancelAfter(TimeSpan.FromSeconds(seconds));
        using var request = new HttpRequestMessage(method, path);
        if (body != null) request.Content = new StringContent(System.Text.Json.JsonSerializer.Serialize(body), Encoding.UTF8, "application/json");
        timeout.Token.ThrowIfCancellationRequested();
        using var response = await http.SendAsync(request, timeout.Token);
        var text = await response.Content.ReadAsStringAsync(timeout.Token);
        JsonNode? value = null;
        try { value = JsonNode.Parse(text); } catch (System.Text.Json.JsonException) { }
        if (!response.IsSuccessStatusCode)
            throw new InvalidOperationException(value?["error"]?["message"]?.ToString() ?? value?["detail"]?.ToString() ?? Locale.Format("Request failed: {0}", (int)response.StatusCode));
        return value ?? new JsonObject();
    }

    public async Task<JsonNode> Transcribe(byte[] wav, string workspace, CancellationToken token)
        => await TranscribeAt("api/v1/voice/transcribe?workspace_id=" + Uri.EscapeDataString(workspace), wav, token);

    public Task<JsonNode> DebugText(object body, CancellationToken token) => Send(HttpMethod.Post, "api/v1/debug/text", body, 600, token);
    public Task<JsonNode> DebugSearch(object body, CancellationToken token) => Send(HttpMethod.Post, "api/v1/debug/search", body, 45, token);
    public Task<byte[]> DebugSpeech(object body, CancellationToken token) => SpeechAt("api/v1/debug/speech", body, token);
    public Task<JsonNode> DebugTranscribe(byte[] wav, string model, string workspace, string identity, bool confirmExternal, CancellationToken token)
        => TranscribeAt($"api/v1/debug/transcribe?model_ref={Uri.EscapeDataString(model)}&workspace_id={Uri.EscapeDataString(workspace)}&request_id={identity}&confirm_external={confirmExternal.ToString().ToLowerInvariant()}", wav, token);

    private async Task<JsonNode> TranscribeAt(string path, byte[] wav, CancellationToken token)
    {
        using var content = new ByteArrayContent(wav);
        content.Headers.ContentType = new MediaTypeHeaderValue("audio/wav");
        using var response = await http.PostAsync(path, content, token);
        var value = JsonNode.Parse(await response.Content.ReadAsStringAsync(token))!;
        if (!response.IsSuccessStatusCode) throw new InvalidOperationException(value["error"]?["message"]?.ToString() ?? Locale.Text("Speech recognition failed."));
        return value;
    }

    public Task<byte[]> Speak(object body, CancellationToken token) => SpeechAt("api/v1/voice/speak", body, token);

    private async Task<byte[]> SpeechAt(string path, object body, CancellationToken token)
    {
        using var content = new StringContent(System.Text.Json.JsonSerializer.Serialize(body), Encoding.UTF8, "application/json");
        using var response = await http.PostAsync(path, content, token);
        if (!response.IsSuccessStatusCode)
        {
            var value = JsonNode.Parse(await response.Content.ReadAsStringAsync(token));
            throw new InvalidOperationException(value?["error"]?["message"]?.ToString() ?? Locale.Text("Speech output failed."));
        }
        return await response.Content.ReadAsByteArrayAsync(token);
    }

    public void RefreshEventLanguage()
    {
        lock (eventLock) eventConnection?.Cancel();
    }

    public async Task Events(Func<JsonNode, Task> receive, CancellationToken token, long after = 0)
    {
        long cursor = after;
        while (!token.IsCancellationRequested)
        {
            using var connection = CancellationTokenSource.CreateLinkedTokenSource(token);
            lock (eventLock) eventConnection = connection;
            try
            {
                using var response = await http.GetAsync("api/v1/events?after=" + cursor, HttpCompletionOption.ResponseHeadersRead, connection.Token);
                response.EnsureSuccessStatusCode();
                using var reader = new StreamReader(await response.Content.ReadAsStreamAsync(connection.Token));
                while (await reader.ReadLineAsync(connection.Token) is { } line)
                {
                    if (!line.StartsWith("data: ", StringComparison.Ordinal)) continue;
                    var value = JsonNode.Parse(line[6..])!;
                    cursor = value["seq"]!.GetValue<long>();
                    await receive(value);
                }
            }
            catch (OperationCanceledException) when (token.IsCancellationRequested) { return; }
            catch (OperationCanceledException) when (connection.IsCancellationRequested) { }
            catch (HttpRequestException) { }
            catch (IOException) { }
            finally
            {
                lock (eventLock)
                {
                    if (ReferenceEquals(eventConnection, connection)) eventConnection = null;
                }
            }
            if (!connection.IsCancellationRequested) await Task.Delay(1500, token);
        }
    }

    public void Dispose() { connectedBackend?.Dispose(); http.Dispose(); }
}
