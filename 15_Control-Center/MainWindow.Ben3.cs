using System.Runtime.InteropServices;
using System.Runtime.InteropServices.WindowsRuntime;
using Microsoft.UI.Xaml;
using Microsoft.UI.Xaml.Automation;
using Microsoft.UI.Xaml.Controls;
using Microsoft.UI.Xaml.Media;
using Microsoft.UI.Xaml.Media.Imaging;
using Windows.Graphics.Imaging;
using Windows.Storage;
using Windows.Storage.Pickers;
using WinRT.Interop;

namespace JuiAI.ControlCenter;

public sealed partial class MainWindow
{
    private StackPanel Ben3Result(string output, Button open)
    {
        var preview = new Image { Stretch = Stretch.Uniform };
        AutomationProperties.SetName(preview, Locale.Text("Transparent PNG preview"));
        AutomationProperties.SetAutomationId(preview, "Ben3Preview");
        var stage = new Grid { Height = 280, Visibility = Visibility.Collapsed };
        stage.Children.Add(new Image { Source = Ben3Checkerboard(), Stretch = Stretch.UniformToFill });
        stage.Children.Add(preview);
        var status = Text("", 13);
        status.Visibility = Visibility.Collapsed;
        var save = Command(Locale.Text("Save PNG as…"), Symbol.Save, async () =>
        {
            var original = await StorageFile.GetFileFromPathAsync(output);
            var picker = new FileSavePicker
            {
                SuggestedStartLocation = PickerLocationId.PicturesLibrary,
                SuggestedFileName = Path.GetFileNameWithoutExtension(output)
            };
            picker.FileTypeChoices.Add("PNG", new List<string> { ".png" });
            InitializeWithWindow.Initialize(picker, WindowNative.GetWindowHandle(this));
            if (await picker.PickSaveFileAsync() is not { } destination) return;
            if (!string.Equals(original.Path, destination.Path, StringComparison.OrdinalIgnoreCase))
                await original.CopyAndReplaceAsync(destination);
            ShowInfo(Locale.Format("PNG saved to {0}", destination.Path));
        });
        AutomationProperties.SetAutomationId(save, "Ben3SavePng");
        var panel = Stack(Text(Locale.Text("Transparent PNG preview"), 16), stage, status, Row(open, save));
        panel.Loaded += LoadPreview;
        return panel;

        async void LoadPreview(object sender, RoutedEventArgs args)
        {
            panel.Loaded -= LoadPreview;
            try
            {
                var file = await StorageFile.GetFileFromPathAsync(output);
                using var stream = await file.OpenAsync(FileAccessMode.Read);
                var decoder = await BitmapDecoder.CreateAsync(stream);
                var bitmap = new BitmapImage();
                if (decoder.PixelWidth >= decoder.PixelHeight)
                    bitmap.DecodePixelWidth = (int)Math.Min(decoder.PixelWidth, 900);
                else
                    bitmap.DecodePixelHeight = (int)Math.Min(decoder.PixelHeight, 900);
                stream.Seek(0);
                await bitmap.SetSourceAsync(stream);
                preview.Source = bitmap;
                stage.Visibility = Visibility.Visible;
            }
            catch (Exception error) when (error is IOException or UnauthorizedAccessException or COMException or ArgumentException)
            {
                status.Text = Locale.Text("Could not display the PNG preview.");
                status.Visibility = Visibility.Visible;
            }
        }
    }

    private static WriteableBitmap Ben3Checkerboard()
    {
        const int width = 640, height = 320, tile = 16;
        var bitmap = new WriteableBitmap(width, height);
        var pixels = new byte[width * height * 4];
        for (int y = 0; y < height; y++)
        {
            for (int x = 0; x < width; x++)
            {
                int offset = (y * width + x) * 4;
                byte shade = (x / tile + y / tile) % 2 == 0 ? (byte)222 : (byte)172;
                pixels[offset] = pixels[offset + 1] = pixels[offset + 2] = shade;
                pixels[offset + 3] = 255;
            }
        }
        using var target = bitmap.PixelBuffer.AsStream();
        target.Write(pixels);
        bitmap.Invalidate();
        return bitmap;
    }
}
