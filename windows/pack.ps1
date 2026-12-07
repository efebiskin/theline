# Packs the program files of The Line into one zip for build.cmd, which embeds it into the exe.
# Files: `git ls-files` of the repository minus app/mac/, windows/, dot-files and *.command (the Mac start script).
# Without git (a plain copy of the folder) it falls back to the fixed list below. Only what ships with Windows is used
# (.NET System.IO.Compression); nothing is downloaded or installed.
# The zip also holds MANIFEST.txt: a first line "the-line <version>", then one "<sha256> <path>" line per file. The exe
# compares an installed program folder with it and extracts again when anything differs.
#
# -Python <folder> (optional, build.cmd --python <folder>): every file of that folder (the Windows "embeddable package"
# of Python) also goes into the zip under python/, with its MANIFEST.txt lines, so the installed exe runs on a PC
# without Python (the exe uses <program folder>\python\python.exe first). Checked before anything is packed:
#   - python.exe is there;
#   - every .exe, .dll and .pyd has a Valid Authenticode signature from the Python Software Foundation; the only
#     exception is the Visual C++ runtime Python ships (vcruntime140.dll, vcruntime140_1.dll), which must be Valid and
#     signed by Microsoft Corporation;
#   - every other file is .zip, ._pth, .txt or .cat (not code; listed as allowed without a signature); anything else
#     stops the build;
#   - exactly one python3XY._pth with its python3XY.zip next to it.
# The ._pth is not copied: the packed one is written here (the source folder is only read). It lists python3XY.zip,
# "." and "..": ".." (relative to the ._pth, so the program folder) puts server.py's neighbours (accounts.py,
# keystore.py, local_tools.py, voice.py) on sys.path, which embedded Python does not do by itself while a ._pth exists.
# "import site" stays commented out: no site-packages, no user site.
param([Parameter(Mandatory = $true)][string]$Root, [Parameter(Mandatory = $true)][string]$Zip,
      [Parameter(Mandatory = $true)][string]$Version, [string]$Python = '')
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem

$files = @()
$how = 'fixed list'
try {
    $out = & git -C $Root ls-files 2>$null
    if ($LASTEXITCODE -eq 0 -and $out) { $files = @($out); $how = 'git ls-files' }
} catch { }
if ($files.Count -eq 0) {
    $files = @('server.py', 'index.html', 'accounts.py', 'keystore.py', 'linecrypt.py', 'local_tools.py', 'phone_bridge.py', 'qr.py', 'relay_sync.py', 'voice.py', 'README.md')
    if (Test-Path (Join-Path $Root 'tools')) {
        $files += @(Get-ChildItem (Join-Path $Root 'tools') -Filter '*.py' -File | ForEach-Object { 'tools/' + $_.Name })
    }
}
$keep = @()
foreach ($f in $files) {
    $p = $f.Replace('\', '/')
    if ($p.StartsWith('app/mac/') -or $p.StartsWith('windows/') -or $p.EndsWith('.command')) { continue }
    if (($p.Split('/') | Where-Object { $_.StartsWith('.') }).Count -gt 0) { continue }
    if (-not (Test-Path -LiteralPath (Join-Path $Root $p) -PathType Leaf)) { continue }
    $keep += $p
}
foreach ($must in @('server.py', 'index.html')) {
    if ($keep -notcontains $must) { throw "pack: $must is missing in $Root" }
}
$keep = $keep | Sort-Object

# ---- the optional Python folder: checked completely before the zip is written
$pyFiles = @()          # @{ Rel = 'python/...'; Full = <path> or $null; Bytes = <byte[]> or $null }
if ($Python) {
    if (-not (Test-Path -LiteralPath $Python -PathType Container)) { throw "pack: the Python folder $Python does not exist" }
    $pyRoot = (Get-Item -LiteralPath $Python).FullName.TrimEnd('\')
    if (-not (Test-Path -LiteralPath (Join-Path $pyRoot 'python.exe') -PathType Leaf)) { throw "pack: there is no python.exe in $pyRoot" }
    if (@($keep | Where-Object { $_.StartsWith('python/') }).Count -gt 0) { throw "pack: the repository already has files under python/; they would clash with the bundled Python" }
    $code = @('.exe', '.dll', '.pyd')
    $data = @('.zip', '._pth', '.txt', '.cat')
    $vcRuntime = @('vcruntime140.dll', 'vcruntime140_1.dll')
    $bad = @(); $psf = @(); $ms = @(); $allowed = @(); $pth = @()
    foreach ($f in @(Get-ChildItem -LiteralPath $pyRoot -Recurse -File -Force | Sort-Object FullName)) {
        $rel = $f.FullName.Substring($pyRoot.Length).TrimStart('\').Replace('\', '/')
        $ext = $f.Extension.ToLowerInvariant()
        if ($code -contains $ext) {
            $sig = Get-AuthenticodeSignature -LiteralPath $f.FullName
            $subject = ''
            if ($sig.SignerCertificate) { $subject = $sig.SignerCertificate.Subject }
            $valid = ($sig.Status -eq [System.Management.Automation.SignatureStatus]::Valid)
            if ($valid -and $subject -match 'O=Python Software Foundation(,|$)') { $psf += $rel }
            elseif ($valid -and ($vcRuntime -contains $f.Name.ToLowerInvariant()) -and $rel -notlike '*/*' -and $subject -match 'O=Microsoft Corporation(,|$)') { $ms += $rel }
            else { $bad += ("{0}: signature {1}{2}" -f $rel, $sig.Status, $(if ($subject) { ', signer ' + $subject } else { ', no signer' })) }
        }
        elseif ($data -contains $ext) {
            $allowed += $rel
            if ($ext -eq '._pth') { $pth += $f }
        }
        else { $bad += ("{0}: not an allowed file type (code must be .exe/.dll/.pyd and signed; other files only .zip/._pth/.txt/.cat)" -f $rel) }
        $pyFiles += @{ Rel = 'python/' + $rel; Full = $f.FullName; Bytes = $null }
    }
    if ($bad.Count -gt 0) {
        throw ("pack: the Python folder $pyRoot is refused, nothing was built:`n  " + ($bad -join "`n  "))
    }
    if ($pth.Count -ne 1 -or $pth[0].DirectoryName.TrimEnd('\') -ne $pyRoot -or $pth[0].Name -notmatch '^(python3\d+)\._pth$') {
        throw "pack: the Python folder $pyRoot must hold exactly one python3XY._pth next to python.exe (found: $(@($pth | ForEach-Object { $_.Name }) -join ', '))"
    }
    $stdlib = $Matches[1] + '.zip'
    if (-not (Test-Path -LiteralPath (Join-Path $pyRoot $stdlib) -PathType Leaf)) { throw "pack: $stdlib (the standard library) is missing in $pyRoot" }
    # The standard library zip is code too, but a .zip carries no Authenticode signature: its SHA-256 must be one of
    # the pinned ones in windows\python_stdlib_sha256.txt (lines "<sha256> <package> <zip> <how it was checked>").
    $stdlibHash = (Get-FileHash -LiteralPath (Join-Path $pyRoot $stdlib) -Algorithm SHA256).Hash.ToLowerInvariant()
    $pinFile = Join-Path $PSScriptRoot 'python_stdlib_sha256.txt'
    $pins = @()
    if (Test-Path -LiteralPath $pinFile -PathType Leaf) {
        $pins = @(Get-Content -LiteralPath $pinFile | Where-Object { $_ -match '^[0-9a-f]{64} ' } | ForEach-Object { $_.Substring(0, 64) })
    }
    if ($pins -notcontains $stdlibHash) {
        throw "pack: $stdlib in $pyRoot has SHA-256 $stdlibHash, which is not pinned in windows\python_stdlib_sha256.txt; nothing was built. Check the package against python.org first, then add its line."
    }
    $pthText = "$stdlib`r`n.`r`n..`r`n`r`n# The Line: "".."" is the program folder (server.py and its modules). site stays off.`r`n#import site`r`n"
    $pthRel = 'python/' + $pth[0].Name
    foreach ($e in $pyFiles) { if ($e.Rel -eq $pthRel) { $e.Full = $null; $e.Bytes = (New-Object System.Text.UTF8Encoding($false)).GetBytes($pthText) } }
    Write-Output ("Python folder {0}: {1} files" -f $pyRoot, $pyFiles.Count)
    Write-Output ("  signed by the Python Software Foundation (Valid): {0} files" -f $psf.Count)
    Write-Output ("  signed by Microsoft Corporation (Valid), the Visual C++ runtime only: {0}" -f ($(if ($ms.Count) { $ms -join ', ' } else { 'none' })))
    Write-Output ("  allowed without a signature (not code): {0}" -f ($allowed -join ', '))
    Write-Output ("  {0} SHA-256 {1}: pinned in python_stdlib_sha256.txt" -f $stdlib, $stdlibHash)
    Write-Output ("  {0} packed as: {1}" -f $pthRel, (($pthText.TrimEnd() -split "`r`n" | Where-Object { $_ -ne '' }) -join ' | '))
}

if (Test-Path -LiteralPath $Zip) { Remove-Item -LiteralPath $Zip -Force }
$lines = New-Object System.Collections.Generic.List[string]
$lines.Add("the-line $Version")
$z = [System.IO.Compression.ZipFile]::Open($Zip, [System.IO.Compression.ZipArchiveMode]::Create)
try {
    foreach ($p in $keep) {
        $full = Join-Path $Root $p
        $hash = (Get-FileHash -LiteralPath $full -Algorithm SHA256).Hash.ToLowerInvariant()
        $lines.Add("$hash $p")
        [void][System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($z, $full, $p, [System.IO.Compression.CompressionLevel]::Optimal)
    }
    foreach ($e in $pyFiles) {
        if ($null -ne $e.Bytes) {
            $sha = [System.Security.Cryptography.SHA256]::Create()
            try { $hash = (($sha.ComputeHash($e.Bytes) | ForEach-Object { $_.ToString('x2') }) -join '') } finally { $sha.Dispose() }
            $entry = $z.CreateEntry($e.Rel, [System.IO.Compression.CompressionLevel]::Optimal)
            $s = $entry.Open()
            try { $s.Write($e.Bytes, 0, $e.Bytes.Length) } finally { $s.Dispose() }
        } else {
            $hash = (Get-FileHash -LiteralPath $e.Full -Algorithm SHA256).Hash.ToLowerInvariant()
            [void][System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile($z, $e.Full, $e.Rel, [System.IO.Compression.CompressionLevel]::Optimal)
        }
        $lines.Add("$hash $($e.Rel)")
    }
    $e = $z.CreateEntry('MANIFEST.txt')
    $w = New-Object System.IO.StreamWriter($e.Open(), (New-Object System.Text.UTF8Encoding($false)))
    try { $w.NewLine = "`n"; foreach ($l in $lines) { $w.WriteLine($l) } } finally { $w.Dispose() }
} finally { $z.Dispose() }
if ($pyFiles.Count -gt 0) {
    Write-Output ("Packed {0} program files ({1}) and {2} Python files (python/) into the exe" -f $keep.Count, $how, $pyFiles.Count)
} else {
    Write-Output ("Packed {0} program files ({1}) into the exe" -f $keep.Count, $how)
}
