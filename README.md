<img src="15_Control-Center/Assets/JuiAI-Terminal.png" width="80" height="80" alt="JuiAI Terminal icon">

# JuiAI Terminal

**English** · [简体中文](README.zh-CN.md)

JuiAI Terminal is a native Windows desktop app for working with AI models and agents. Connect a model you already run, or add an API provider, then use the same window to chat, manage workspace memory, test speech and vision models, and review tool requests.

## Install on Windows

1. Download **JuiAI-Terminal** for Windows x64 from the [latest release](https://github.com/Juibell/JuiAI-Terminal/releases/latest). Choose the Windows release ZIP under **Assets**.
2. Extract the entire ZIP to a writable folder. Keep the launcher, router and desktop app together.
3. Double-click **`JuiAI-Terminal.exe`** in the extracted folder. On first launch, setup prepares Python 3.12 and installs the locked router dependencies. Allow internet access for this step. The ZIP includes the compiled WinUI 3 app and its .NET runtime. To see startup messages in a terminal, run `JuiAI-Terminal.cmd`.

## Display language

The app opens in English on a fresh installation. Choose **Settings → General and diagnostics → Display language → 简体中文** to switch. To switch back, choose **设置 → 常规与诊断 → 显示语言 → English**. The app remembers your language.

The sidebar has four work areas: **Conversations**, **Workspace**, **Models and agents**, and **Audio studio**. Settings stays at the bottom. Each area remembers its last tab until you close the app. A normal launch opens Chat; `Start-JuiAI.ps1 -Midi` opens MIDI Process directly.

Closing the window or stopping the controller does not cancel tasks. While chat, speech, MIDI, agent work or maintenance is pending or running, the app stays open. Wait for completion or cancel the task on its own page, then close again. The controller stop script uses the same idle check.

## Connect your first model

1. In **Models and agents**, open **Models and connections → Provider connections → Add connection**. Choose the protocol, enter the endpoint URL and supply an API key if your provider requires one. For a local OpenAI-compatible server, use its loopback URL with the API base path, for example `http://127.0.0.1:1234/v1`.
2. Under **Model profile**, choose **Add model profile**. Select the connection, enter the model ID or use **List models**, then select the capabilities the model supports.
3. Under **Model assignments**, choose the profile as the **Main model** and select **Save model assignments**.
4. Open **Chat** and send a message. To test one capability in isolation, select **Test model** on its profile.

## What you can do

| Area | Use it to |
| --- | --- |
| Chat and history | Start conversations, revisit earlier messages and work with attachments. |
| Models and connections | Manage providers and assign separate models for chat, reasoning, vision or speech. |
| Workspace and memory | Select a working folder and maintain the memories available to that workspace. |
| Agents and tools | Inspect agent status and review tool requests. Optional agent integrations use separately installed runtimes. |
| Search and voice | Configure a search service, test endpoints, transcribe audio and compare speech samples. |
| Audio processing | Run vocal isolation or stem separation when the corresponding local tools and models are available. |
| MIDI Process | Transcribe local music into multitrack MIDI with Dettato. Select the audio and an output folder, then start transcription. |

Dettato is optional. Run `02_Models/Dettato/Install-Dettato.ps1` once to install its isolated CPU environment and weights. Processing is offline; inputs below 40 kHz skip drum transcription. Use `Start-JuiAI.ps1 -Midi` to open this page directly.

Model weights, agent engines and optional audio tools are separate installations. A configured text provider is sufficient for chat. The desktop app communicates with a loopback service. Provider keys saved through the app use Windows Data Protection for the current user. Local settings, history and credentials created after installation belong to that copy of the app.

## Build from source

Install the x64 .NET 10 SDK specified in [global.json](https://github.com/Juibell/JuiAI-Terminal/blob/main/15_Control-Center/global.json), then run the following commands from the repository root in PowerShell.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\Build-ControlCenter.ps1
.\JuiAI-Terminal.cmd
```

The [WinUI client](https://github.com/Juibell/JuiAI-Terminal/tree/main/15_Control-Center) contains the desktop views, service client and client checks. The [Python router](https://github.com/Juibell/JuiAI-Terminal/tree/main/05_Agent-Router) contains the local API, provider adapters, workspace storage, tests and locked dependencies.
