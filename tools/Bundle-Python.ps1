param([Parameter(Mandatory)][string]$Source,[Parameter(Mandatory)][string]$Router,[Parameter(Mandatory)][string]$Scratch,[string]$RuntimeArchive)
$ErrorActionPreference='Stop'
$version='3.12.14'
$dist=Join-Path $Scratch 'cpython'
$dest=Join-Path $Router 'python'
$site=Join-Path $dest 'Lib\site-packages'
$requirements=Join-Path $Scratch 'router-requirements.txt'
if (Test-Path -LiteralPath $dest) { throw 'The Python staging directory must be new.' }
if ($RuntimeArchive) {
    # Only reuse the signed-off Python subtree, never previous app files or local state.
    if ((Get-FileHash -LiteralPath $RuntimeArchive).Hash -ne 'B53EF7832F10615BD86965114999305A635E606112F28A99652468AF23CDE378') {
        throw 'Runtime archive is not the verified Windows x64 v0.3.0 asset.'
    }
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $zip = [IO.Compression.ZipFile]::OpenRead((Resolve-Path -LiteralPath $RuntimeArchive).Path)
    try {
        $prefix = 'JuiAI-Terminal/05_Agent-Router/'
        foreach ($name in 'uv.lock','pyproject.toml') {
            $reader = [IO.StreamReader]::new($zip.GetEntry($prefix+$name).Open())
            try { $prior = $reader.ReadToEnd() } finally { $reader.Dispose() }
            $actual = [IO.File]::ReadAllText((Join-Path $Source $name))
            if ($prior.Replace([string][char]13,'') -cne $actual.Replace([string][char]13,'')) {throw "Rebuild Python after changing $name."}
        }
        foreach ($item in $zip.Entries) {
            if (!$item.FullName.StartsWith($prefix+'python/') -or !$item.Name) {continue}
            $target = [IO.Path]::GetFullPath((Join-Path $Router $item.FullName.Substring($prefix.Length)))
            if (!$target.StartsWith($dest+'\',[StringComparison]::OrdinalIgnoreCase)) {throw 'Invalid Python path'}
            [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($target))
            [IO.Compression.ZipFileExtensions]::ExtractToFile($item,$target,$false)
        }
    } finally { $zip.Dispose() }
    & (Join-Path $dest 'python.exe') -B -c "import sys, fastapi, uvicorn, litellm, numpy, onnxruntime, win32crypt, sounddevice; assert sys.flags.isolated and sys.version_info[:3] == (3,12,14)"
    if ($LASTEXITCODE) {throw 'Cached runtime import check failed.'}
    Set-Content -LiteralPath (Join-Path $Router 'bundled-python.txt') -Value $version -Encoding ascii
    return
}
& uv --no-config python install --install-dir $dist --no-bin "cpython-$version-windows-x86_64-none"
if ($LASTEXITCODE) { throw 'Could not obtain clean redistributable CPython.' }
$base=Join-Path $dist "cpython-$version-windows-x86_64-none"
[void][IO.Directory]::CreateDirectory($dest)
foreach ($name in @('python.exe','pythonw.exe','python3.dll','python312.dll','vcruntime140.dll','vcruntime140_1.dll','LICENSE.txt','DLLs','Lib','tcl')) {
    Copy-Item -LiteralPath (Join-Path $base $name) -Destination $dest -Recurse
}
& uv --no-config export --project $Source --locked --no-dev --no-emit-project --no-header -o $requirements | Out-Null
if ($LASTEXITCODE) { throw 'Locked dependency export failed.' }
$py=Join-Path $dest 'python.exe'
& uv --no-config pip install --python $py --target $site --only-binary :all: --require-hashes --link-mode copy -r $requirements
if ($LASTEXITCODE) { throw 'Installing verified runtime wheels failed.' }
# The application imports these wheels; generated console-script wrappers are not portable.
foreach ($rel in @('Lib\site-packages\bin','Lib\site-packages\Scripts','Lib\test','Lib\idlelib\idle_test')) {
    $path=Join-Path $dest $rel
    if (Test-Path -LiteralPath $path) {
        $resolved=(Resolve-Path -LiteralPath $path).ProviderPath
        if (!$resolved.StartsWith(([IO.Path]::GetFullPath($dest)+'\'),[StringComparison]::OrdinalIgnoreCase)) {throw 'Invalid staging path'}
        Remove-Item -LiteralPath $resolved -Recurse -Force
    }
}
# Isolate imports from PATH, PYTHONPATH, user site and Python registry entries.
[IO.File]::WriteAllLines((Join-Path $dest 'python312._pth'),[string[]]@('.','DLLs','Lib','Lib\site-packages','..','import site'),[Text.Encoding]::ASCII)
& $py -B -c "import sys, fastapi, uvicorn, litellm, numpy, onnxruntime, win32crypt, sounddevice; assert sys.flags.isolated and sys.version_info[:3] == (3,12,14)"
if ($LASTEXITCODE) {throw 'Bundled interpreter import check failed.'}
Set-Content -LiteralPath (Join-Path $Router 'bundled-python.txt') -Value $version -Encoding ascii
