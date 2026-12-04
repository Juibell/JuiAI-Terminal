using System.Runtime.InteropServices;
using System.Text.Json.Nodes;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Controls;
using Windows.Storage.Pickers;
using WinRT.Interop;

namespace JuiAI.ControlCenter;

public sealed partial class MainWindow
{
    private string gameWindowId="", gameGoal="", editedGoal="";
    private bool gameMic, gameTunnel;
    [DllImport("user32.dll")] private static extern bool SetForegroundWindow(nint hwnd);

    private void BuildGamePanel(StackPanel fields, StackPanel form, bool ready, bool busy, Action rebuild)
    {
        string T(string s)=>Locale.Text(s);
        if (!busy) {
            var windows=new ComboBox {Header=T("Open game window"),HorizontalAlignment=HorizontalAlignment.Stretch,IsEnabled=false,
                PlaceholderText=T("Select a running game")};
            AutomationProperties.SetAutomationId(windows,"LumineGameWindow");
            var hint=Text("",13);
            var entries=new StackPanel {Spacing=8};
            var library=new Expander {Header=T("Game library"),HorizontalAlignment=HorizontalAlignment.Stretch,
                HorizontalContentAlignment=HorizontalAlignment.Stretch,Content=entries};
            AutomationProperties.SetAutomationId(library,"LumineLibrary");
            var goal=new TextBox {Header=T("Game objective"),Text=gameGoal,PlaceholderText=T("Continue the main story"),
                MaxLength=4000,AcceptsReturn=true,TextWrapping=TextWrapping.Wrap};
            var mic=new CheckBox {Content=T("Listen for game commands (local microphone)"),IsChecked=gameMic};
            var tunnel=new CheckBox {Content=T("Use my dedicated SSH tunnel (WSL localhost:18080)"),IsChecked=gameTunnel};
            var run=new Button {Content=T("Start game control"), Style=(Style)Application.Current.Resources["AccentButtonStyle"]};
            AutomationProperties.SetAutomationId(run,"LumineStartGame");
            async Task Register(string path) {
                if(!await Confirm(T("Register this game file?"),path+"\n\n"+T("This remembers the installation. It does not launch it or grant control."))) return;
                await vm.Client.Post(StudioApi+"game/library",new {path});
                await Refresh();
            }
            async Task PickGame() {
                var picker=new FileOpenPicker();
                picker.FileTypeFilter.Add(".exe");
                InitializeWithWindow.Initialize(picker,WindowNative.GetWindowHandle(this));
                if(await picker.PickSingleFileAsync() is {} file) await Register(file.Path);
            }
            var add=Command(T("Add game file"),Symbol.Add,PickGame);
            AutomationProperties.SetAutomationId(add,"LumineAddGame");
            async Task Refresh() {
                var catalog=await vm.Client.Get(StudioApi+"game/windows");
                var items=catalog["items"]!.AsArray().OfType<JsonObject>().ToList();
                var saved=catalog["library"]!.AsArray().OfType<JsonObject>().ToList();
                var candidates=catalog["candidates"]!.AsArray().OfType<JsonObject>().ToList();
                entries.Children.Clear();
                foreach(var e in saved) {
                    var path=e["path"]!.ToString();
                    var state=e["status"]!.ToString();
                    var label=state switch {"adapted"=>"Lumine2 profile available","changed"=>"File changed · confirm again",
                        "missing"=>"File not found",_=>"Not adapted · library only"};
                    var meta=new StackPanel {Spacing=2};
                    meta.Children.Add(Text(e["name"]+" · "+T(label))); meta.Children.Add(Text(path,12));
                    var buttons=Row(Icon(Symbol.Remove,T("Remove from library"),async ()=>{
                        if(!await Confirm(T("Remove from library?"),path)) return;
                        await vm.Client.Delete(StudioApi+"game/library/"+e["id"]); await Refresh();
                    }));
                    if(state=="changed") buttons.Children.Add(Icon(Symbol.Refresh,T("Confirm updated file"),()=>Register(path)));
                    entries.Children.Add(VoiceProcessingColumns(meta,buttons,GridLength.Auto));
                }
                foreach(var w in candidates.DistinctBy(w=>w["path"]!.ToString(),StringComparer.OrdinalIgnoreCase)) {
                    var path=w["path"]!.ToString();
                    if(saved.Any(e=>string.Equals(path,e["path"]?.ToString(),StringComparison.OrdinalIgnoreCase))) continue;
                    var label=Text(w["title"]+" · "+T("Detected · not registered")+"\n"+path);
                    entries.Children.Add(VoiceProcessingColumns(label,Command(T("Register"),Symbol.Add,()=>Register(path)),GridLength.Auto));
                }
                if(entries.Children.Count==0) entries.Children.Add(Text(T("No games registered"),13));
                windows.Items.Clear();
                foreach(var w in items) windows.Items.Add(new ComboBoxItem {Content=w["title"]+" · "+w["exe"],Tag=w});
                windows.SelectedItem=windows.Items.OfType<ComboBoxItem>().FirstOrDefault(x=>(x.Tag as JsonObject)?["id"]?.ToString()==gameWindowId);
                if(windows.SelectedItem==null && windows.Items.Count==1) windows.SelectedIndex=0;
                hint.Text=items.Count!=0 ? "" : candidates.Count!=0 ? T("Review the detected installation in the game library.")
                    : T("No registered, supported game is open.");
                if(candidates.Count!=0 && items.Count==0) library.IsExpanded=true;
                mic.IsEnabled=catalog["voice_ready"]?.GetValue<bool>()==true;
                windows.IsEnabled=true;
                if(!mic.IsEnabled) mic.IsChecked=false;
                EnableGame();
            }
            JsonObject? Window()=> (windows.SelectedItem as ComboBoxItem)?.Tag as JsonObject;
            void EnableGame()=>run.IsEnabled=ready && Window()!=null && !string.IsNullOrWhiteSpace(goal.Text);
            windows.SelectionChanged+=(_,_)=>{ if(Window() is {} w) gameWindowId=w["id"]!.ToString(); EnableGame(); };
            goal.TextChanged+=(_,_)=>{gameGoal=goal.Text;EnableGame();};
            mic.Click+=(_,_)=>gameMic=mic.IsChecked==true;
            tunnel.Click+=(_,_)=>gameTunnel=tunnel.IsChecked==true;
            run.Click+=(_,_)=>Run(async ()=>{
                if(studioSubmitting || StudioPending(studioJob) || Window() is not {} w) return;
                var target=w["id"]!.ToString(); var objective=goal.Text.Trim(); bool listen=mic.IsChecked==true, forwarded=tunnel.IsChecked==true;
                var info=Locale.Format("Game: {0}\nObjective: {1}\nVoice commands: {2}\nInference: {3}\nF8 stops the session. Switching windows pauses input.",
                    w["title"]+"\n"+w["path"],objective,T(listen?"On":"Off"),T(forwarded?"Dedicated SSH tunnel":"This computer"));
                if(!await Confirm(T("Allow autonomous game control?"),info)) return;
                studioSubmitting=true;studioJob=null;editedGoal="";rebuild();
                try {
                    var request=new {tool="lumine2",mode="game-play",text=objective,game_window=target,game_voice=listen,forwarded};
                    var arm=await vm.Client.Post(StudioApi+"game/arm",request);
                    studioJob=await vm.Client.Post(StudioApi+"jobs",new {request.tool,request.mode,request.text,request.game_window,request.game_voice,request.forwarded, consent=arm["consent"]!.ToString()});
                    SetForegroundWindow((nint)w["hwnd"]!.GetValue<long>());
                } finally {studioSubmitting=false;rebuild();}
                await WatchStudio();
            });
            fields.Children.Add(VoiceProcessingColumns(windows,Command(T("Refresh"),Symbol.Refresh,Refresh),GridLength.Auto));
            fields.Children.Add(hint);
            fields.Children.Add(VoiceProcessingColumns(library,add,GridLength.Auto));
            fields.Children.Add(goal);fields.Children.Add(mic);fields.Children.Add(tunnel);
            fields.Children.Add(Text(T("Voice: “Game command, …” or “Game command, stop”. F8 always stops active play."),13));
            fields.Children.Add(run);EnableGame();Run(Refresh);
        }
        if(studioJob is not {} job) return;
        var status=Text("",15);form.Children.Add(status);
        void Paint() {
            if(studioJob is not {} j) return;
            string state=j["stage"]?.ToString() switch {"loading"=>"Loading Lumine2 in WSL","waiting-focus"=>"Waiting for the game to return to the foreground",
                "playing"=>"Playing","releasing"=>"Releasing GPU memory",_=>j["status"]?.ToString()??""};
            status.Text=Locale.Format("{0} · Steps: {1}",T(state),j["steps"]?.ToString()??"0")
                +(j["goal"] is {} g?"\n"+T("Current objective")+": "+g:"")
                +(j["voice_error"] is {} e?"\n"+T("Microphone unavailable")+": "+e:"");
        }
        Paint();
        if(StudioPending(job)) {
            paintGame=Paint;
            var change=new TextBox {Header=T("New objective"),Text=editedGoal,MaxLength=4000};
            change.TextChanged+=(_,_)=>editedGoal=change.Text;
            form.Children.Add(change);
            form.Children.Add(Row(Command(T("Change objective"),Symbol.Edit,async ()=>{
                if(string.IsNullOrWhiteSpace(change.Text)) return;
                await vm.Client.Post(StudioApi+"jobs/"+job["id"]+"/goal",new{goal=change.Text.Trim()}); change.Text="";
            }), Command(T("Stop game control"),Symbol.Stop,async ()=>{
                await vm.Client.Post(StudioApi+"jobs/"+job["id"]+"/cancel");
            })));
        } else if(job["error"]?.ToString() is {Length:>0} error) form.Children.Add(Text(error));
        else if(job["result"]?.ToString() is {Length:>0} result) form.Children.Add(Text(T(result)));
    }
}
