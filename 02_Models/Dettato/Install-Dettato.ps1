$ErrorActionPreference = 'Stop'
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    uv --no-config venv --python 3.12 (Join-Path $PSScriptRoot '.venv')
    if ($LASTEXITCODE) { throw 'Cannot create Dettato environment' }
}
uv --no-config pip install --python $python --torch-backend cpu 'torch==2.11.0' 'dettato==2.0.1'
if ($LASTEXITCODE) { throw 'Cannot install Dettato' }
$models = @(
    @('dettato','a0d1e354d282c4ed458b83b287065587979b053e','696d22c5341c6e3df1bdb5670cb7945b65aa36f06811dfa5dfe73dc06cd53be5'),
    @('dettato-evidence','5633f28ee330a48bc31bdd3f9f98bb1a71206141','25f06767a6ad72a9d409701b11ae500bd54622b3d7ddde8dd51152a148a3833a'),
    @('dettato-grouper','5a94cea2329f53228d7bcf1fd6a9f8d9778cc75b','4d46f18dc59201d4392b5ee31a3e0640ea89268cf1fa7b8b087dcd910193e07c'),
    @('dettato-drums','97801f2328e32e4c87b12586aa81121f62cacacb','fbdf6243f721dc2e445270671a9361104028d331b6b9d4641ce24102cdef9613')
)
foreach ($entry in $models) {
    $name,$revision,$sha = $entry
    $folder = Join-Path $PSScriptRoot "weights\$name"
    [void][IO.Directory]::CreateDirectory($folder)
    foreach ($file in 'config.json','model.safetensors') {
        $dest = Join-Path $folder $file
        if ($file -eq 'model.safetensors' -and (Test-Path -LiteralPath $dest) -and (Get-FileHash -LiteralPath $dest).Hash -eq $sha) { continue }
        curl.exe -fsSL --retry 2 --connect-timeout 15 --max-time 180 -o "$dest.part" "https://huggingface.co/kobimusic/$name/resolve/$revision/$file"
        if ($LASTEXITCODE) { throw "Download failed: $name/$file" }
        if ($file -eq 'model.safetensors' -and (Get-FileHash -LiteralPath "$dest.part").Hash -ne $sha) { throw "Invalid weight: $name" }
        if ($file -eq 'config.json') { Get-Content -LiteralPath "$dest.part" -Raw | ConvertFrom-Json | Out-Null }
        Move-Item -LiteralPath "$dest.part" -Destination $dest -Force
    }
    Write-Output "$name ready"
}
