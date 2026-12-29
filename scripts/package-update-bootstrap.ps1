$ErrorActionPreference = 'Stop'
$root = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$runtime = Join-Path $root '.runtime'
$destination = Join-Path $runtime 'SummaryToVideo-update-bootstrap.zip'
$temporary = Join-Path $runtime "update-bootstrap-$([guid]::NewGuid().ToString('N')).zip"
New-Item -ItemType Directory -Path $runtime -Force | Out-Null
Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem
try {
    $zip = [System.IO.Compression.ZipFile]::Open($temporary, [System.IO.Compression.ZipArchiveMode]::Create)
    try {
        foreach ($relative in @('update.cmd', 'scripts/update.ps1', 'scripts/project-git.ps1')) {
            [void][System.IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
                $zip, (Join-Path $root $relative), $relative, [System.IO.Compression.CompressionLevel]::Optimal)
        }
    }
    finally {
        $zip.Dispose()
    }
    Move-Item -LiteralPath $temporary -Destination $destination -Force
    Write-Output $destination
}
finally {
    if (Test-Path -LiteralPath $temporary) { Remove-Item -LiteralPath $temporary }
}
