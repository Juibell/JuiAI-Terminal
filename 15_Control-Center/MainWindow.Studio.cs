using System.Diagnostics;
using System.Text.Json.Nodes;
using JuiAI.ControlCenter.ViewModels;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Controls;
using Windows.Storage;
using Windows.Storage.Pickers;
using Windows.System;
using WinRT.Interop;

namespace JuiAI.ControlCenter;

public sealed partial class MainWindow
{
    private const string StudioApi = "api/v1/local-studio/";
    private string studioTool = "gemma", studioMode = "text", studioInput = "", studioText = "";
    private string studioSource = "eng", studioTarget = "cmn", studioFolder = "", studioScale = "2";
    private JsonNode? studioJob;
    private bool studioSubmitting, studioWatching;
    private string frameInstruction = "";
    private string comparisonImage = "";
    private Action? paintGame;
    private Action? renderStudio;
    private static readonly Dictionary<string, string> StudioModes = new() {
        ["frame-preview"]="Predict action from image",
        ["frame-locate"]="Locate a screen target", ["frame-keys"]="Suggest interaction keys",
        ["frame-compare"]="Compare two screenshots", ["game-play"]="Autonomous game session",
        ["text"]="Translate text", ["audio-text"]="Translate audio to text", ["audio-speech"]="Translate audio to speech",
        ["image-text"]="Translate image text", ["speak"]="Read aloud", ["image-sr"]="Upscale image",
        ["video-sr"]="Upscale video", ["scrape"]="Read a web page", ["launch"]="Open Magnitude"
    };
    private static readonly Dictionary<string, string> StudioLangs = new() {
        ["eng"]="English", ["cmn"]="Simplified Chinese", ["jpn"]="Japanese", ["kor"]="Korean",
        ["fra"]="French", ["deu"]="German", ["spa"]="Spanish"
    };
    private static bool StudioPending(JsonNode? job) => job?["status"]?.ToString() is "queued" or "running" or "cancelling";

    private async Task StudioPage()
    {
        var catalog = await vm.Client.Get(StudioApi + "status");
        var entries = catalog["items"]!.AsArray().ToDictionary(i => i!["id"]!.ToString(), i => i!);
        string magnitude = Path.Combine(vm.Client.Root, @"02_Models\Runtimes\Magnitude\Desktop\Magnitude.exe");
        entries["magnitude"] = new JsonObject { ["name"]="Magnitude", ["ready"]=File.Exists(magnitude),
            ["path"]=Path.GetDirectoryName(magnitude), ["modes"]=new JsonArray("launch"), ["missing"]=new JsonArray("Magnitude.exe") };
        if (catalog["active"] is { } active) {
            studioJob = await vm.Client.Get(StudioApi+"jobs/"+active);
            studioTool = studioJob["tool"]!.ToString(); studioMode = studioJob["mode"]!.ToString();
        }
        if (studioFolder.Length == 0) studioFolder = Path.Combine(vm.Client.Root, "14_Workspace");
        var tool = Combo(Locale.Text("Model or tool"), entries.Select(k => new Choice(k.Key, k.Value["name"]!.ToString())), studioTool);
        AutomationProperties.SetAutomationId(tool, "StudioTool");
        var form = Stack();
        AudioForm(Stack(tool, form), 920);

        void Build()
        {
            paintGame=null;
            form.Children.Clear();
            var item = entries[studioTool];
            var modes = item["modes"]!.AsArray().Select(m => m!.ToString()).ToArray();
            if (!modes.Contains(studioMode)) studioMode = modes[0];
            bool busy = studioSubmitting || StudioPending(studioJob);
            bool ready = item["ready"]!.GetValue<bool>();
            tool.IsEnabled = !busy;
            var fields = Stack();
            form.Children.Add(new ContentControl { Content=fields, IsEnabled=!busy, HorizontalContentAlignment=HorizontalAlignment.Stretch });
            var mode = Combo(Locale.Text("Operation"), modes.Select(m => new Choice(m, Locale.Text(StudioModes[m]))), studioMode);
            AutomationProperties.SetAutomationId(mode,"StudioMode");
            fields.Children.Add(mode);
            mode.SelectionChanged += (_,_) => { if (Selected(mode) != studioMode) { studioMode=Selected(mode); if(studioTool!="lumine2") studioInput=""; studioJob=null; Build(); } };
            if (!ready) fields.Children.Add(Text(Locale.Text("Missing local files") + ": " + string.Join(", ",item["missing"]!.AsArray()),13));
            if(studioMode=="game-play") { BuildGamePanel(fields,form,ready,busy,Build); return; }
            if (studioMode == "launch") {
                var launch = Command(Locale.Text("Open Magnitude"), Symbol.OpenFile, () => {
                    Process.Start(new ProcessStartInfo(magnitude) { UseShellExecute=true, WorkingDirectory=Path.GetDirectoryName(magnitude)! });
                    return Task.CompletedTask;
                });
                launch.IsEnabled = ready; fields.Children.Add(launch); return;
            }
            bool preview = studioTool == "lumine2";
            bool compare = studioMode=="frame-compare";
            bool fileIn = preview || studioMode is "audio-text" or "audio-speech" or "image-text" or "image-sr" or "video-sr";
            bool fileOut = studioMode is "audio-speech" or "image-sr" or "video-sr" or "speak" or "scrape";
            var run = new Button {Content=Locale.Text("Run locally"), Style=(Style)Application.Current.Resources["AccentButtonStyle"]};
            AutomationProperties.SetAutomationId(run, "StudioRun");
            void Enable() => run.IsEnabled = ready && !busy && (fileIn ? File.Exists(studioInput) : !string.IsNullOrWhiteSpace(studioText)) && (!fileOut || Directory.Exists(studioFolder)) && (!preview || !string.IsNullOrWhiteSpace(frameInstruction)) && (!compare || File.Exists(comparisonImage) && !string.Equals(comparisonImage,studioInput,StringComparison.OrdinalIgnoreCase));
            if (fileIn) {
                void AddPicker(bool second) {
                var path = VoicePathField(Locale.Text(second ? "Screenshot B" : compare ? "Screenshot A" : preview ? "Game screenshot" : "Input file"), preview ? "JPG / PNG / WebP" : ""); path.Text=second ? comparisonImage : studioInput;
                fields.Children.Add(VoiceProcessingColumns(path, Command(Locale.Text(preview ? "Choose image" : "Choose file"), Symbol.OpenFile, async () => {
                    var picker = new FileOpenPicker();
                    string[] exts = studioMode switch {
                        "image-text" or "image-sr" or "frame-preview" or "frame-locate" or "frame-keys" or "frame-compare" => [".jpg",".jpeg",".png",".webp"],
                        "video-sr" => [".mp4",".mov",".mkv",".webm"],
                        _ => [".wav",".flac",".mp3",".m4a",".ogg"] };
                    foreach(var ext in exts) picker.FileTypeFilter.Add(ext);
                    InitializeWithWindow.Initialize(picker, WindowNative.GetWindowHandle(this));
                    if (await picker.PickSingleFileAsync() is { } f) {if(second) comparisonImage=f.Path; else studioInput=f.Path; path.Text=f.Path; Enable();}
                }), GridLength.Auto));
                }
                AddPicker(false); if(compare) AddPicker(true);
            } else {
                var inputBox = new TextBox { Header=Locale.Text(studioMode=="scrape" ? "Web address" : "Input text"), Text=studioText,
                    AcceptsReturn=studioMode!="scrape", TextWrapping=TextWrapping.Wrap, MinHeight=studioMode=="scrape" ? 36 : 100, MaxLength=4000 };
                AutomationProperties.SetAutomationId(inputBox,"StudioText");
                fields.Children.Add(inputBox);
                inputBox.TextChanged += (_,_) => {studioText=inputBox.Text; Enable();};
            }
            if (preview) {
                var instruction = new TextBox { Header=Locale.Text(studioMode=="frame-locate" ? "Target name" : "Frame instruction"), Text=frameInstruction,
                    PlaceholderText=Locale.Text(studioMode switch { "frame-locate"=>"Settings button", "frame-keys"=>"Interact with the character", _=>"Move the cursor toward Settings." }), MaxLength=4000,
                    AcceptsReturn=true, MinHeight=64, TextWrapping=TextWrapping.Wrap };
                AutomationProperties.SetAutomationId(instruction,"LumineInstruction");
                fields.Children.Add(instruction);
                instruction.TextChanged += (_,_) => {frameInstruction=instruction.Text; Enable();};
                fields.Children.Add(Text(Locale.Text("Static preview only. No keyboard or mouse input."),13));
            }
            if (studioTool is "seamless" or "gemma" or "robin") {
                var langs = StudioLangs.Where(l=>studioTool!="robin" || l.Key is "eng" or "jpn")
                    .Select(l=>new Choice(l.Key, Locale.Text(l.Value))).ToArray();
                if (studioTool=="seamless" && studioMode=="text") {
                    var src=Combo(Locale.Text("Source language"),langs,studioSource);
                    fields.Children.Add(src); src.SelectionChanged+=(_,_)=>studioSource=Selected(src);
                }
                var dst=Combo(Locale.Text("Output language"),langs,studioTarget);
                studioTarget=Selected(dst); fields.Children.Add(dst); dst.SelectionChanged+=(_,_)=>studioTarget=Selected(dst);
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
                studioSubmitting=true; studioJob=null; renderStudio?.Invoke();
                try {studioJob=await vm.Client.Post(StudioApi+"jobs", new {tool=studioTool, mode=studioMode, text=preview ? frameInstruction : studioText, input_path=studioInput,
                    second_image=compare ? comparisonImage : "", output_dir=studioFolder, source=studioSource,target=studioTarget,scale=int.Parse(studioScale)});}
                finally {studioSubmitting=false; renderStudio?.Invoke();}
                await WatchStudio();
            });
            fields.Children.Add(run); Enable();
            if(studioJob is not { } job) return;
            form.Children.Add(Text(Locale.Status(job["status"]?.ToString()),15));
            if(StudioPending(job)) {
                if(preview && job["stage"]?.ToString() is string stage) {
                    var label=stage switch { "loading"=>"Loading Lumine2 in WSL", "predicting"=>"Predicting the next action",
                        "releasing"=>"Releasing GPU memory", _=>"" };
                    if(label.Length>0) form.Children.Add(Text(Locale.Text(label),13));
                }
                var pct=job["progress"]?.GetValue<int>();
                form.Children.Add(new ProgressBar{IsIndeterminate=pct is null, Value=pct ?? 0});
                var cancel=Command(Locale.Text("Cancel"),Symbol.Cancel,async ()=>{
                    studioJob=await vm.Client.Post(StudioApi+"jobs/"+job["id"]+"/cancel"); renderStudio?.Invoke();});
                cancel.IsEnabled=job["status"]?.ToString()!="cancelling"; form.Children.Add(cancel);
            }
            if(job["error"]?.ToString() is {Length:>0} error) form.Children.Add(Text(error));
            if(job["result"]?.ToString() is {Length:>0} result) form.Children.Add(Text(result,16));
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
                form.Children.Add(Command(Locale.Text("Open result"),Symbol.OpenFile,async ()=>{
                    if(!await Launcher.LaunchFileAsync(await StorageFile.GetFileFromPathAsync(output))) ShowError(Locale.Text("Could not open result"));
                }));
            }
        }
        tool.SelectionChanged+=(_,_)=>{studioTool=Selected(tool); studioMode=""; studioInput=studioText=""; studioJob=null; Build();};
        renderStudio=Build; Build();
        if(StudioPending(studioJob) && !studioWatching) Run(WatchStudio);
    }

    private async Task WatchStudio()
    {
        if(studioWatching || studioJob?["id"]?.ToString() is not { } id) return;
        studioWatching=true;
        try {
            while(StudioPending(studioJob)) {
                await Task.Delay(800,lifetime.Token);
                var next=await vm.Client.Get(StudioApi+"jobs/"+id);
                if(studioJob?["revision"]?.ToString()!=next["revision"]?.ToString()) {studioJob=next; if(paintGame!=null && StudioPending(next)) paintGame(); else renderStudio?.Invoke();}
            }
        } finally {studioWatching=false;}
    }
}
