using System.Diagnostics;
using System.Text.Json.Nodes;
using JuiAI.ControlCenter.ViewModels;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Controls;
using Windows.ApplicationModel.DataTransfer;
using Windows.Storage;
using Windows.Storage.Pickers;
using Windows.System;
using WinRT.Interop;

namespace JuiAI.ControlCenter;

public sealed partial class MainWindow
{
    private const string StudioApi = "api/v1/local-studio/";
    private string? requestedStudioTool;
    private string studioTool = "gemma", studioMode = "text", studioInput = "", studioText = "";
    private string studioSource = "eng", studioTarget = "cmn", studioFolder = "", studioScale = "2";
    private JsonNode? studioJob;
    private bool studioSubmitting;
    private string studioLyrics = "";
    private string referenceTranscript = "";
    private int studioDuration = 30;
    private readonly Dictionary<string, JsonNode> studioJobs = new();
    private readonly HashSet<string> studioWatchers = new();
    private string frameInstruction = "";
    private string comparisonImage = "";
    private Action? paintGame;
    private Action? renderStudio;
    private static readonly Dictionary<string, string> StudioModes = new() {
        ["ocr-text"]="Translate image · Windows OCR",
        ["recognize"]="Transcribe audio · Auto language", ["clone"]="Reference speech · English / Japanese",
        ["decide"]="Compare options", ["rerank"]="Rank passages", ["evidence"]="Analyze supplied sources",
        ["web-suggestion"]="Suggest next browser action",
        ["preview-window"]="Guide from a window", ["preview-image"]="Guide from a screenshot",
        ["turn-audio"]="Detect turns in audio", ["turn-live"]="Live turn detection",
        ["generate"]="Generate text", ["transcribe"]="Clean transcript", ["verbatim"]="Verbatim transcript",
        ["compose"]="Compose music", ["draw"]="Generate image", ["edit-image"]="Edit image",
        ["predict-pointer"]="Predict mouse actions", ["avatar"]="Animate a portrait",
        ["frame-preview"]="Predict action from image",
        ["frame-locate"]="Locate a screen target", ["frame-keys"]="Suggest interaction keys",
        ["frame-compare"]="Compare two screenshots", ["game-play"]="Autonomous game session",
        ["text"]="Translate text", ["audio-text"]="Translate audio to text", ["audio-speech"]="Translate audio to speech",
        ["image-text"]="Translate image text", ["speak"]="Read aloud", ["image-sr"]="Upscale image",
        ["remove-background"]="Remove background",
        ["video-sr"]="Upscale video", ["scrape"]="Read a web page", ["launch"]="Open Magnitude"
    };
    private static readonly Dictionary<string, string> StudioLangs = new() {
        ["eng"]="English", ["cmn"]="Simplified Chinese", ["jpn"]="Japanese", ["kor"]="Korean",
        ["fra"]="French", ["deu"]="German", ["spa"]="Spanish"
    };
    private static bool StudioPending(JsonNode? job) => job?["status"]?.ToString() is "queued" or "running" or "cancelling";

    private async Task StudioPage()
    {
        var requested = requestedStudioTool;
        requestedStudioTool = null;
        var catalog = await vm.Client.Get(StudioApi + "status");
        var entries = catalog["items"]!.AsArray().ToDictionary(i => i!["id"]!.ToString(), i => i!);
        entries.Remove("deformer"); // Dedicated multi-file controls in Audio studio.
        string magnitude = Path.Combine(vm.Client.Root, @"02_Models\Runtimes\Magnitude\Desktop\Magnitude.exe");
        entries["magnitude"] = new JsonObject { ["name"]="Magnitude", ["ready"]=File.Exists(magnitude),
            ["path"]=Path.GetDirectoryName(magnitude), ["modes"]=new JsonArray("launch"), ["missing"]=new JsonArray("Magnitude.exe") };
        if (catalog["jobs"] is JsonArray jobs)
            foreach (var current in jobs.OfType<JsonObject>())
                studioJobs[current["tool"]!.ToString()] = current;
        if (requested != null && entries.ContainsKey(requested))
        {
            if (studioTool != requested) studioInput = studioText = comparisonImage = "";
            studioTool = requested;
            studioJobs.TryGetValue(requested, out studioJob);
            studioMode = studioJob?["mode"]?.ToString() ?? "";
        }
        else if (catalog["active"] is { } active && active.ToString() != SeparationJob?["id"]?.ToString()
            && !StudioPending(studioJob) && studioTool!="freefall") {
            studioJob = await vm.Client.Get(StudioApi+"jobs/"+active);
            studioTool = studioJob["tool"]!.ToString(); studioMode = studioJob["mode"]!.ToString();
        }
        if (studioFolder.Length == 0) studioFolder = Path.Combine(vm.Client.Root, "14_Workspace");
        var tool = Combo(Locale.Text("Model or tool"), entries.Select(k => new Choice(k.Key, k.Value["name"]!.ToString())), studioTool);
        AutomationProperties.SetAutomationId(tool, "StudioTool");
        var form = Stack();
        var usage = new ProgressBar { Maximum=100, Height=5 };
        var memory = Text(Locale.Text("Reading GPU memory"), 14);
        var queue = Text("", 13);
        AutomationProperties.SetAutomationId(memory, "StudioVram");
        var meter = Stack(memory, usage, queue);
        meter.Spacing = 5;
        AudioForm(Stack(meter, tool, form), 920);

        async Task Monitor()
        {
            while (renderStudio == Build && !lifetime.IsCancellationRequested)
            {
                try
                {
                    var sample = await vm.Client.Get(StudioApi+"gpu");
                    int total = sample["total"]!.GetValue<int>(), free = sample["free"]!.GetValue<int>();
                    var running = sample["running"]!.AsArray().Select(n => n!.ToString())
                        .Select(id => entries.TryGetValue(id,out var entry) ? entry["name"]!.ToString() : id);
                    var why = sample["reason"]?.ToString() switch {
                        "memory"=>Locale.Text("Waiting for free VRAM"),
                        "system-memory"=>Locale.Text("Waiting for free system memory"),
                        "exclusive"=>Locale.Text("Waiting for exclusive GPU access"),
                        "telemetry"=>Locale.Text("VRAM reading unavailable"), _=>"" };
                    usage.Value = total>0 ? 100.0*(total-free)/total : 0;
                    usage.ShowError = sample["pressure"]?.GetValue<bool>() ?? false;
                    memory.Text = total>0 ? Locale.Format("GPU memory · {0:0.0} / {1:0.0} GiB used · {2:0.0} GiB free",
                        (total-free)/1024.0,total/1024.0,free/1024.0) : Locale.Text("VRAM reading unavailable");
                    queue.Text = string.Join("   ·   ", new[] {
                        sample["exclusive"]?.GetValue<bool>()==true ? Locale.Text("Exclusive GPU") : "",
                        string.Join(", ",running), Locale.Format("Queued: {0}",sample["queued"]), why
                    }.Where(s=>s.Length>0));
                }
                catch (Exception) { memory.Text=Locale.Text("VRAM reading unavailable"); usage.Value=0; queue.Text=""; }
                try { await Task.Delay(2000,lifetime.Token); } catch (OperationCanceledException) { return; }
            }
        }

        void Build()
        {
            paintGame=null;
            form.Children.Clear();
            var item = entries[studioTool];
            var modes = item["modes"]!.AsArray().Select(m => m!.ToString()).ToArray();
            if (!modes.Contains(studioMode)) studioMode = modes[0];
            bool busy = studioSubmitting || StudioPending(studioJob);
            bool ready = item["ready"]!.GetValue<bool>();
            tool.IsEnabled = !studioSubmitting && !(busy && studioMode is "game-play" or "turn-live");
            if (item["budget"]?.GetValue<int>() is > 0)
            {
                var policy = GamePriority || item["exclusive"]?.GetValue<bool>() == true ? "Exclusive GPU" : "Shared when VRAM permits";
                form.Children.Add(Text(Locale.Text(policy)+"   ·   "+Locale.Format("Estimated VRAM: {0:0.0} GiB",item["budget"]!.GetValue<int>()/1024.0),13));
            }
            var fields = Stack();
            form.Children.Add(new ContentControl { Content=fields, IsEnabled=!busy, HorizontalContentAlignment=HorizontalAlignment.Stretch });
            var mode = Combo(Locale.Text("Operation"), modes.Select(m => new Choice(m, Locale.Text(StudioModes[m]))), studioMode);
            AutomationProperties.SetAutomationId(mode,"StudioMode");
            if (studioTool == "freefall" && item["models"] is JsonArray choices)
            {
                var current = studioJob?["guide_model"]?.ToString() ?? guideModel;
                var selector = Combo(Locale.Text("Local vision model"),
                    choices.Select(m => new Choice(m!["id"]!.ToString(), m["name"]!.ToString())), current);
                AutomationProperties.SetAutomationId(selector, "FreefallModel");
                guideModel = Selected(selector);
                selector.SelectionChanged += (_, _) =>
                {
                    if (busy || Selected(selector) == guideModel) return;
                    guideModel = Selected(selector);
                    studioJobs.Remove("freefall");
                    studioJob = null;
                    Build();
                };
                selector.MinWidth = 236;
                fields.Children.Add(VoiceProcessingColumns(mode, selector, GridLength.Auto));
            }
            else fields.Children.Add(mode);
            mode.SelectionChanged += (_,_) => { if (Selected(mode) != studioMode) { studioMode=Selected(mode); if(studioTool!="lumine2") studioInput=""; studioJob=null; Build(); } };
            if (!ready && item["missing"] is JsonArray absent)
            {
                var detail = Text(string.Join(Environment.NewLine, absent.Select(path=>path!.ToString())), 12);
                fields.Children.Add(new Expander {
                    Header = Locale.Text("Missing local files") + " (" + absent.Count + ")",
                    Content = detail, HorizontalAlignment=HorizontalAlignment.Stretch,
                    HorizontalContentAlignment=HorizontalAlignment.Stretch });
            }
            if(studioMode=="game-play") { BuildGamePanel(fields,form,ready,busy,Build); return; }
            if (studioMode == "launch") {
                var launch = Command(Locale.Text("Open Magnitude"), Symbol.OpenFile, () => {
                    Process.Start(new ProcessStartInfo(magnitude) { UseShellExecute=true, WorkingDirectory=Path.GetDirectoryName(magnitude)! });
                    return Task.CompletedTask;
                });
                launch.IsEnabled = ready; fields.Children.Add(launch); return;
            }
            bool preview = studioTool == "lumine2";
            bool guide = studioTool == "freefall";
            bool capture = studioMode == "preview-window";
            bool turnLive = studioMode == "turn-live";
            bool avatar = studioMode=="avatar";
            bool compare = studioMode=="frame-compare" || avatar;
            bool visual = studioMode is "edit-image" or "predict-pointer" or "avatar" or "preview-image" or "web-suggestion";
            bool clone = studioMode=="clone";
            bool translate = studioTool is "translate4" or "translate12";
            bool ocr = studioMode=="ocr-text";
            bool readingImage = false;
            bool removeBackground = studioMode == "remove-background";
            bool fileIn = clone || visual || preview || removeBackground || studioMode is "recognize" or "turn-audio" or "transcribe" or "verbatim" || studioMode is "audio-text" or "audio-speech" or "image-text" or "image-sr" or "video-sr";
            bool fileOut = clone || removeBackground || studioMode is "compose" or "draw" or "edit-image" or "avatar" || studioMode is "audio-speech" or "image-sr" or "video-sr" or "speak" or "scrape";
            var run = new Button {Content=Locale.Text(capture ? "Choose a window" : guide ? "Analyze screenshot" : turnLive ? "Prepare detector" : "Run locally"), Style=(Style)Application.Current.Resources["AccentButtonStyle"]};
            AutomationProperties.SetAutomationId(run, "StudioRun");
            void Enable() {
                int count = studioText.ReplaceLineEndings("\n").Split('\n').Count(s=>!string.IsNullOrWhiteSpace(s));
                run.IsEnabled = ready && !busy && !readingImage && (turnLive || !fileIn || File.Exists(studioInput))
                    && (turnLive || (fileIn && !visual && !clone) || count>0)
                    && (!fileOut || Directory.Exists(studioFolder))
                    && (!clone || !string.IsNullOrWhiteSpace(referenceTranscript))
                    && (!translate || studioSource!=studioTarget)
                    && (studioMode!="decide" || count is >=4 and <=18)
                    && (studioMode!="rerank" || count is >=3 and <=17)
                    && (!preview || !string.IsNullOrWhiteSpace(frameInstruction))
                    && (!compare || File.Exists(comparisonImage) && !string.Equals(comparisonImage,studioInput,StringComparison.OrdinalIgnoreCase));
            }
            if (removeBackground)
                fields.Children.Add(Text(Locale.Text("Remove the background locally and save the cutout as a transparent PNG."), 13));
            if (translate || studioTool is "seamless" or "gemma" or "robin") {
                var langs = StudioLangs.Where(l=>studioTool!="robin" || l.Key is "eng" or "jpn")
                    .Select(l=>new Choice(l.Key, Locale.Text(l.Value))).ToArray();
                var dst=Combo(Locale.Text("Output language"),langs,studioTarget);
                if (translate || studioTool=="seamless" && studioMode=="text") {
                    var sourceLangs=ocr ? langs.Where(l=>SupportsOcr(l.Id)).ToArray() : langs;
                    if (sourceLangs.Length==0) {
                        fields.Children.Add(Text(Locale.Text("No local OCR language pack")));
                        return;
                    }
                    var src=Combo(Locale.Text("Source language"),sourceLangs,studioSource);
                    AutomationProperties.SetAutomationId(src,"StudioSource");
                    studioSource=Selected(src);
                    void AvoidSameLanguage() {
                        if (translate && Selected(dst)==studioSource)
                            dst.SelectedItem=langs.First(l=>l.Id==(studioSource=="eng" ? "cmn" : "eng"));
                    }
                    AvoidSameLanguage();
                    src.SelectionChanged+=(_,_)=>{studioSource=Selected(src); AvoidSameLanguage(); Enable();};
                    src.MinWidth=dst.MinWidth=0;
                    fields.Children.Add(VoiceProcessingColumns(src,dst,new GridLength(1,GridUnitType.Star)));
                }
                else fields.Children.Add(dst);
                studioTarget=Selected(dst);
                dst.SelectionChanged+=(_,_)=>{studioTarget=Selected(dst); Enable();};
            }
            if (fileIn) {
                void AddPicker(bool second) {
                var path = VoicePathField(Locale.Text(avatar && second ? "Driving audio" : visual ? "Input image" : second ? "Screenshot B" : compare ? "Screenshot A" : preview ? "Game screenshot" : removeBackground ? "Input image" : "Input file"), avatar && second ? "WAV / FLAC / MP3" : visual || preview || removeBackground ? "JPG / PNG / WebP" : ""); path.Text=second ? comparisonImage : studioInput;
                var chooseInput = Command(Locale.Text((visual && !second) || preview || removeBackground ? "Choose image" : "Choose file"), Symbol.OpenFile, async () => {
                    if (studioTool == "cohere2") PrepareRecognition(studioTool);
                    var picker = new FileOpenPicker();
                    if (removeBackground) picker.SuggestedStartLocation = PickerLocationId.PicturesLibrary;
                    string[] exts = visual && !second ? [".jpg",".jpeg",".png",".webp"] : studioMode switch {
                        "image-text" or "image-sr" or "remove-background" or "frame-preview" or "frame-locate" or "frame-keys" or "frame-compare" => [".jpg",".jpeg",".png",".webp"],
                        "video-sr" => [".mp4",".mov",".mkv",".webm"],
                        _ => [".wav",".flac",".mp3",".m4a",".ogg"] };
                    foreach(var ext in exts) picker.FileTypeFilter.Add(ext);
                    InitializeWithWindow.Initialize(picker, WindowNative.GetWindowHandle(this));
                    if (await picker.PickSingleFileAsync() is { } f) {
                        if(second) comparisonImage=f.Path; else studioInput=f.Path;
                        if ((removeBackground || translate || studioTool is "atd" or "web4") && studioJob != null) { studioJob = null; Build(); }
                        else { path.Text=f.Path; Enable(); }
                    }
                });
                if (removeBackground) AutomationProperties.SetAutomationId(chooseInput, "Ben3ChooseImage");
                fields.Children.Add(VoiceProcessingColumns(path, chooseInput, GridLength.Auto));
                }
                AddPicker(false); if(compare) AddPicker(true);
            }
            if (studioTool=="atd") AddTurnOptions(fields, Build);
            if (guide)
                fields.Children.Add(Text(Locale.Text("Local guide only · No clicks, typing or microphone"), 13));
            if (clone) {
                var transcript=new TextBox {Header=Locale.Text("Reference transcript · 10–30 s audio"), Text=referenceTranscript,
                    MaxLength=1200, AcceptsReturn=true, TextWrapping=TextWrapping.Wrap, MinHeight=68};
                transcript.TextChanged+=(_,_)=>{referenceTranscript=transcript.Text;Enable();};
                fields.Children.Add(transcript);
            }
            if ((!fileIn && !turnLive) || visual || clone) {
                var inputBox = new TextBox { Header=Locale.Text(studioMode switch {
                    "ocr-text"=>"Recognized text",
                    "rerank"=>"Query, then 2–16 passages · One per line",
                    "decide"=>"State, question, then 2–16 choices · One per line",
                    "evidence"=>"Question and source excerpts", "web-suggestion"=>"Task",
                    "clone"=>"Speech text",
                    "preview-window" or "preview-image"=>"What do you need help with?",
                    "scrape"=>"Web address","compose"=>"Music description","predict-pointer"=>"Task",
                    "avatar"=>"Scene direction","draw" or "edit-image"=>"Image prompt", _=>"Input text" }), Text=studioText,
                    AcceptsReturn=studioMode!="scrape", TextWrapping=TextWrapping.Wrap, MinHeight=studioMode=="scrape" ? 36 : 100, MaxLength=clone ? 350 : 4000 };
                AutomationProperties.SetAutomationId(inputBox,"StudioText");
                if (ocr) fields.Children.Add(StudioOcrPicker(inputBox,active=>{readingImage=active; Enable();}));
                if (guide) inputBox.PlaceholderText = Locale.Text("Where do I change the display language?");
                fields.Children.Add(inputBox);
                inputBox.TextChanged += (_,_) => {studioText=inputBox.Text; Enable();};
            }
            if(studioMode=="compose") {
                var lyrics=new TextBox {Header=Locale.Text("Lyrics (optional)"),Text=studioLyrics,AcceptsReturn=true,
                    TextWrapping=TextWrapping.Wrap,MaxLength=6000, MinHeight=72};
                var seconds=new NumberBox {Header=Locale.Text("Duration (seconds)"),Minimum=10,Maximum=600,
                    Value=studioDuration, SpinButtonPlacementMode=NumberBoxSpinButtonPlacementMode.Inline};
                seconds.ValueChanged+=(_,e)=>{if(double.IsFinite(e.NewValue)) studioDuration=(int)e.NewValue;};
                lyrics.TextChanged+=(_,_)=>studioLyrics=lyrics.Text;
                fields.Children.Add(lyrics); fields.Children.Add(seconds);
            }
            if(studioMode is "predict-pointer" or "web-suggestion") fields.Children.Add(Text(Locale.Text("Static preview only. No keyboard or mouse input."),13));
            if (preview) {
                var instruction = new TextBox { Header=Locale.Text(studioMode=="frame-locate" ? "Target name" : "Frame instruction"), Text=frameInstruction,
                    PlaceholderText=Locale.Text(studioMode switch { "frame-locate"=>"Settings button", "frame-keys"=>"Interact with the character", _=>"Move the cursor toward Settings." }), MaxLength=4000,
                    AcceptsReturn=true, MinHeight=64, TextWrapping=TextWrapping.Wrap };
                AutomationProperties.SetAutomationId(instruction,"LumineInstruction");
                fields.Children.Add(instruction);
                instruction.TextChanged += (_,_) => {frameInstruction=instruction.Text; Enable();};
                fields.Children.Add(Text(Locale.Text("Static preview only. No keyboard or mouse input."),13));
            }
            if (studioMode is "image-sr" or "video-sr") {
                var scale=Combo(Locale.Text("Upscale factor"), [new("2","2×"),new("4","4×")],studioScale);
                fields.Children.Add(scale); scale.SelectionChanged+=(_,_)=>studioScale=Selected(scale);
                if(studioMode=="video-sr") fields.Children.Add(Text(Locale.Text("Clips up to 10 minutes; up to 2.1 MP per output frame."),13));
            }
            if(fileOut) {
                var dest=VoicePathField(Locale.Text("Output location"),""); dest.Text=studioFolder;
                fields.Children.Add(VoiceProcessingColumns(dest,Command(Locale.Text("Change location"),Symbol.Folder,async ()=>{
                    studioFolder=await PickFolder() ?? studioFolder; dest.Text=studioFolder; Enable(); }),GridLength.Auto));
            }
            run.Click+=(_,_)=>Run(async ()=>{
                if(studioSubmitting || StudioPending(studioJob)) return;
                studioSubmitting=true; renderStudio?.Invoke();
                try {
                    var window = capture ? await ChooseFreefallWindow() : "";
                    if (window == null) return;
                    studioJob=null;
                    studioJob=await vm.Client.Post(StudioApi+"jobs", new {tool=studioTool, mode=studioMode, guide_model=guideModel, preview_window=window, consent=window, simulate_reply=studioTool=="atd" && simulateReply, text=preview ? frameInstruction : studioText, input_path=studioInput,
                    second_image=compare ? comparisonImage : "", lyrics=clone ? referenceTranscript : studioTool=="ace" ? studioLyrics : "", duration=studioDuration, output_dir=studioFolder, source=studioSource,target=studioTarget,scale=int.Parse(studioScale)});}
                finally {studioSubmitting=false; renderStudio?.Invoke();}
                await WatchStudio();
            });
            fields.Children.Add(run); Enable();
            if (removeBackground && studioSubmitting)
                form.Children.Add(Stack(Text(Locale.Text("Submitting task…"), 15), new ProgressBar { IsIndeterminate = true }));
            if(studioJob is not { } job) return;
            bool guided = guide && job["status"]?.ToString()=="completed";
            var status = Text(guided ? Locale.Text("Freefall guidance · No actions taken") : Locale.Status(job["status"]?.ToString()),15);
            if ((guide || translate || studioTool=="web4") && !StudioPending(job))
                status.Loaded += (_, _) => status.StartBringIntoView(new BringIntoViewOptions
                    { AnimationDesired = false, VerticalAlignmentRatio = 0.25 });
            form.Children.Add(status);
            if(StudioPending(job)) {
                if(preview && job["stage"]?.ToString() is string stage) {
                    var label=stage switch { "loading"=>"Loading Lumine2 in WSL", "predicting"=>"Predicting the next action",
                        "releasing"=>"Releasing GPU memory", _=>"" };
                    if(label.Length>0) form.Children.Add(Text(Locale.Text(label),13));
                }
                var pct=job["progress"]?.GetValue<int>();
                if (guide && pct != null)
                    form.Children.Add(Text(Locale.Text(pct < 65 ? "Loading local vision model" : "Analyzing the selected frame"),13));
                form.Children.Add(new ProgressBar{IsIndeterminate=pct is null, Value=pct ?? 0});
                var cancel=Command(Locale.Text(turnLive ? "Stop" : "Cancel"),turnLive ? Symbol.Stop : Symbol.Cancel,async ()=>{
                    if (turnLive && turnCapture != null) { turnCapture.Cancel(); return; }
                    var stopped=await vm.Client.Post(StudioApi+"jobs/"+job["id"]+"/cancel");
                    if(studioJob?["id"]?.ToString()==job["id"]?.ToString()) {studioJob=stopped; renderStudio?.Invoke();}});
                cancel.IsEnabled=job["status"]?.ToString()!="cancelling"; form.Children.Add(cancel);
            }
            if(studioTool=="atd") AddTurnResults(form,job);
            if(job["error"]?.ToString() is {Length:>0} error) {
                if (removeBackground) form.Children.Add(new InfoBar { IsOpen = true, Severity = InfoBarSeverity.Error, Message = error });
                else form.Children.Add(Text(error));
            }
            if(job["result"]?.ToString() is {Length:>0} result) {
                if(studioTool=="web4") result=WebSuggestionText(result);
                var copy = Icon(Symbol.Copy, Locale.Text("Copy result"), () => {
                    var data = new DataPackage(); data.SetText(result); Clipboard.SetContent(data);
                    return Task.CompletedTask;
                });
                var outputText = Text(result,16);
                if (guided) AutomationProperties.SetAutomationId(outputText, "FreefallGuide");
                form.Children.Add(VoiceProcessingColumns(outputText,copy,GridLength.Auto));
                if (studioTool=="web4" && job["target_preview"]?.ToString() is {Length:>0} jpeg)
                    form.Children.Add(StudioTargetPreview(jpeg));
            }
            if (preview && job["prediction"] is JsonObject pred) {
                void ShowPrediction(JsonObject pred,string title) {
                form.Children.Add(Text(Locale.Text(title),18));
                form.Children.Add(Text(Locale.Format("Mouse: X {0}, Y {1}   Wheel: {2}   Inference: {3} ms",
                    pred["dx"],pred["dy"],pred["wheel"],pred["ms"]),15));
                var slices=pred["keys"]!.AsArray().Select(k => string.Join("+",k!.AsArray().Select(x=>x!.ToString()))).ToArray();
                form.Children.Add(Text(Locale.Text("Keys") + ": " + (slices.All(string.IsNullOrEmpty) ? Locale.Text("None") :
                    string.Join(" | ",slices.Select(s=>s.Length==0 ? "·" : s))),14));
                }
                ShowPrediction(pred,compare?"Screenshot A":"Predicted action (not executed)");
                if(compare && pred["comparison"] is JsonObject other) ShowPrediction(other,"Screenshot B");
            }
            if(job["file"]?.ToString() is {Length:>0} output) {
                form.Children.Add(Text(output,13));
                var open = Command(Locale.Text("Open result"),Symbol.OpenFile,async ()=>{
                    if(!await Launcher.LaunchFileAsync(await StorageFile.GetFileFromPathAsync(output))) ShowError(Locale.Text("Could not open result"));
                });
                if (removeBackground && job["status"]?.ToString() == "completed")
                    form.Children.Add(Ben3Result(output, open));
                else form.Children.Add(open);
            }
        }
        void HintRuntime()
        {
            if (studioTool is "rank" or "decision" && entries[studioTool]["ready"]?.GetValue<bool>() == true
                && !StudioPending(studioJob)) PrepareSpecialists();
        }
        tool.SelectionChanged+=(_,_)=>{
            studioTool=Selected(tool);
            studioJobs.TryGetValue(studioTool,out studioJob);
            studioMode=studioJob?["mode"]?.ToString() ?? "";
            studioInput=studioText=comparisonImage="";
            referenceTranscript="";
            Build();
            HintRuntime();
        };
        renderStudio=Build; Build();
        HintRuntime();
        _ = Monitor();
        foreach(var pending in studioJobs.Values.Where(StudioPending).ToArray()) Run(()=>WatchJob(pending));
        if(StudioPending(studioJob)) Run(WatchStudio);
    }

    private Task WatchStudio() => studioJob is {} job ? WatchJob(job) : Task.CompletedTask;

    private async Task WatchJob(JsonNode job)
    {
        string id = job["id"]!.ToString(), key = job["tool"]!.ToString();
        if(!studioWatchers.Add(id)) return;
        studioJobs[key]=job;
        try {
            while(StudioPending(job)) {
                await Task.Delay(job["mode"]?.ToString()=="turn-live" && turnCapture!=null ? 200 : 800,lifetime.Token);
                var next=await vm.Client.Get(StudioApi+"jobs/"+id);
                if(job["revision"]?.ToString()==next["revision"]?.ToString()) continue;
                job=next;
                if(studioJobs[key]["id"]?.ToString()!=id) break;
                studioJobs[key]=next;
                if (key == "deformer") { renderSeparation?.Invoke(); continue; }
                if(studioJob?["id"]?.ToString()!=id) continue;
                studioJob=next;
                if(next["mode"]?.ToString()=="turn-live" && !StudioPending(next)) turnCapture?.Cancel();
                if(paintGame!=null && StudioPending(next)) paintGame();
                else renderStudio?.Invoke();
            }
        } finally {studioWatchers.Remove(id);}
    }
}
