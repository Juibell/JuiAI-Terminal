using System.Net;
using JuiAI.ControlCenter;
using System.Text;
using System.Text.Json.Nodes;
using JuiAI.ControlCenter.Services;
using JuiAI.ControlCenter.ViewModels;

if (args.Contains("--midi-smoke"))
{
    await MidiChecks.Run(JuiClient.FindRoot());
    return;
}
if (args.Contains("--sakana-smoke"))
{
    Console.WriteLine(await SakanaCode.Run("version"));
    try { Console.WriteLine(await SakanaCode.Run("doctor")); }
    catch (InvalidOperationException error) when (error.Message == Locale.Text("Sign in to Sakana Code first."))
    {
        Console.WriteLine(error.Message);
    }
    return;
}
int checks = 0;
var ask = SakanaCode.Command("ask", Guid.Empty);
Check(ask.RedirectStandardInput && ask.CreateNoWindow && !ask.UseShellExecute &&
    ask.ArgumentList.Last() == Guid.Empty.ToString("N"), "Sakana prompts are not on the command line");
Check(!SakanaCode.Command("login").RedirectStandardInput, "Sakana sign-in belongs to the official CLI");
var legacyUpdate = JsonNode.Parse("""{"status":"failed","result":{"updated":["hermes"],"failed":[{"tool":"opencode","error":"\u66f4\u65b0\u5931\u8d25"}]}}""")!;
Check(UpdatePresentation.Status(legacyUpdate) == "Partially updated", "distinguish partial from total failure");
Check(UpdatePresentation.Tool(legacyUpdate, "hermes").Phase == "Updated", "older reports retain individual successes");
Check(UpdatePresentation.Tool(legacyUpdate, "opencode") == ("Failed", "更新失败"), "legacy errors render as decoded text");
var liveUpdate = JsonNode.Parse("""{"status":"running","tools":{"openclaw":{"phase":"Verifying executable and version"}}}""")!;
Check(UpdatePresentation.Tool(liveUpdate, "openclaw").Phase == "Verifying executable and version", "keep live update stages");
using (var listener = new System.Net.Sockets.TcpListener(IPAddress.Loopback, 0))
{
    listener.Start();
    var port = ((IPEndPoint)listener.LocalEndpoint).Port;
    Check(JuiClient.MayHaveListener(port), "probe a live listener before deciding to launch");
    listener.Stop();
    Check(!JuiClient.MayHaveListener(port), "do not wait for HTTP on an unused port");
}
var idleRoot = Directory.CreateTempSubdirectory();
try
{
    var work = new DesktopWork(idleRoot.FullName);
    var first = work.Enter(); var second = work.Enter();
    first.Dispose(); first.Dispose();
    Check(work.Busy, "a remaining task prevents exit after another completes");
    var path = Path.Combine(idleRoot.FullName, "05_Agent-Router", ".runtime", "desktop-work.lock");
    try { using var exclusive = File.Open(path, FileMode.Open, FileAccess.ReadWrite, FileShare.None); throw new Exception("Expected busy gate"); }
    catch (IOException) { Check(true, "controller stop cannot acquire a busy desktop gate"); }
    second.Dispose();
    using var shutdown = File.Open(path, FileMode.Open, FileAccess.ReadWrite, FileShare.None);
    Check(!work.Busy, "idle only after last task");
    try { using var late = work.Enter(); throw new Exception("Expected shutdown gate"); }
    catch (IOException) { Check(!work.Busy, "no new task starts during accepted shutdown"); }
}
finally { idleRoot.Delete(true); }
var routes = new ShellNavigation();
Check(ShellNavigation.LaunchPage(["--avatar"]) == "avatar", "Avatar command-line entry");
Check(ShellNavigation.LaunchPage(["--pocora"]) == "pocora" && new ShellNavigation().Visit("pocora").Id == "conversations", "PoCoRA has a separate stage");
Check(ShellNavigation.Areas.Select(a => a.Id).SequenceEqual(["conversations", "workspace", "models", "audio", "settings"]), "four work areas and a settings footer");
Check(ShellNavigation.Areas.SelectMany(a => a.Tabs).Select(t => t.Page).Order().SequenceEqual(
    new[] { "chat", "history", "avatar", "pocora", "agents", "models", "debug", "local-studio", "resources", "workspace", "memory", "voice", "voice-processing", "music-separation", "live-voice-chat", "system-captions", "midi-process", "tools", "updates", "settings" }.Order()), "all destinations map exactly once");
Check(ShellNavigation.LaunchPage(["--resources"]) == "resources" && new ShellNavigation().Visit("resources").Id == "models", "resource center opens inside Models and agents");
Check(new ShellNavigation().Visit("music-separation").Id == "audio", "music separation belongs to Audio studio");
Check(ShellNavigation.Areas.Select(a => routes.Resume(a.Id)).SequenceEqual(["chat", "workspace", "models", "voice-processing", "settings"]), "area landing pages");
Check(ShellNavigation.LaunchPage(["--haru"]) == "live-voice-chat", "Haru command-line entry selects only the voice page");
Check(ShellNavigation.LaunchPage(["--debug", "--studio"]) == "local-studio" && ShellNavigation.LaunchPage([]) == null, "existing launch precedence and default");
foreach (var (leaf, area) in new[] { ("live-voice-chat","audio"), ("midi-process","audio"), ("history","conversations"), ("debug","models"), ("tools","settings") })
    Check(routes.Visit(leaf).Id == area && routes.Resume(area) == leaf, "explicit route and restore: " + leaf);
routes.Visit("chat");
Check(routes.Resume("conversations") == "chat" && routes.Resume("audio") == "midi-process" && new ShellNavigation().Resume("audio") == "voice-processing", "deep links override only their area; restart resets tabs");
var state = """
{"workspace_id":"test","models":[{"id":"main","name":"Main","enabled":true,"capabilities":["text","tools"]},{"id":"alternate","name":"Alternate","enabled":true,"capabilities":["text"]},{"id":"disabled","name":"Disabled","enabled":false,"capabilities":["text"]},{"id":"audio","name":"Voice","enabled":true,"capabilities":["tts"]}],"roles":{"id":"global","bindings":{"main":"main","code":"main"},"agents":{"opencode":"main"}},"workspaces":[{"id":"test","name":"Test workspace"}]}
""";
JsonObject? mainPatch = null;
HttpMethod? mainMethod = null;
var transport = new FakeHandler(request => request.RequestUri!.AbsolutePath switch
{
    "/api/v1/state" => (HttpStatusCode.OK, state),
    "/api/v1/roles/main" => ChangeMain(request),
    "/api/v1/conversations" => (HttpStatusCode.OK, "[{\"id\":\"a\",\"title\":\"Older\",\"favorite\":false,\"updated\":\"2026-01-01\"},{\"id\":\"b\",\"title\":\"Pinned\",\"favorite\":true,\"updated\":\"2025-01-01\"}]"),
    _ => (HttpStatusCode.TooManyRequests, "{\"error\":{\"code\":\"rate_limited\",\"message\":\"rate limited\"}}")
});
using var client = new JuiClient(transport);
var vm = new ControlViewModel(client);
await vm.Refresh();
Check(vm.WorkspaceId == "test", "workspace selection");
vm.State["workspace_roles"] = JsonNode.Parse("""[{"id":"test","bindings":{"main":"alternate","code":"alternate","tts":"audio"},"agents":{"openclaw":"main"}}]""");
Check(vm.EffectiveModel("main","test") == "alternate" && vm.EffectiveModel("main","other") == "main", "workspace overrides stay scoped");
Check(vm.EffectiveModel("hermes","test") == "alternate" && vm.EffectiveModel("openclaw","test") == "main", "agent assignment then inherited reasoning");
Check(vm.EffectiveModel("tts","test") == "audio" && vm.EffectiveModel("asr","test") == null, "voice roles do not fall back to text");
Check(vm.EffectiveModel("opencode","test") == "main", "explicit global agent override wins over inherited code role");
Check(UpdatePresentation.Available(JsonNode.Parse("""{"tools":{"hermes":{"phase":"Update available"},"opencode":{"phase":"Failed"}}}""")) == 1, "exclude failed checks from update badge");
Check(vm.ModelChoices("text").Select(choice => choice.Id).SequenceEqual(["main", "alternate"]), "enabled/capability filtering");
Check(vm.ModelChoices("tts").Single().Id == "audio", "voice role filtering");
Check(vm.WorkspaceChoices().Single().Name == "Test workspace", "workspace contract");
Check(vm.MainModelId == "main" && vm.MainModelName == "Main", "current default main model");
await vm.SetMainModel("alternate");
Check(mainMethod == HttpMethod.Patch && mainPatch?.Count == 1 && mainPatch["model_ref"]?.ToString() == "alternate", "change only the default main model");
Check(vm.MainModelId == "alternate" && vm.MainModelName == "Alternate" && vm.State["roles"]?["bindings"]?["code"]?.ToString() == "main" && vm.State["roles"]?["agents"]?["opencode"]?.ToString() == "main", "apply updated role state from server");
try { await vm.SetMainModel("disabled"); throw new Exception("Disabled model switch was accepted"); }
catch (InvalidOperationException) { Check(vm.MainModelId == "alternate", "keep default visible when switch is rejected"); }
await vm.RefreshConversations();
Check(vm.Conversations[0].Id == "b", "favorites sort before recency");
bool changed = false;
vm.PropertyChanged += (_, args) => changed |= args.PropertyName == "Status";
vm.Status = "ready";
Check(changed, "MVVM status notifications");
try { await client.Get("error"); throw new Exception("Error response was not rejected"); }
catch (InvalidOperationException error) { Check(error.Message == "rate limited", "unified error contract"); }
string? debugBody = null; string? debugPath = null;
using var debugClient = new JuiClient(new FakeHandler(request =>
{
    debugPath = request.RequestUri!.PathAndQuery;
    debugBody = request.Content?.ReadAsStringAsync().GetAwaiter().GetResult();
    return (HttpStatusCode.OK, "{\"text\":\"Test reply\"}");
}));
await debugClient.DebugText(new { model_ref = "independent", prompt = "Hello", mode = "text" }, CancellationToken.None);
Check(debugPath == "/api/v1/debug/text" && debugBody!.Contains("independent"), "independent text model target");
await debugClient.DebugTranscribe(new byte[] { 1, 2, 3 }, "asr-model", "test", "recognition-test", false, CancellationToken.None);
Check(debugPath!.Contains("model_ref=asr-model") && debugPath.Contains("request_id=recognition-test"), "independent recognition model target");
using var cancelled = new CancellationTokenSource(); cancelled.Cancel();
try { await debugClient.DebugText(new { model_ref = "independent" }, cancelled.Token); throw new Exception("Cancelled debug request was sent"); }
catch (OperationCanceledException) { Check(true, "debug cancellation token"); }
var preferenceRoot = Directory.CreateTempSubdirectory("jui-locale-");
try
{
    System.Globalization.CultureInfo.CurrentUICulture = new("zh-CN");
    Locale.Load(preferenceRoot.FullName);
    Check(Locale.Language == "en-US" && Locale.Text("Copy code") == "Copy code", "fresh install defaults to English on any system");
    var headers = new List<string>();
    using var languageClient = new JuiClient(new FakeHandler(request =>
    {
        headers.Add(request.Headers.AcceptLanguage.Single().Value);
        return (HttpStatusCode.OK, "{}");
    }));
    await languageClient.Get("test");
    Locale.Save(preferenceRoot.FullName, Locale.Chinese);
    Locale.Load(preferenceRoot.FullName);
    Check(Locale.Text("Copy code") == "复制代码", "Chinese preference survives reloading");
    await languageClient.Get("test");
    Check(headers.SequenceEqual(["en-US", "zh-CN"]), "language change reaches new requests on the same connection");
    Check(vm.MainModelName == "Alternate" && vm.WorkspaceChoices().Single().Name == "Test workspace", "user-authored names stay unchanged");
    using var titleClient = new JuiClient(new FakeHandler(_ => (HttpStatusCode.OK, """
        [{"id":"generated","title":"New chat","title_is_placeholder":true},{"id":"custom","title":"New chat","title_is_placeholder":false},{"id":"legacy","title":"New chat"}]
        """)));
    var history = new ControlViewModel(titleClient);
    await history.RefreshConversations();
    Check(history.Conversations.Single(c => c.Id == "generated").Name == "新对话" &&
        history.Conversations.Where(c => c.Id != "generated").All(c => c.Name == "New chat"),
        "only explicitly generated chat titles are localized");
    Check(Locale.Text("MIDI Process") == "MIDI 转谱" && Locale.Format("Notes: {0}", 7) == "音符数：7", "localized MIDI navigation and track result");
    var path = Path.Combine(preferenceRoot.FullName, "05_Agent-Router", ".runtime", "ui-language.txt");
    File.WriteAllText(path, "not-a-locale");
    Locale.Load(preferenceRoot.FullName);
    Check(Locale.Language == "en-US", "invalid preference defaults to English");
}
finally { preferenceRoot.Delete(true); }
Console.WriteLine($"{checks} client logic checks passed.");

(HttpStatusCode, string) ChangeMain(HttpRequestMessage request)
{
    mainMethod = request.Method;
    mainPatch = JsonNode.Parse(request.Content!.ReadAsStringAsync().GetAwaiter().GetResult())!.AsObject();
    return mainPatch["model_ref"]?.ToString() == "alternate"
        ? (HttpStatusCode.OK, """{"id":"global","bindings":{"main":"alternate","code":"main"},"agents":{"opencode":"main"}}""")
        : (HttpStatusCode.BadRequest, """{"error":{"message":"model unavailable"}}""");
}

void Check(bool value, string label)
{
    if (!value) throw new Exception("Failed: " + label);
    checks++;
    Console.WriteLine("PASS " + label);
}

sealed class FakeHandler(Func<HttpRequestMessage, (HttpStatusCode, string)> respond) : HttpMessageHandler
{
    protected override Task<HttpResponseMessage> SendAsync(HttpRequestMessage request, CancellationToken token)
    {
        var (code, body) = respond(request);
        return Task.FromResult(new HttpResponseMessage(code) { Content = new StringContent(body, Encoding.UTF8, "application/json") });
    }
}
