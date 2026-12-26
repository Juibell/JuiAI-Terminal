using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media.Imaging;
using Windows.Globalization;
using Windows.Graphics.Imaging;
using Windows.Media.Ocr;
using Windows.Storage;
using Windows.Storage.Pickers;
using WinRT.Interop;

namespace JuiAI.ControlCenter;

public sealed partial class MainWindow
{
    private static readonly Dictionary<string,string> StudioOcrTags = new() {
        ["eng"]="en", ["cmn"]="zh-Hans", ["jpn"]="ja", ["kor"]="ko",
        ["deu"]="de", ["fra"]="fr", ["spa"]="es"
    };

    private static bool SupportsOcr(string language)
    {
        try { return OcrEngine.IsLanguageSupported(new Language(StudioOcrTags[language])); }
        catch (Exception) { return false; }
    }

    private static async Task<string> ReadStudioText(StorageFile input, string source)
    {
        var ocr = OcrEngine.TryCreateFromLanguage(new Language(StudioOcrTags[source]))
            ?? throw new InvalidOperationException(Locale.Text("No local OCR language pack"));
        using var stream = await input.OpenReadAsync();
        if (stream.Size > 12UL*1024*1024)
            throw new InvalidOperationException(Locale.Text("Image exceeds 12 MiB"));
        var decoder = await BitmapDecoder.CreateAsync(stream);
        if ((ulong)decoder.PixelWidth*decoder.PixelHeight > 16_000_000)
            throw new InvalidOperationException(Locale.Text("Image exceeds 16 MP"));

        var longest = Math.Max(decoder.PixelWidth, decoder.PixelHeight);
        double scale = Math.Min((double)OcrEngine.MaxImageDimension/longest, Math.Clamp(1400d/longest,1,3));
        var transform = new BitmapTransform {
            ScaledWidth=Math.Max(1u,(uint)(decoder.PixelWidth*scale)),
            ScaledHeight=Math.Max(1u,(uint)(decoder.PixelHeight*scale)),
            InterpolationMode=BitmapInterpolationMode.Fant
        };
        using var bitmap = await decoder.GetSoftwareBitmapAsync(BitmapPixelFormat.Bgra8, BitmapAlphaMode.Ignore,
            transform, ExifOrientationMode.RespectExifOrientation, ColorManagementMode.DoNotColorManage);
        var result = await ocr.RecognizeAsync(bitmap);
        string text = string.Join(Environment.NewLine, result.Lines.Select(line=>line.Text)).Trim();
        if (source=="cmn")
            text = System.Text.RegularExpressions.Regex.Replace(text,
                @"(?<=[\u3400-\u9fff\u3000-\u303f\uff01-\uff65]) +(?=[\u3400-\u9fff\u3000-\u303f\uff01-\uff65])", "");
        if (text.Length == 0) throw new InvalidOperationException(Locale.Text("No readable text found"));
        if (text.Length > 4000) throw new InvalidOperationException(Locale.Text("Recognized text exceeds 4,000 characters"));
        return text;
    }

    private Button StudioOcrPicker(TextBox input, Action<bool> reading)
    {
        var choose = Command(Locale.Text("Choose image"),Symbol.Pictures,async () =>
        {
            var picker = new FileOpenPicker();
            foreach(var ext in new[]{".jpg",".jpeg",".png",".webp"}) picker.FileTypeFilter.Add(ext);
            InitializeWithWindow.Initialize(picker,WindowNative.GetWindowHandle(this));
            var source = studioSource;
            if(await picker.PickSingleFileAsync() is not { } file || !input.IsLoaded) return;
            if (!string.IsNullOrWhiteSpace(input.Text) && !await Confirm(Locale.Text("Replace recognized text?"),file.Name)) return;
            var before = input.Text;
            reading(true);
            input.IsReadOnly = true;
            try
            {
                var text = await ReadStudioText(file,source);
                if(input.IsLoaded && studioSource==source && input.Text==before && studioMode=="ocr-text")
                    input.Text=text;
            }
            finally { input.IsReadOnly=false; reading(false); }
        });
        AutomationProperties.SetAutomationId(choose,"StudioOcrChoose");
        return choose;
    }

    private static Image StudioTargetPreview(string jpeg)
    {
        using var data = new MemoryStream(Convert.FromBase64String(jpeg));
        using var stream = data.AsRandomAccessStream();
        var bitmap = new BitmapImage();
        bitmap.SetSource(stream);
        var preview = new Image { Source=bitmap, MaxHeight=350, HorizontalAlignment=HorizontalAlignment.Left,
            Stretch=Microsoft.UI.Xaml.Media.Stretch.Uniform };
        AutomationProperties.SetAutomationId(preview, "WebTargetPreview");
        return preview;
    }

    private static string WebSuggestionText(string value)
    {
        if(value is "No valid suggestion" or "No target inside the screenshot") return Locale.Text(value);
        int divider=value.IndexOf("   ·   X ", StringComparison.Ordinal);
        if(divider<=0) return value;
        var action=value[..divider] switch {
            "left_click"=>"Left click", "right_click"=>"Right click",
            "double_click"=>"Double click", "scroll"=>"Scroll", "target"=>"Target",
            _=>null
        };
        return action==null ? value : Locale.Text(action)+value[divider..];
    }
}
