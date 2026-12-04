param([ValidateSet('Media','Seamless','Firecrawl','Magnitude')][string]$Component = 'Media')
$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    $runtime = Join-Path $PSScriptRoot '02_Models\Runtimes\LocalStudio'
    $asr = Join-Path $PSScriptRoot '04_ASR\FireRed-Runtime\.venv\Scripts\python.exe'
    switch ($Component) {
        'Seamless' {
            & uv pip install --python $asr --target "$runtime\seamless-deps" protobuf==6.33.6
            if ($LASTEXITCODE) { throw 'Installing the private tokenizer dependency failed.' }
        }
        'Media' {
            $py = "$runtime\.venv\Scripts\python.exe"
            $wheel = '02_Models\Runtimes\Kandinsky\python\kandinsky_image_sr-1.1.1-py3-none-any.whl'
            if (!(Test-Path -LiteralPath $wheel) -or !(Test-Path -LiteralPath '03_TTS\Robin\package\pyproject.toml')) { throw 'The local Kandinsky runtime wheel and Robin package are required.' }
            if (!(Test-Path -LiteralPath $py)) {
                & uv venv --python 3.12 "$runtime\.venv"
                if ($LASTEXITCODE) { throw 'Could not create the private environment.' }
            }
            & uv pip install --python $py --index https://download.pytorch.org/whl/cu128 --index-strategy unsafe-best-match 'torch==2.10.0+cu128' 'torchvision==0.25.0+cu128' 'torchaudio==2.10.0+cu128'
            if ($LASTEXITCODE) { throw 'Private CUDA wheels failed; the system driver was not changed.' }
            & uv pip install --python $py $wheel '03_TTS\Robin\package' 'diffusers==0.43.0' 'transformers==5.24.1' 'imageio[ffmpeg]' 'protobuf>=5,<7' sentencepiece
            if ($LASTEXITCODE) { throw 'Could not install the media runtime dependencies.' }
        }
        'Firecrawl' {
            & cargo install --locked --path '06_MCP-Tools\Firecrawl-Local\firecrawl-local-0.1.1' --root '06_MCP-Tools\Firecrawl-Local' --jobs 4
            if ($LASTEXITCODE) { throw 'Firecrawl build failed.' }
        }
        'Magnitude' {
            $base = (Resolve-Path '02_Models\Runtimes\Magnitude').Path
            $setup = Join-Path $base 'magnitude-desktop-windows-x64-0.3.8.exe'
            if ((Get-FileHash -LiteralPath $setup).Hash -ne 'C25878AA508A93A6D82952682850DF2A0E897A19841086737F0A12579122F21A') { throw 'Unexpected installer digest.' }
            $dest = [IO.Path]::GetFullPath((Join-Path $base 'Desktop'))
            if (Test-Path -LiteralPath "$dest\Magnitude.exe") { return }
            if ((Test-Path -LiteralPath $dest) -or (Test-Path -LiteralPath (Join-Path $base '$_12_'))) { throw 'An incomplete extraction exists. Inspect it before retrying.' }
            & 7z x $setup "-o$base" '$_12_\*'
            if ($LASTEXITCODE) { throw 'Could not extract Magnitude.' }
            $src = (Resolve-Path -LiteralPath (Join-Path $base '$_12_')).Path
            if (!$src.StartsWith($base+'\') -or !$dest.StartsWith($base+'\')) { throw 'Unexpected extraction path.' }
            Move-Item -LiteralPath $src -Destination $dest
        }
    }
} finally { Pop-Location }
