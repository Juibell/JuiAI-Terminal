<img src="15_Control-Center/Assets/JuiAI-Terminal.png" width="80" height="80" alt="JuiAI Terminal icon">

# JuiAI Terminal

**English** · [简体中文](README.zh-CN.md)

JuiAI Terminal is a native Windows desktop app for working with AI models and agents. Connect a model you already run, or add an API provider, then use the same window to chat, manage workspace memory, test speech and vision models, and review tool requests.

## New in 0.4.0

**Settings → Search and voice → Voice and devices** adds chat recognition routing. The default follows the bound recognizer. For the supported local pair, Speed prefers Cohere Transcribe 2, Quality uses FireRedASR2-LLM, and Automatic favors Cohere for clips up to 12 seconds or under resource pressure. Explicit workspace bindings, other recognizers and API connections stay fixed. A failed recognition is not replayed. Recognition history is session-only and contains timings, not audio or transcripts.

**Models and agents → Model resources** shows queue order, wait times, sampled process memory and eligible cancellation controls. CPU preparation is optional. Local tools and models need their own compatible runtimes and weights; the portable package contains the desktop app and controller, not third-party AI installations or keys. Review tool permissions before granting access to a workspace. Limited approval-free actions can be turned off under Tools and approvals.

## Install on Windows

1. Download **JuiAI-Terminal** for Windows x64 from the [latest release](https://github.com/Juibell/JuiAI-Terminal/releases/latest). Choose the Windows release ZIP under **Assets**.
2. Extract the entire ZIP to a writable folder. Keep the launcher, router and desktop app together.
3. Double-click **`JuiAI-Terminal.exe`**. The Windows x64 release includes its own CPython 3.12, locked backend dependencies, WinUI and .NET runtime. First launch creates local settings and opens the app without downloading a runtime. Do not download GitHub's **Source code (zip)** for this workflow. Connect your own model or provider to chat; optional agents, engines and weights are not bundled.

## Display language

**Local inference:** open **Models and agents → Local runner**, or run `Start-JuiAI.ps1 -Studio`. Select a tool and operation, choose its input and output folder, then run or cancel the job. Gemma handles text, audio and image translation; Seamless also translates speech to speech. The runner supports Robin TTS, Kandinsky image/video upscaling, a single explicit Firecrawl URL and launching Magnitude. These do not change chat model bindings. Model weights and optional engines are not included in the release. With the official assets already in place, `Install-LocalStudio.ps1 -Component Media|Seamless|Firecrawl|Magnitude` prepares one component at a time (choose one name). Firecrawl's cloud fallback is off; private or fake-IP DNS addresses may be refused.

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

## Lumine2 game control

**First use:** In **Game library**, review a detected installation's full path or choose **Add game file** and select the actual game executable (not its launcher or a shortcut). Registration persists across restarts, does not launch the game and never grants unattended start. A filename selects a known model profile; it does not authenticate the publisher. Control requires a registered path, matching file fingerprint and supported profile. A different installation with the same name, an updated file pending confirmation, or an unadapted library entry cannot be controlled. Removing an entry never deletes the game.

Open a supported game in windowed or borderless mode: Genshin Impact, Cyberpunk 2077 or Marvel's Spider-Man 2. In **Models & Agents > Local runner > Lumine2 FP8 (SASH) > Autonomous game session**, choose the window, enter a goal and confirm **Start game control**. After registration, you do not need to select the executable again or supply screenshots. The session reads successive frames from that window and sends supported inputs to the same window only. Switching away pauses input; refocusing resumes. F8 or **Stop game control** ends it. Each session is limited to 30 minutes or 900 steps. Games that reject window messages may not respond; the tool does not bypass game protections or guarantee quest completion.

To change goals hands-free, enable **Listen for game commands** before starting and say “Game command, explore the map instead” or “Game command, stop”. The optional microphone uses local CPU recognition; you can also change goals in the panel. Older predictions are discarded when the goal changes. For tests without a game, choose one of the four screenshot operations: predict an action, locate a target, suggest keys or compare two images. None sends input.

`Start-JuiAI.ps1 -Lumine` opens the panel. It reuses the sibling `Lumine2-Transfer/models/Lumine2` and `~/lumine2-fp8-trial` in WSL2 (`Ubuntu-26.04` by default, configurable via `JUI_LUMINE_DISTRO`). Local 32K FP8 and a game may not fit together on a 16 GiB GPU. To use a second machine, start a dedicated official FP8 SASH server there; from the configured WSL distribution forward its loopback listener, for example `ssh -N -L 127.0.0.1:18080:127.0.0.1:8000 user@model-host` (replace 8000 with its actual port). Selecting the tunnel explicitly sends game frames and objectives to that host and resets its session history, not its process. Microphone recognition stays local. No automatic network fallback.

## Build from source

Install the x64 .NET 10 SDK specified in [global.json](https://github.com/Juibell/JuiAI-Terminal/blob/main/15_Control-Center/global.json), then run the following commands from the repository root in PowerShell.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\Build-ControlCenter.ps1
.\JuiAI-Terminal.cmd
```

The [WinUI client](https://github.com/Juibell/JuiAI-Terminal/tree/main/15_Control-Center) contains the desktop views, service client and client checks. The [Python router](https://github.com/Juibell/JuiAI-Terminal/tree/main/05_Agent-Router) contains the local API, provider adapters, workspace storage, tests and locked dependencies.
