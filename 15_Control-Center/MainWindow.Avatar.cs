using JuiAI.ControlCenter.Services;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Controls;
using Microsoft.Web.WebView2.Core;
using System.Text.Json;
using System.Text.Json.Nodes;
using Windows.Storage.Pickers;
using WinRT.Interop;

namespace JuiAI.ControlCenter;

public sealed partial class MainWindow
{
    private WebView2? avatarView;
    private CancellationTokenSource? avatarSession;
    private (string Text, string? RunId, string Workspace)? avatarReply;
    private const string AvatarHost = "avatar.jui.invalid";

    private void LeaveAvatarPage()
    {
        avatarSession?.Cancel();
        avatarSession?.Dispose();
        avatarSession = null;
        avatarView?.Close();
        avatarView = null;
    }

    private async Task ReadWithAvatar(string text, string? runId)
    {
        if (string.IsNullOrWhiteSpace(text)) return;
        StopSpeech();
        var workspace = currentConversation?["workspace_id"]?.ToString() ?? vm.WorkspaceId;
        avatarReply = (text, runId, workspace);
        try { await ShowPage("avatar"); }
        finally { avatarReply = null; }
    }

    private static async Task<byte[]> WindowsVoice(string text, CancellationToken token)
    {
        using var synth = new Windows.Media.SpeechSynthesis.SpeechSynthesizer();
        var language = text.Any(c => c >= '\u3400' && c <= '\u9fff') ? "zh" : "en";
        var voice = Windows.Media.SpeechSynthesis.SpeechSynthesizer.AllVoices
            .FirstOrDefault(v => v.Language.StartsWith(language, StringComparison.OrdinalIgnoreCase));
        if (voice != null) synth.Voice = voice;
        using var sound = await synth.SynthesizeTextToStreamAsync(text).AsTask(token);
        using var stream = sound.AsStreamForRead();
        using var output = new MemoryStream();
        await stream.CopyToAsync(output, token);
        return output.ToArray();
    }

    private static byte[] SpeechClip(byte[] raw)
    {
        var samples = AudioService.NormalizeWav(raw);
        if (AudioService.DescribeWav(samples).Duration.TotalSeconds >= 1) return samples;
        // Pad a short greeting to the minimum duration supported by StreamTalk.
        using var input = new NAudio.Wave.WaveFileReader(new MemoryStream(samples));
        using var output = new MemoryStream();
        using (var writer = new NAudio.Wave.WaveFileWriter(output, input.WaveFormat))
        {
            var pcm = new byte[32000];
            input.ReadExactly(pcm, 0, (int)input.Length);
            writer.Write(pcm, 0, pcm.Length);
        }
        return output.ToArray();
    }

    private async Task AvatarPage(bool pocora = false)
    {
        string root = Path.Combine(vm.Client.Root, "Characters");
        if (pocora) root = Path.Combine(root, "PoCoRA", "web");
        string document = pocora ? "index.html" : "Stage/index.html";
        string host = pocora ? "pocora.jui.invalid" : AvatarHost;
        if (!File.Exists(Path.Combine(root, document)))
            throw new InvalidOperationException(Locale.Text("The local avatar stage is missing."));
        var view = avatarView = new WebView2();
        AutomationProperties.SetAutomationId(view, pocora ? "PocoraStage" : "AvatarStage");
        avatarSession = CancellationTokenSource.CreateLinkedTokenSource(lifetime.Token);
        var token = avatarSession.Token;
        byte[]? wav = null;
        var reply = avatarReply;
        var excerpt = reply?.Text.Length > 120;
        var initialText = reply?.Text;
        if (initialText != null && excerpt)
            initialText = initialText[..(char.IsHighSurrogate(initialText[119]) ? 119 : 120)];
        CancellationTokenSource? pending = null;
        pageHost.Children.Add(view);
        await view.EnsureCoreWebView2Async();
        if (token.IsCancellationRequested) return;
        var core = view.CoreWebView2;
        string url = $"https://{host}/{document}?lang={Locale.Language}";
        if (Environment.GetCommandLineArgs().Contains("--ui-smoke"))
        {
            url += "&test=1";
            core.IsMuted = true;
        }
        core.SetVirtualHostNameToFolderMapping(host, root, CoreWebView2HostResourceAccessKind.Deny);
        core.Settings.AreDevToolsEnabled = false;
        core.Settings.AreDefaultContextMenusEnabled = false;
        core.Settings.AreHostObjectsAllowed = false;
        core.Settings.IsStatusBarEnabled = false;
        core.NavigationStarting += (_, e) => e.Cancel = e.Uri != url;
        core.NewWindowRequested += (_, e) => e.Handled = true;
        core.PermissionRequested += (_, e) => e.State = CoreWebView2PermissionState.Deny;
        core.DownloadStarting += (_, e) => e.Cancel = true;
        if (pocora)
        {
            core.Settings.IsWebMessageEnabled = false;
            core.NavigationCompleted += (sender, args) =>
            {
                if (args.IsSuccess && !token.IsCancellationRequested)
                    _ = MonitorPocoraGpu(core, token);
            };
            core.Navigate(url);
            return;
        }
        void Send(object message)
        {
            if (!token.IsCancellationRequested && avatarView == view)
                core.PostWebMessageAsJson(JsonSerializer.Serialize(message));
        }
        // Only these operations cross the WebView boundary. The desktop token,
        // file path, command line and service URL are never shared with the page.
        async Task Handle(JsonNode message)
        {
            if (token.IsCancellationRequested) return;
            var action = message["action"]?.ToString();
            if (action == "cancel") { pending?.Cancel(); return; }
            if (pending != null) return;
            using var job = CancellationTokenSource.CreateLinkedTokenSource(token);
            pending = job;
            try
            {
                if (action == "ready")
                {
                    var models = await vm.Client.AvatarStatus(job.Token);
                    Send(new { type = "status", models, reply = initialText, excerpt });
                    initialText = null;
                }
                else if (action is "windows" or "terminal")
                {
                    var text = message["text"]?.ToString()?.Trim();
                    if (string.IsNullOrWhiteSpace(text) || text.Length > 120)
                        throw new InvalidOperationException(Locale.Text("Enter 1 to 120 characters."));
                    var raw = action == "windows"
                        ? await WindowsVoice(text, job.Token)
                        : await vm.Client.Speak(new {
                            text, workspace_id = reply?.Workspace ?? vm.WorkspaceId,
                            source_run_id = reply?.RunId, local_only = true
                        }, job.Token);
                    job.Token.ThrowIfCancellationRequested();
                    wav = SpeechClip(raw);
                    Send(new { type = "speech", engine = action, excerpt = excerpt && reply?.Text.StartsWith(text) == true,
                        audio = Convert.ToBase64String(wav) });
                }
                else if (action == "sample")
                {
                    var greeting = await File.ReadAllBytesAsync(Path.Combine(root, "Lin06", "voice.wav"), job.Token);
                    wav = SpeechClip(greeting);
                    Send(new { type = "audio", name = "Lin 06", audio = Convert.ToBase64String(wav) });
                }
                else if (action == "choose")
                {
                    var picker = new FileOpenPicker();
                    foreach (var extension in new[] { ".wav", ".mp3", ".flac", ".m4a" })
                        picker.FileTypeFilter.Add(extension);
                    InitializeWithWindow.Initialize(picker, WindowNative.GetWindowHandle(this));
                    var file = await picker.PickSingleFileAsync();
                    if (file == null) { Send(new { type = "cancelled" }); return; }
                    var samples = await Task.Run(() => AudioService.LoadRecording(file.Path), job.Token);
                    job.Token.ThrowIfCancellationRequested();
                    wav = samples;
                    Send(new { type = "audio", name = file.Name, audio = Convert.ToBase64String(wav) });
                }
                else if (action == "generate")
                {
                    string mode = message["mode"]?.ToString() ?? "";
                    var result = await vm.Client.AnimateAvatar(new {
                        mode, prompt = mode == "ardy" ? message["prompt"]?.ToString() : null,
                        seed = message["seed"]?.GetValue<int>() ?? 42,
                        seconds = message["seconds"]?.GetValue<int>() ?? 4,
                        audio = mode == "ardy" || wav == null ? null : Convert.ToBase64String(wav)
                    }, job.Token);
                    job.Token.ThrowIfCancellationRequested();
                    Send(new { type = "result", mode, result });
                }
            }
            catch (OperationCanceledException) when (job.IsCancellationRequested)
            { Send(new { type = "cancelled" }); }
            catch (Exception ex) { Send(new { type = "error", message = Locale.Text(ex.Message) }); }
            finally { pending = null; }
        }
        core.WebMessageReceived += (_, e) =>
        {
            if (token.IsCancellationRequested || e.Source != url || e.WebMessageAsJson.Length > 4096) return;
            if (JsonNode.Parse(e.WebMessageAsJson) is JsonObject data) Run(() => Handle(data));
        };
        core.Navigate(url);
    }

    private async Task MonitorPocoraGpu(CoreWebView2 core, CancellationToken token)
    {
        bool? previous = null;
        while (!token.IsCancellationRequested)
        {
            try
            {
                var state = await vm.Client.Get(StudioApi + "gpu", 5);
                if (token.IsCancellationRequested) return;
                bool pause = state["game_priority"]?.GetValue<bool>() == true ||
                    state["exclusive"]?.GetValue<bool>() == true ||
                    (state["total"]?.GetValue<int>() > 0 && state["pressure"]?.GetValue<bool>() == true);
                if (pause != previous)
                {
                    await core.ExecuteScriptAsync(pause ? "document.body.dataset.gpu='busy'" : "delete document.body.dataset.gpu");
                    previous = pause;
                }
            }
            catch (Exception) when (token.IsCancellationRequested) { return; }
            catch (Exception) { previous = null; } // A transient timeout must not leave preview paused forever.
            try { await Task.Delay(2500, token); }
            catch (OperationCanceledException) { return; }
        }
    }

    private async Task PocoraSmoke()
    {
        var directory = Directory.CreateDirectory(Path.Combine(vm.Client.Root, "12_Logs", "ControlCenter-QA")).FullName;
        try
        {
            var core = avatarView!.CoreWebView2;
            for (int i = 0; i < 150; ++i)
            {
                if (await core.ExecuteScriptAsync("document.body?.dataset.ready") == "\"yes\"") break;
                await Task.Delay(100);
            }
            await Task.Delay(1100);
            using var image = File.Create(Path.Combine(directory, "pocora-native.png"));
            await core.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png, image.AsRandomAccessStream());
        }
        finally { await CloseRequested(); }
    }

    private async Task AvatarUiSmoke()
    {
        string directory = Directory.CreateDirectory(Path.Combine(vm.Client.Root, "12_Logs", "ControlCenter-QA", Locale.Language)).FullName;
        var core = avatarView!.CoreWebView2;
        core.IsMuted = true;
        var report = new JsonObject();
        try
        {
            for (int i = 0; i < 400; ++i)
            {
                var state = await core.ExecuteScriptAsync("document.body?.dataset.ready || ''");
                if (state == "\"yes\"") break;
                await Task.Delay(100);
            }
            report["ready"] = JsonNode.Parse(await core.ExecuteScriptAsync("document.body.dataset.ready"));
            report["status"] = JsonNode.Parse(await core.ExecuteScriptAsync("document.querySelector('#status')?.textContent"));
            report["models"] = JsonNode.Parse(await core.ExecuteScriptAsync("document.querySelectorAll('[data-available=true]').length"));
            if (report["ready"]?.ToString() != "yes") throw new InvalidOperationException("No 3D scene");
            await Task.Delay(400);
            async Task Capture(string name)
            {
                await Task.Delay(200);
                using var image = File.Create(Path.Combine(directory, $"avatar-{name}.png"));
                await core.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png, image.AsRandomAccessStream());
            }
            async Task WaitFor(string condition, int ticks = 250)
            {
                for (int i = 0; i < ticks; i++)
                {
                    if (await core.ExecuteScriptAsync(condition) == "true") return;
                    await Task.Delay(100);
                }
                throw new InvalidOperationException("Stage timeout: " + condition);
            }
            await Capture("stage");
            report["character"] = JsonNode.Parse(await core.ExecuteScriptAsync("""
                ({name:$('characters').textContent.trim(), clips:Object.keys(lin.clips),
                  bones:Object.keys(lin.rig.bones).length, helpers:lin.helpers.length,
                  hair:!!lin.actor.getObjectByName('Fine strands'), webgl:render.getContext().getError()})
                """));
            await core.ExecuteScriptAsync("$('library').querySelector('[value=Wave]').click()");
            await WaitFor("quick==='Wave' && elapsed>.2");
            await core.ExecuteScriptAsync("pause(); elapsed=1.7; updateTime()");
            await Capture("wave");
            await core.ExecuteScriptAsync("elapsed=amount-.08; play()");
            await WaitFor("finished && !settle && lens==='half'");
            report["afterWave"] = JsonNode.Parse(await core.ExecuteScriptAsync("""
                ({idle:idleTime, lens, paused:!playing, replay:track===lin.clips.Wave})
                """));
            foreach (var name in new[] { "Smile", "Happy", "Curious", "Shy", "Listen" })
            {
                await core.ExecuteScriptAsync($"$('library').querySelector('[value={name}]').click()");
                await WaitFor($"quick==='{name}' && elapsed>.1 && playing");
            }
            await core.ExecuteScriptAsync("$('greet').click()");
            await WaitFor("quick==='Speak' && demo.currentTime>.3 && elapsed>.2");
            report["greetingSyncDelta"] = JsonNode.Parse(await core.ExecuteScriptAsync("Math.abs(elapsed-demo.currentTime)"));
            await core.ExecuteScriptAsync("clearTrack(); camera('half')");
            if (await core.ExecuteScriptAsync("models.ardy") == "true")
            {
                await core.ExecuteScriptAsync("$('generate').click()");
                await WaitFor("!running");
                report["motion"] = JsonNode.Parse(await core.ExecuteScriptAsync("({frames:result?.ardy?.positions.length, message:$('status').textContent})"));
                await core.ExecuteScriptAsync("pause(); elapsed=1; updateTime()");
                await Capture("ardy");
            }
            if (await core.ExecuteScriptAsync("models.face || models.gesture") == "true")
            {
                await core.ExecuteScriptAsync("$('tabs').children[1].click(); $('sample').click()");
                await WaitFor("sound!==null && !picking");
                await core.ExecuteScriptAsync("sound.muted=true; $('useGesture').checked=models.gesture; update(); $('generate').click()");
                await WaitFor("!running", 3100);
                report["voice"] = JsonNode.Parse(await core.ExecuteScriptAsync("({face:result?.face?.frames.length, gestures:result?.gesture?.poses.length, message:$('status').textContent})"));
                await WaitFor("!!track && sound.currentTime>.3 && elapsed>.2", 50);
                report["syncDelta"] = JsonNode.Parse(await core.ExecuteScriptAsync("Math.abs(elapsed-sound.currentTime)"));
                await core.ExecuteScriptAsync("pause(); elapsed=1.5; updateTime(); camera('half')");
                await Capture("speech");
                await core.ExecuteScriptAsync("camera('face')");
                await Capture("face");
                if (await core.ExecuteScriptAsync("models.face") == "true")
                {
                    await core.ExecuteScriptAsync("clearTrack(); $('useGesture').checked=false; update(); $('windows').click()");
                    await WaitFor("!running && !picking && (track !== null || $('status').classList.contains('error'))", 1200);
                    report["windowsVoice"] = JsonNode.Parse(await core.ExecuteScriptAsync("({frames:result?.face?.frames.length, seconds:sound?.duration, message:$('status').textContent})"));
                    await WaitFor("!!track && elapsed>.25", 50);
                    await core.ExecuteScriptAsync("pause(); elapsed=Math.min(1,amount*.5); updateTime(); camera('face')");
                    report["motionCheck"] = JsonNode.Parse(await core.ExecuteScriptAsync("""
                        (() => {
                          const mesh=lin.primary, jaw=mesh.morphTargetDictionary.jawOpen;
                          const helper=lin.helpers.find(h=>h.region.tag==='JawAssist');
                          let maxOffset=0;
                          const samples=result.face.frames.map((_,i)=>{
                            const t=i/result.face.fps;
                            lin.rig.reset(); lin.clips.Idle.apply(t); track.apply(t);
                            lin.finish(performance.now(),0,1,1);
                            maxOffset=Math.max(maxOffset,helper.bone.position.distanceTo(helper.rest));
                            return mesh.morphTargetInfluences[jaw];
                          });
                          return {channels:Object.keys(mesh.morphTargetDictionary).length, jawRange:Math.max(...samples)-Math.min(...samples),
                                  maxJawAssistMM:maxOffset*1000, webgl:render.getContext().getError()};
                        })()
                        """));
                    await Capture("windows");
                    // Follow the same route as the person button under an assistant reply.
                    const string sampleReply = "你好，我是林。这次由我来朗读你的对话回复。";
                    await ReadWithAvatar(sampleReply, null);
                    core = avatarView!.CoreWebView2;
                    await WaitFor("document.body?.dataset.ready==='yes' && activeMode==='face' && elapsed>.25 && playing", 900);
                    report["chatReply"] = JsonNode.Parse(await core.ExecuteScriptAsync("""
                        ({text:$('script').value, frames:result.face.frames.length, syncDelta:Math.abs(elapsed-sound.currentTime),
                          seconds:sound.duration, webgl:render.getContext().getError()})
                        """));
                    if (report["chatReply"]?["text"]?.ToString() != sampleReply)
                        throw new InvalidOperationException("3D reply handoff failed.");
                    await Capture("reply");
                    await WaitFor("finished && !settle && !playing && sound.ended", 130);
                    report["afterSpeech"] = JsonNode.Parse(await core.ExecuteScriptAsync("""
                        ({idle:idleTime, jaw:lin.primary.morphTargetInfluences[lin.primary.morphTargetDictionary.jawOpen],
                          webgl:render.getContext().getError()})
                        """));
                }
            }
        }
        catch (Exception error) { report["error"] = error.Message; }
        await File.WriteAllTextAsync(Path.Combine(directory, "avatar-smoke.json"), report.ToJsonString());
        await CloseRequested();
    }
}
