using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Automation.Peers;
using Microsoft.UI.Xaml.Automation.Provider;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Input;
using Microsoft.UI.Xaml.Media;
using Microsoft.UI.Xaml.Media.Imaging;
using Windows.Graphics.Imaging;
using Windows.Storage.Streams;
using System.Runtime.InteropServices.WindowsRuntime;
using System.Text.Json;
using System.Text.Json.Nodes;
using NAudio.Wave;

namespace JuiAI.ControlCenter;

public sealed partial class MainWindow
{
    private static FrameworkElement? Find(DependencyObject parent, string id)
    {
        for (int i = 0; i < VisualTreeHelper.GetChildrenCount(parent); i++)
        {
            var child = VisualTreeHelper.GetChild(parent, i);
            if (child is FrameworkElement e && AutomationProperties.GetAutomationId(e) == id) return e;
            if (Find(child, id) is { } nested) return nested;
        }
        return null;
    }

    private async Task ResourcesUiSmoke()
    {
        var directory = Directory.CreateDirectory(Path.Combine(vm.Client.Root, "12_Logs", "ControlCenter-QA"));
        try
        {
            for (int i = 0; i < 80 && !resourceSampleReady; ++i) await Task.Delay(100);
            bool preloaded = false, released = false;
            var groups = new List<string>();
            bool opened = false;
            bool queueChecked = false;
            if (Environment.GetCommandLineArgs().Contains("--queue-smoke")
                && Find(pageHost, "GpuActivityPanel") is StackPanel activity)
            {
                // Exercise the real renderer without issuing stop or model requests.
                activity.Children.Clear();
                var render = GpuActivity(activity, new() {
                    ["captions"] = Locale.Text("System captions"), ["video"] = "Kandinsky Video SR"
                }, (_, _) => Task.CompletedTask);
                var sample = JsonNode.Parse("""
                    {"active":[{"id":"ccf392","key":"bonsai","seconds":28,"wait_seconds":3,"peak_mib":8160.5,"cancellable":true}],
                     "waiting":[{"id":"ad0342","key":"captions","seconds":6,"wait_seconds":6,"reason":"exclusive","realtime":true,"cancellable":true},
                                {"id":"038cc3","key":"video","seconds":12,"wait_seconds":12,"reason":"memory"}],
                     "recent":[{"id":"ab832d","key":"muse15","outcome":"released","seconds":42,"wait_seconds":7,"peak_mib":12640.0},
                               {"id":"422032","key":"video","outcome":"cancelled","admitted":false,"wait_seconds":12,"seconds":12}]}
                    """)!;
                render(sample);
                await Task.Delay(150);
                var first = Find(activity, "StopGpu-ccf392");
                render(sample);
                if (Find(activity, "GpuRecent") is Expander history)
                    history.IsExpanded = true;
                await Task.Delay(250);
                queueChecked = first is Button { ActualWidth: > 0 } && first == Find(activity, "StopGpu-ccf392")
                    && Find(activity, "StopGpu-ad0342") is Button { Visibility: Visibility.Visible }
                    && Find(activity, "StopGpu-038cc3") is Button { Visibility: Visibility.Collapsed };
                foreach (var width in new[] { 960, 1520 })
                {
                    AppWindow.Resize(new Windows.Graphics.SizeInt32(width, 1040));
                    await Task.Delay(550);
                    await Snapshot(Path.Combine(directory.FullName, $"resources-queue-{width}.png"));
                }
                sample["active"]!.AsArray().Clear();
                render(sample);
                queueChecked &= Find(activity, "StopGpu-ccf392") == null;
                await ShowPage("resources");
                for (int i = 0; i < 80 && !resourceSampleReady; ++i) await Task.Delay(100);
            }
            foreach (var width in new[] { 960, 1520 })
            {
                AppWindow.Resize(new Windows.Graphics.SizeInt32(width, 960));
                await Task.Delay(650);
                await Snapshot(Path.Combine(directory.FullName, $"resources-{width}.png"));
            }
            if (Environment.GetCommandLineArgs().Contains("--resource-groups")
                && Find(pageHost, "ResourceGroup") is ComboBox picker)
            {
                foreach (var (key, sample) in new[] { ("voice", "firered"), ("tools", "streamtalk"), ("media", "image") })
                {
                    picker.SelectedItem = picker.Items.OfType<ViewModels.Choice>().Single(x => x.Id == key);
                    await Task.Delay(400);
                    if (Find(pageHost, "Workload-" + sample) is ToggleSwitch { ActualWidth: > 0 })
                        groups.Add(key);
                    await Snapshot(Path.Combine(directory.FullName, $"resources-{key}.png"));
                }
                if (Find(pageHost, "OpenWorkload-image") is Button { IsEnabled: true } jump)
                {
                    ((IInvokeProvider)new ButtonAutomationPeer(jump)).Invoke();
                    for (int i = 0; i < 80 && Find(pageHost, "StudioTool") == null; ++i) await Task.Delay(100);
                    opened = Find(pageHost, "StudioTool") is ComboBox tool && Selected(tool) == "image";
                }
            }
            if (Environment.GetCommandLineArgs().Contains("--resource-live") && vm.Client.OwnsBackend
                && Find(pageHost, "Preload-bonsai") is Button { IsEnabled: true } start
                && Find(pageHost, "Release-bonsai") is Button stop
                && Find(pageHost, "ResourceState-bonsai") is TextBlock state && state.Text == Locale.Text("Not loaded"))
            {
                ((IInvokeProvider)new ButtonAutomationPeer(start)).Invoke();
                for (int i = 0; i < 260 && !stop.IsEnabled; ++i) await Task.Delay(150);
                if (stop.IsEnabled && state.Text == Locale.Text("Kept warm"))
                {
                    preloaded = true;
                    await Task.Delay(350);
                    await Snapshot(Path.Combine(directory.FullName, "resources-warm.png"));
                    ((IInvokeProvider)new ButtonAutomationPeer(stop)).Invoke();
                    for (int i = 0; i < 100 && state.Text != Locale.Text("Sleeping"); ++i) await Task.Delay(200);
                    released = state.Text == Locale.Text("Sleeping");
                }
            }
            await File.WriteAllTextAsync(Path.Combine(directory.FullName, "resources-smoke.json"),
                JsonSerializer.Serialize(new { resourceSampleReady, preloaded, released, groups, opened, queueChecked }));
        }
        finally { await CloseRequested(); }
    }

    private async Task RoutingUiSmoke()
    {
        try
        {
            var directory = Directory.CreateDirectory(Path.Combine(vm.Client.Root, "12_Logs", "ControlCenter-QA"));
            var picker = mode!;
            var original = picker.SelectedItem;
            var search = useSearch!.IsChecked;
            var model = Selected(chatModel!);
            picker.SelectedItem = picker.Items.OfType<ViewModels.Choice>().Single(item => item.Id == "smart");
            await Task.Delay(150);
            bool switched = Selected(picker) == "smart" && picker.ActualWidth > 0
                && useSearch.Content?.ToString() == Locale.Text("Search as needed");
            picker.SelectedItem = original;
            bool restored = Selected(picker) == "auto" && useSearch.Content?.ToString() == Locale.Text("Search the web");
            bool preserved = useSearch.IsChecked == search && Selected(chatModel!) == model;
            bool preheat = preheatButton is { ActualWidth: > 0, ActualHeight: > 0 }
                && preheatButton.IsEnabled == (!GamePriority && ChatModelId() is "bonsai" or "muse15" or "qwen38");
            if (Environment.GetCommandLineArgs().Contains("--recognition-smoke"))
            {
                voiceTab = 1;
                await ShowPage("voice");
                AppWindow.Resize(new Windows.Graphics.SizeInt32(1120, 980));
                await Task.Delay(700);
                var recognition = Find(pageHost, "RecognitionMode") as ComboBox;
                var tabs = Find(pageHost, "VoiceTabs") as Pivot;
                if (recognition == null || tabs == null) throw new InvalidOperationException("Missing voice controls");
                var originalMode = Selected(recognition);
                var options = recognition.Items.OfType<ViewModels.Choice>().Select(o => o.Id).ToArray();
                recognition.SelectedIndex = 1;
                await Task.Delay(250);
                await Snapshot(Path.Combine(directory.FullName, "recognition-routing.png"));
                recognition.SelectedIndex = Array.IndexOf(options, originalMode);
                tabs.SelectedIndex = 2;
                await Task.Delay(650);
                await Snapshot(Path.Combine(directory.FullName, "recognition-history.png"));
                await File.WriteAllTextAsync(Path.Combine(directory.FullName, "recognition.json"),
                    JsonSerializer.Serialize(new { originalMode, options, tabs = tabs.Items.Count }));
            }
            bool fireCheck = Environment.GetCommandLineArgs().Contains("--firered-preheat-smoke");
            bool speechCheck = fireCheck || Environment.GetCommandLineArgs().Contains("--cohere-preheat-smoke");
            if ((speechCheck || Environment.GetCommandLineArgs().Contains("--cpu-preheat-smoke")) && vm.Client.OwnsBackend)
            {
                AppWindow.Resize(new Windows.Graphics.SizeInt32(1320, 960));
                var prefix = fireCheck ? "firered-preheat" : speechCheck ? "cohere-preheat" : "cpu-preheat";
                if (speechCheck) PrepareRecognition(fireCheck ? "firered" : "cohere2");
                else
                {
                    var draft = input!.Text;
                    input.Focus(FocusState.Programmatic);
                    input.Text = "Compare two approaches to sorting a list in Python.";
                    await Task.Delay(1200);
                    input.Text = draft;
                }
                await ShowPage("settings");
                await Task.Delay(450);
                var toggle = Find(pageHost, fireCheck ? "PreheatFireRed" : speechCheck ? "PreheatCohere" : "PreheatSpecialists") as ToggleSwitch;
                bool available = toggle is { IsEnabled: true, IsOn: true, ActualWidth: > 0 };
                await Snapshot(Path.Combine(directory.FullName, prefix + "-settings.png"));
                await ShowPage("resources");
                var marker = Locale.Text(fireCheck ? "FireRed · CPU runtime ready" : speechCheck ? "Cohere · CPU ready" : "Jina / Nemotron · CPU ready");
                bool ready = false;
                for (int i = 0; i < 40 && !ready; i++)
                {
                    await Task.Delay(500);
                    ready = Find(pageHost, "ResourceMemoryDetails") is TextBlock hint && hint.Text.Contains(marker);
                }
                await Snapshot(Path.Combine(directory.FullName, prefix + "-status.png"));
                await File.WriteAllTextAsync(Path.Combine(directory.FullName, prefix + ".json"),
                    JsonSerializer.Serialize(new { available, ready }));
            }
            if (Environment.GetCommandLineArgs().Contains("--progress-smoke"))
            {
                var sample = JsonNode.Parse("""
                    {"status":"running","elapsed_ms":12340,"used_mib":10600,"steps":[
                      {"agent":"jui","stage":"Web search","model":"","status":"completed","ms":982},
                      {"agent":"jui","stage":"Source reranking","model":"Jina Reranker 3.5","status":"Cache hit","ms":12},
                      {"agent":"jui","stage":"Task classification","model":"Nemotron 3.5 Decision","status":"completed","ms":9433},
                      {"agent":"jui","stage":"reply","model":"Bonsai 2.5 27B PTQ1_0","status":"Loading model","ms":1913}]}
                    """);
                DrawProgress(sample);
                foreach (var width in new[] { 960, 1680 })
                {
                    AppWindow.Resize(new Windows.Graphics.SizeInt32(width, 940));
                    await Task.Delay(550);
                    if (performancePicker is not { ActualWidth: > 0, Items.Count: 3 }
                        || compactStatus is not { ActualHeight: > 0 }
                        || stageList?.Children.Count != 4) throw new InvalidOperationException("Chat progress not rendered");
                    await Snapshot(Path.Combine(directory.FullName, $"routing-fixture-{width}.png"));
                }
                DrawProgress(null);
            }
            await File.WriteAllTextAsync(Path.Combine(directory.FullName, "smart-routing.json"),
                JsonSerializer.Serialize(new { switched, restored, preserved, preheat }));
        }
        finally { await CloseRequested(); }
    }

    private async Task StudioUiSmoke()
    {
        var directory = Directory.CreateDirectory(Path.Combine(vm.Client.Root,"12_Logs","ControlCenter-QA",Locale.Language)).FullName;
        await Task.Delay(600);
        if (StudioPending(studioJob)) return;
        if (Environment.GetCommandLineArgs().Contains("--image-tools-smoke"))
        {
            var receipt = Path.Combine(directory,"image-tools.json");
            var checks = new Dictionary<string,string>();
            try
            {
                var fixtures = Path.Combine(vm.Client.Root,"12_Logs","ModelCenter-QA");
                async Task SelectItem(string id,string value)
                {
                    if(Find(pageHost,id) is not ComboBox combo) throw new InvalidOperationException("Missing: "+id);
                    combo.SelectedItem = combo.Items.OfType<ViewModels.Choice>().Single(c=>c.Id==value);
                    await Task.Delay(350);
                }
                async Task RunSample(string name)
                {
                    await Task.Delay(300);
                    var lastId=studioJob?["id"]?.ToString();
                    if(Find(pageHost,"StudioRun") is not Button { IsEnabled:true } start)
                        throw new InvalidOperationException("Start unavailable: "+name);
                    ((IInvokeProvider)new ButtonAutomationPeer(start)).Invoke();
                    for(int i=0;i<300 && (studioJob==null || studioJob["id"]?.ToString()==lastId || StudioPending(studioJob));i++) await Task.Delay(400);
                    await Task.Delay(450);
                    if(studioJob?["status"]?.ToString()!="completed" || studioJob["id"]?.ToString()==lastId)
                        throw new InvalidOperationException(studioJob?["error"]?.ToString() ?? "No output");
                    checks[name]=studioJob["result"]!.ToString();
                    await Snapshot(Path.Combine(directory,name+".png"));
                }
                await SelectItem("StudioTool","translate12");
                await SelectItem("StudioMode","ocr-text");
                if(Find(pageHost,"StudioOcrChoose") is not Button) throw new InvalidOperationException("Missing local OCR");
                foreach (var (name,lang) in new[]{("qa0","eng"),("qa1","eng"),("qa2","eng"),("ocr-zh","cmn")}) {
                    var file=await Windows.Storage.StorageFile.GetFileFromPathAsync(Path.Combine(fixtures,name+".png"));
                    checks[name]=await ReadStudioText(file,lang);
                }
                var text=(TextBox)Find(pageHost,"StudioText")!;
                text.Text=checks["qa1"]+"!";
                await RunSample("translated-image");
                await SelectItem("StudioSource","cmn");
                ((TextBox)Find(pageHost,"StudioText")!).Text=checks["ocr-zh"];
                await RunSample("translated-chinese");
                await SelectItem("StudioTool","web4");
                studioInput=Path.Combine(fixtures,"test.png");
                renderStudio?.Invoke();
                await Task.Delay(350);
                ((TextBox)Find(pageHost,"StudioText")!).Text="Click the Start search button.";
                await RunSample("web-target");
                if(Find(pageHost,"WebTargetPreview") is not Image) throw new InvalidOperationException("Missing target preview");
            }
            catch (Exception error) { checks["error"]=error.ToString(); }
            await File.WriteAllTextAsync(receipt,JsonSerializer.Serialize(checks));
            DispatcherQueue.TryEnqueue(() => Close());
            return;
        }
        if (Environment.GetCommandLineArgs().Contains("--deformer-smoke"))
        {
            var receipt = Path.Combine(directory, "deformer-ui.json");
            try
            {
                var fixtures = Path.Combine(vm.Client.Root, "12_Logs", "ControlCenter-QA", "deformer");
                separationInputs = [Path.Combine(fixtures, "short.m4a")];
                separationOutput = fixtures;
                await ShowPage("music-separation");
                await Task.Delay(500);
                if (Find(pageHost, "DeformerStart") is not Button { IsEnabled: true } start)
                    throw new InvalidOperationException("DeFormer start unavailable");
                await Snapshot(Path.Combine(directory, "deformer.png"));
                ((IInvokeProvider)new ButtonAutomationPeer(start)).Invoke();
                for (int i = 0; i < 180 && (SeparationJob == null || StudioPending(SeparationJob)); i++)
                    await Task.Delay(500);
                await Task.Delay(500);
                if (SeparationJob?["status"]?.ToString() != "completed" ||
                    SeparationJob["files"]?.AsArray().Count != 2 ||
                    Find(pageHost, "DeformerMidi-vocals") is not Button midi)
                    throw new InvalidOperationException(SeparationJob?.ToJsonString() ?? "No output");
                await Snapshot(Path.Combine(directory, "deformer-result.png"));
                ((IInvokeProvider)new ButtonAutomationPeer(midi)).Invoke();
                await Task.Delay(500);
                if (page != "midi-process" || Path.GetFileName(midiInput) != "vocals.wav" || !File.Exists(midiInput))
                    throw new InvalidOperationException("MIDI handoff failed");
                await File.WriteAllTextAsync(receipt, SeparationJob.ToJsonString());
            }
            catch (Exception error) { await File.WriteAllTextAsync(receipt, JsonSerializer.Serialize(new { error = error.Message })); }
            DispatcherQueue.TryEnqueue(() => Close());
            return;
        }
        if (Environment.GetCommandLineArgs().Contains("--freefall-smoke"))
        {
            var receipt = Path.Combine(directory, "freefall-ui.json");
            try
            {
                await ShowPage("chat");
                await Task.Delay(350);
                if (Find(pageHost, "ChatApiModel") is not Button { IsEnabled: true })
                    throw new InvalidOperationException("API model selector missing");
                await ShowPage("models");
                await Task.Delay(450);
                if (Find(pageHost, "OpenAIKey") is not Button { IsEnabled: true })
                    throw new InvalidOperationException("OpenAI credential entry missing");
                await ShowPage("agents");
                await Task.Delay(400);
                var open = (Button)Find(pageHost, "OpenFreefall")!;
                ((IInvokeProvider)new ButtonAutomationPeer(open)).Invoke();
                for (int i = 0; i < 100 && Find(pageHost, "StudioMode") == null; i++) await Task.Delay(100);
                if (studioTool != "freefall" || studioMode != "preview-window" ||
                    Find(pageHost, "StudioRun") is not Button { IsEnabled: false })
                    throw new InvalidOperationException("Freefall entry or initial state failed");
                var modelPicker = (ComboBox)Find(pageHost, "FreefallModel")!;
                if (modelPicker.Items.OfType<ViewModels.Choice>().Any(m => m.Id is not ("bonsai" or "gemma")))
                    throw new InvalidOperationException("Unexpected Freefall model");
                if (modelPicker.Items.Count > 1)
                {
                    modelPicker.SelectedIndex = 1;
                    await Task.Delay(300);
                    if (guideModel != "bonsai") throw new InvalidOperationException("Model did not change");
                    ((ComboBox)Find(pageHost, "FreefallModel")!).SelectedIndex = 0;
                }
                await Task.Delay(350);
                var sample = Path.Combine(directory, "freefall.png");
                await Snapshot(sample);
                var modes = (ComboBox)Find(pageHost, "StudioMode")!;
                modes.SelectedItem = modes.Items.OfType<ViewModels.Choice>().Single(c => c.Id == "preview-image");
                studioInput = sample;
                renderStudio?.Invoke();
                await Task.Delay(300);
                ((TextBox)Find(pageHost, "StudioText")!).Text = Locale.Language == "zh-CN"
                    ? "如何选择要分析的窗口？请用中文回答。" : "How can I select a window to analyze?";
                var analyze = (Button)Find(pageHost, "StudioRun")!;
                for (int i = 0; !analyze.IsEnabled && i < 30; i++) await Task.Delay(50);
                if (!analyze.IsEnabled || studioMode != "preview-image") throw new InvalidOperationException("Image mode unavailable");
                ((IInvokeProvider)new ButtonAutomationPeer(analyze)).Invoke();
                for (int i = 0; i < 360 && (studioJob == null || StudioPending(studioJob)); i++) await Task.Delay(500);
                await Task.Delay(450);
                if (studioJob?["status"]?.ToString() != "completed" || Find(pageHost, "FreefallGuide") is not TextBlock)
                    throw new InvalidOperationException(studioJob?["error"]?.ToString() ?? "Freefall guide unavailable");
                await Snapshot(Path.Combine(directory, "freefall-guide.png"));
                await File.WriteAllTextAsync(receipt, studioJob.ToJsonString());
            }
            catch (Exception error) { await File.WriteAllTextAsync(receipt, JsonSerializer.Serialize(new { error = error.Message })); }
            DispatcherQueue.TryEnqueue(() => Close());
            return;
        }
        if (Environment.GetCommandLineArgs().Contains("--atd-smoke"))
        {
            var receipt = Path.Combine(directory,"atd-ui.json");
            try
            {
                var picker = (ComboBox)Find(pageHost,"StudioTool")!;
                picker.SelectedItem = picker.Items.OfType<ViewModels.Choice>().Single(c => c.Id=="atd");
                await Task.Delay(350);
                var sample = (Button)Find(pageHost,"TurnSample")!;
                ((IInvokeProvider)new ButtonAutomationPeer(sample)).Invoke();
                await Task.Delay(300);
                var detect = (Button)Find(pageHost,"StudioRun")!;
                if (!detect.IsEnabled || studioMode!="turn-audio") throw new InvalidOperationException("ATD sample not ready");
                ((IInvokeProvider)new ButtonAutomationPeer(detect)).Invoke();
                for (int i=0;i<300 && (studioJob==null || StudioPending(studioJob));i++) await Task.Delay(500);
                await Task.Delay(500);
                if (studioJob?["status"]?.ToString()!="completed" || Find(pageHost,"TurnTimeline") is not TextBlock)
                    throw new InvalidOperationException(studioJob?["error"]?.ToString() ?? "ATD timeline missing");
                await Snapshot(Path.Combine(directory,"atd-timeline.png"));
                var done = studioJob.DeepClone();
                var modes = (ComboBox)Find(pageHost,"StudioMode")!;
                modes.SelectedItem = modes.Items.OfType<ViewModels.Choice>().Single(c => c.Id=="turn-live");
                await Task.Delay(400);
                if(studioMode!="turn-live" || turnCapture!=null || Find(pageHost,"TurnListen")!=null)
                    throw new InvalidOperationException("Unexpected microphone state");
                await Snapshot(Path.Combine(directory,"atd-live.png"));
                await File.WriteAllTextAsync(receipt,done.ToJsonString());
            }
            catch (Exception error) { await File.WriteAllTextAsync(receipt,JsonSerializer.Serialize(new {error=error.Message})); }
            DispatcherQueue.TryEnqueue(() => Close());
            return;
        }
        if (Environment.GetCommandLineArgs().Contains("--catalog-only"))
        {
            var report = new List<object>();
            try
            {
                var picker = (ComboBox)Find(pageHost,"StudioTool")!;
                foreach (var key in new[] { "nanbeige", "cohere2", "ace", "ideogram", "dexter", "vidu", "atd",
                    "asr", "translate4", "translate12", "rank", "decision", "research", "web4", "drama", "flash" })
                {
                    picker.SelectedItem = picker.Items.OfType<ViewModels.Choice>().Single(c=>c.Id==key);
                    await Task.Delay(350);
                    var modes = (ComboBox)Find(pageHost,"StudioMode")!;
                    var button = (Button)Find(pageHost,"StudioRun")!;
                    var gpu = (TextBlock)Find(pageHost,"StudioVram")!;
                    if(studioTool!=key || modes.Items.Count==0 || button.IsEnabled)
                        throw new InvalidOperationException("Unexpected initial state: "+key);
                    bool installed = (await vm.Client.Get(StudioApi+"status"))["items"]!.AsArray()
                        .Single(row=>row!["id"]!.ToString()==key)!["ready"]!.GetValue<bool>();
                    if (installed && key is "rank" or "decision") {
                        var box=(TextBox)Find(pageHost,"StudioText")!;
                        box.Text=(key=="decision" ? "Paris is in France.\r" : "")+"Capital of France?\rLondon\rParis";
                        for(int i=0;i<20 && !button.IsEnabled;i++) await Task.Delay(50);
                        if (!button.IsEnabled) throw new InvalidOperationException("Multiline input rejected: "+key);
                        box.Text="";
                        for(int i=0;i<20 && button.IsEnabled;i++) await Task.Delay(50);
                        if (button.IsEnabled) throw new InvalidOperationException("Empty input accepted: "+key);
                    }
                    report.Add(new { key, installed, modes=modes.Items.Count, memory=gpu.Text, enabled=button.IsEnabled });
                    await Snapshot(Path.Combine(directory,"catalog-"+key+".png"));
                }
            }
            catch (Exception error) { report.Add(new { error=error.Message }); }
            await File.WriteAllTextAsync(Path.Combine(directory,"catalog-ui.json"),JsonSerializer.Serialize(report));
            DispatcherQueue.TryEnqueue(() => Close());
            return;
        }
        if (Environment.GetCommandLineArgs().Contains("--lumine")) {
            for(int i=0;i<100 && Find(pageHost,"LumineGameWindow") is not ComboBox {IsEnabled:true};i++) await Task.Delay(50);
            if(Find(pageHost,"LumineGameWindow") is not ComboBox {IsEnabled:true})
                throw new InvalidOperationException("Game window enumeration did not complete");
            if(Find(pageHost,"LumineLibrary") is not Expander gameLibrary || Find(pageHost,"LumineAddGame") is not Button)
                throw new InvalidOperationException("Game library controls missing");
            gameLibrary.IsExpanded=true;
            await Task.Delay(300);
            await Snapshot(Path.Combine(directory,"lumine-library.png"));
            gameLibrary.IsExpanded=false;
            if(studioTool!="lumine2" || studioMode!="game-play" || Find(pageHost,"LumineStartGame") is not Button { IsEnabled:false } ||
               Find(pageHost,"StudioMode") is not ComboBox modes || modes.Items.Count!=5)
                throw new InvalidOperationException("Lumine2 operations or start guard unavailable");
            await Snapshot(Path.Combine(directory,"lumine-game.png"));
            modes.SelectedItem=modes.Items.OfType<ViewModels.Choice>().Single(c=>c.Id=="frame-compare");
            await Task.Delay(300);
            if(studioMode!="frame-compare" || Find(pageHost,"LumineInstruction") is not TextBox || Find(pageHost,"StudioRun") is not Button {IsEnabled:false})
                throw new InvalidOperationException("Comparison fields unavailable");
            await Snapshot(Path.Combine(directory,"lumine-comparison.png"));
            if(Find(pageHost,"StudioMode") is ComboBox ops) ops.SelectedItem=ops.Items.OfType<ViewModels.Choice>().Single(c=>c.Id=="game-play");
            return;
        }
        if(Find(pageHost,"StudioText") is not TextBox entry || Find(pageHost,"StudioRun") is not Button run)
            throw new InvalidOperationException("Local runner controls missing");
        entry.Text="The meeting starts at nine tomorrow morning.";
        for(int i=0;!run.IsEnabled && i<20;i++) await Task.Delay(50);
        ((IInvokeProvider)new ButtonAutomationPeer(run)).Invoke();
        for(int i=0;i<600 && studioJob?["status"]?.ToString() is not ("completed" or "failed");i++)
            await Task.Delay(500);
        if(studioJob?["status"]?.ToString()!="completed" || string.IsNullOrWhiteSpace(studioJob["result"]?.ToString()))
            throw new InvalidOperationException("Local runner smoke failed: "+studioJob?["error"]);
        await Task.Delay(400); await Snapshot(Path.Combine(directory,"local-studio.png"));
        await File.WriteAllTextAsync(Path.Combine(directory,"local-studio-smoke.json"), studioJob.ToJsonString());
    }
    private async Task MidiUiSmoke()
    {
        var directory = Path.Combine(vm.Client.Root, "12_Logs", "ControlCenter-QA", Locale.Language);
        Directory.CreateDirectory(directory);
        void CheckFields()
        {
            var viewer = (ScrollViewer)pageHost.Children.Single();
            var bounds = new Dictionary<string, Windows.Foundation.Rect>();
            void Visit(DependencyObject parent)
            {
                for (int i = 0; i < VisualTreeHelper.GetChildrenCount(parent); i++)
                {
                    var node = VisualTreeHelper.GetChild(parent, i);
                    if (node is FrameworkElement e && AutomationProperties.GetAutomationId(e) is "MidiInput" or "MidiChooseFile" or "MidiChooseFolder")
                        bounds[AutomationProperties.GetAutomationId(e)] = e.TransformToVisual(viewer).TransformBounds(new(0, 0, e.ActualWidth, e.ActualHeight));
                    Visit(node);
                }
            }
            Visit(viewer);
            if (bounds.Count != 3 || bounds["MidiInput"].Left > 3 ||
                bounds.Values.Any(b => b.Left < -1 || b.Right > viewer.ActualWidth + 1 || b.Width < 40))
                throw new InvalidOperationException("MIDI controls outside viewport: " + string.Join(", ", bounds));
        }
        await Task.Delay(500);
        CheckFields();
        await Snapshot(Path.Combine(directory, "midi-process.png"));
        AppWindow.Resize(new Windows.Graphics.SizeInt32(1800, 1000));
        await Task.Delay(500); CheckFields();
        await Snapshot(Path.Combine(directory, "midi-process-wide.png"));
        AppWindow.Resize(new Windows.Graphics.SizeInt32(960, 720));
        await Task.Delay(500);
        CheckFields();
        await Snapshot(Path.Combine(directory, "midi-process-narrow.png"));
        AppWindow.Resize(new Windows.Graphics.SizeInt32(1360, 900));
        var service = new Services.DettatoService(vm.Client.Root);
        if (!service.Ready) return;
        var run = Directory.CreateDirectory(Path.Combine(directory, "midi-check-" + Guid.NewGuid().ToString("N")));
        var source = Path.Combine(run.FullName, "test-tone.wav");
        using (var writer = new WaveFileWriter(source, new WaveFormat(44100, 16, 1)))
            for (int i = 0; i < 44100 * 3; i++)
                writer.WriteSample((float)(0.3 * Math.Sin(2 * Math.PI * (i / 44100 % 2 == 0 ? 440 : 660) * i / 44100)));
        midiWork = ConvertMidi(service, source, run.FullName);
        if (midiCancellation == null) throw new InvalidOperationException("MIDI worker did not start.");
        await CloseRequested();
        if (exiting || !AppWindow.IsVisible || midiCancellation?.IsCancellationRequested != false)
            throw new InvalidOperationException("Close interrupted an active MIDI job.");
        try
        {
            await vm.Client.Get("api/v1/shutdown/status");
            throw new InvalidDataException("Backend reported idle during MIDI conversion.");
        }
        catch (InvalidOperationException e) when (e.Message == Locale.Text("Tasks are still active. Nothing was stopped.")) { }
        await ShowPage("settings"); await ShowPage("midi-process");
        await midiWork;
        if (midiResult == null || !File.Exists(midiResult.File)) throw new InvalidOperationException(midiError ?? "MIDI conversion was interrupted.");
        await File.WriteAllTextAsync(Path.Combine(directory, "midi-navigation-result.json"), JsonSerializer.Serialize(new {
            passed = true, windowCloseRefused = true, controllerStopRefused = true,
            tracks = midiResult.Tracks.Length, midiFile = midiResult.File, finishedUtc = DateTimeOffset.UtcNow
        }));
    }

    private async Task UiSmoke()
    {
        var directory = Path.Combine(vm.Client.Root, "12_Logs", "ControlCenter-QA", Locale.Language);
        Directory.CreateDirectory(directory);
        var results = new List<object>();
        try { await CheckRouteActions(results); }
        catch (Exception error)
        {
            await File.WriteAllTextAsync(Path.Combine(directory, "navigation-failure.txt"), error.ToString());
            await Snapshot(Path.Combine(directory, "navigation-failure.png"));
            throw;
        }
        foreach (var id in new[] { "chat", "history", "agents", "models", "debug", "workspace", "memory", "voice", "voice-processing", "live-voice-chat", "midi-process", "tools", "updates", "settings" })
        {
            await ShowPage(id); await Task.Delay(400);
            if (navigation.SelectedItem is not NavigationViewItem area || tabs.SelectedItem is not NavigationViewItem tab ||
                !Equals(tab.Tag, id) || routes.Resume((string)area.Tag) != id || pageHost.Children.Count == 0)
                throw new InvalidOperationException("Route selection mismatch: " + id);
            await Snapshot(Path.Combine(directory, id + ".png"));
            results.Add(new { page = id, width = Root.ActualWidth, height = Root.ActualHeight, rendered = pageHost.Children.Count > 0 });
        }
        AppWindow.Resize(new Windows.Graphics.SizeInt32(960, 720)); await Task.Delay(300);
        await ShowPage("settings");
        await Task.Delay(300);
        await Snapshot(Path.Combine(directory, "settings-narrow.png"));
        results.Add(new { page = "settings-narrow", scale = Root.XamlRoot.RasterizationScale, width = Root.ActualWidth, mode = navigation.DisplayMode.ToString() });
        await ShowPage("chat");
        messages!.Children.Clear();
        messages.Children.Add(Controls.MarkdownView.Render(Locale.Text("# JuiAI Terminal\n\nLong text and native Markdown layout test. This paragraph exercises word wrapping in a narrow window.\n\n**Bold**, *italic*, and `inline code`.\n\n- First item\n- Second item\n\n```python\nprint('JuiAI Terminal')\n```\n\n") + new string('W', 180)));
        await Task.Delay(400); await Snapshot(Path.Combine(directory, "chat-narrow-long-text.png"));
        results.Add(new { page = "chat-narrow", width = Root.ActualWidth, height = Root.ActualHeight, rendered = pageHost.Children.Count > 0 });
        await ShowPage("debug"); await Task.Delay(400); await Snapshot(Path.Combine(directory, "debug-narrow.png"));
        results.Add(new { page = "debug-narrow", width = Root.ActualWidth, height = Root.ActualHeight, rendered = pageHost.Children.Count > 0 });
        await ShowPage("voice-processing"); await Task.Delay(400); await Snapshot(Path.Combine(directory, "voice-processing-narrow.png"));
        results.Add(new { page = "voice-processing-narrow", width = Root.ActualWidth, height = Root.ActualHeight, rendered = pageHost.Children.Count > 0 });
        await File.WriteAllTextAsync(Path.Combine(directory, "native-ui-results.json"), JsonSerializer.Serialize(results, new JsonSerializerOptions { WriteIndented = true }));
        AppWindow.Resize(new Windows.Graphics.SizeInt32(1360, 900));
        if (Environment.GetCommandLineArgs().Contains("--voice-smoke")) await VoiceSmoke(directory);
        else { await ShowPage("chat"); ShowInfo(Locale.Text("Native interface checks completed.")); }
    }

    private async Task CheckRouteActions(List<object> results)
    {
        static IEnumerable<T> Children<T>(DependencyObject root) where T : FrameworkElement
        {
            for (int i = 0; i < VisualTreeHelper.GetChildrenCount(root); i++)
            {
                var child = VisualTreeHelper.GetChild(root, i);
                if (child is T item) yield return item;
                foreach (var nested in Children<T>(child)) yield return nested;
            }
        }
        async Task ClickTo(Button button, string target)
        {
            ((IInvokeProvider)new ButtonAutomationPeer(button)).Invoke();
            for (int i = 0; i < 100 && page != target; i++) await Task.Delay(50);
            await navigationLock.WaitAsync();
            try { if (page != target || !Equals((tabs.SelectedItem as NavigationViewItem)?.Tag, target)) throw new InvalidOperationException("Navigation action failed: " + target); }
            finally { navigationLock.Release(); }
        }
        await ShowPage("history"); await Task.Delay(200);
        var list = Children<ListView>(pageHost).First();
        if (list.Items.Count > 0)
        {
            list.SelectedIndex = 0;
            var id = ((ViewModels.Choice)list.SelectedItem).Id;
            await ClickTo(Children<Button>(pageHost).First(b => AutomationProperties.GetName(b) == Locale.Text("Continue conversation")), "chat");
            if (currentConversation?["id"]?.ToString() != id) throw new InvalidOperationException("Wrong history item opened.");
            results.Add(new { action = "history-continue", passed = true });
        }
        await ShowPage("models");
        var pivot = (Pivot)pageHost.Children[0]; pivot.SelectedIndex = 1;
        await Task.Delay(400);
        if (Children<Button>(pivot).FirstOrDefault(b => AutomationProperties.GetName(b) == Locale.Text("Test model")) is { } test)
        {
            await ClickTo(test, "debug");
            // Pivot realizes its selected page on the next layout pass.
            for (int i = 0; i < 40 && !Children<ComboBox>(pageHost).Any(c => Selected(c) == debugPreset); i++) await Task.Delay(50);
            if (string.IsNullOrEmpty(debugPreset) || !Children<ComboBox>(pageHost).Any(c => Selected(c) == debugPreset))
                throw new InvalidOperationException("Debug profile was not selected.");
            results.Add(new { action = "profile-debug", passed = true });
        }
        await ShowPage("memory");
        await OnEvent(new JsonObject { ["kind"] = "approval", ["data"] = new JsonObject() });
        await ClickTo((Button)notice.ActionButton!, "tools");
        results.Add(new { action = "approval-notice", passed = true });
        await ShowPage("midi-process"); await ShowPage("memory");
        navigation.SelectedItem = areaItems["audio"];
        await navigationLock.WaitAsync(); navigationLock.Release();
        if (page != "midi-process") throw new InvalidOperationException("Audio tab was not restored.");
        var tab = (NavigationViewItem)tabs.SelectedItem;
        if (!tab.Focus(FocusState.Keyboard) || FocusManager.FindNextElement(FocusNavigationDirection.Next, new FindNextElementOptions { SearchRoot = Root }) == null)
            throw new InvalidOperationException("Subnavigation is not keyboard accessible.");
        results.Add(new { action = "resume-audio-and-keyboard-focus", passed = true });
    }

    private IEnumerable<string> LocalDebugProfiles(string capability)
    {
        var providers = vm.State["providers"]!.AsArray();
        var localIds = providers.Where(p => p?["enabled"]?.GetValue<bool>() == true && p["local"]?.GetValue<bool>() == true)
            .Select(p => p!["id"]!.ToString()).ToHashSet();
        return vm.State["models"]!.AsArray().Where(m => m?["enabled"]?.GetValue<bool>() == true &&
                localIds.Contains(m["provider_id"]!.ToString()) && m["capabilities"]!.AsArray().Any(c => c?.ToString() == capability))
            .Select(m => m!["id"]!.ToString());
    }

    private async Task VoiceSmoke(string directory)
    {
        var results = new JsonArray();
        byte[]? firstAudio = null;
        int voiceIndex = 0;
        foreach (var model in LocalDebugProfiles("tts").Take(3))
        {
            debugPreset = model; await ShowPage("debug"); await Task.Delay(200);
            var (value, wav) = await debugSpeechSmoke!("Hello, Jui. Let's get started.");
            results.Add(value);
            if (wav is { Length: > 44 })
            {
                firstAudio ??= wav;
                using var stream = new MemoryStream(wav); using var reader = new WaveFileReader(stream);
                await Task.Delay(reader.TotalTime + TimeSpan.FromMilliseconds(300));
            }
            await Snapshot(Path.Combine(directory, $"voice-{++voiceIndex}.png"));
        }
        if (firstAudio != null && voiceIndex > 1)
        {
            results.Add(await debugCompareSmoke!());
            await Snapshot(Path.Combine(directory, "debug-a-b.png"));
        }
        if (firstAudio != null && LocalDebugProfiles("asr").FirstOrDefault() is { } asr)
        {
            debugPreset = asr; await ShowPage("debug");
            results.Add(await debugAsrSmoke!(firstAudio));
            await Snapshot(Path.Combine(directory, "debug-asr-result.png"));
        }
        foreach (var (mode, prompt) in new[] { ("text", "Reply with exactly: Hello, Jui."), ("tools", "Call debug_echo once with the text Hello, Jui.") })
        {
            if (LocalDebugProfiles(mode).FirstOrDefault() is not { } model) continue;
            debugPreset = model; await ShowPage("debug");
            results.Add(await debugTextSmoke!(mode, prompt));
            await Snapshot(Path.Combine(directory, $"debug-{mode}-result.png"));
        }
        await File.WriteAllTextAsync(Path.Combine(directory, "model-debug-live-results.json"), results.ToJsonString(new() { WriteIndented = true }));
        if (results.Count == 0) ShowInfo(Locale.Text("No enabled local model profiles were available for testing."));
        else if (results.All(r => r?["status"]?.ToString().StartsWith(Locale.Text("Completed")) == true)) ShowInfo(Locale.Text("Model tests completed."));
        else ShowError(Locale.Text("Some model tests did not finish. See the local test results."));
    }

    private async Task Snapshot(string path)
    {
        var bitmap = new RenderTargetBitmap(); await bitmap.RenderAsync(Root);
        var pixels = await bitmap.GetPixelsAsync();
        using var stream = new InMemoryRandomAccessStream();
        var encoder = await BitmapEncoder.CreateAsync(BitmapEncoder.PngEncoderId, stream);
        encoder.SetPixelData(BitmapPixelFormat.Bgra8, BitmapAlphaMode.Premultiplied, (uint)bitmap.PixelWidth, (uint)bitmap.PixelHeight, 96, 96, pixels.ToArray());
        await encoder.FlushAsync();
        stream.Seek(0); using var reader = new DataReader(stream.GetInputStreamAt(0)); await reader.LoadAsync((uint)stream.Size);
        var data = new byte[stream.Size]; reader.ReadBytes(data); await File.WriteAllBytesAsync(path, data);
    }
}
