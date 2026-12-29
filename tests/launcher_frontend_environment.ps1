param([string]$FixtureRoot)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot '../scripts/project-git.ps1')
$sourcePath = Join-Path $PSScriptRoot '../scripts/launch.ps1'
$ast = [System.Management.Automation.Language.Parser]::ParseFile($sourcePath, [ref]$null, [ref]$null)
foreach ($name in @('Ensure-Frontend', 'Get-TreeFingerprint', 'Read-Stamp', 'Write-Stamp')) {
    $definition = $ast.Find({ param($node)
        $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name
    }, $true)
    Invoke-Expression $definition.Extent.Text
}

$script:Root = $FixtureRoot
$script:RuntimeDir = Join-Path $FixtureRoot '.runtime'
$script:NodeVersion = 'fixture'
$frontend = Join-Path $FixtureRoot 'frontend'
$node = Join-Path $FixtureRoot '.tools/node'
New-Item -ItemType Directory -Path $script:RuntimeDir, $frontend, $node -Force | Out-Null
$nodeExe = Join-Path $node 'node.exe'
New-Item -ItemType File -Path (Join-Path $node 'npm.cmd') | Out-Null
$entry = Join-Path $frontend 'src.js'
$lock = Join-Path $frontend 'package-lock.json'
Set-Content -LiteralPath $entry -Value 'original'
Set-Content -LiteralPath $lock -Value '{}'
$script:Vite = Join-Path $frontend 'node_modules/vite/bin/vite.js'
$script:Index = Join-Path $frontend 'dist/index.html'
$script:Calls = New-Object System.Collections.Generic.List[string]
$script:FailBuild = $false

function Invoke-LoggedCommand {
    param($File, $Arguments, $WorkingDirectory, $Description)
    $script:Calls.Add($Arguments[0])
    $path = if ($Arguments[0] -eq 'ci') { $script:Vite } else { $script:Index }
    New-Item -ItemType Directory -Path (Split-Path $path) -Force | Out-Null
    Set-Content -LiteralPath $path -Value 'output'
    if ($Arguments[0] -eq 'run' -and $script:FailBuild) { throw 'Failed test build' }
}

function Assert-Commands {
    param([string]$Expected)
    $actual = $script:Calls -join ','
    if ($actual -ne $Expected) { throw "Unexpected commands [$actual], expected [$Expected]" }
    $script:Calls.Clear()
}

Ensure-Frontend $nodeExe
Assert-Commands 'ci,run'
Ensure-Frontend $nodeExe
Assert-Commands ''
Set-Content -LiteralPath $entry -Value 'new frontend'
Ensure-Frontend $nodeExe
Assert-Commands 'run'
Set-Content -LiteralPath $lock -Value '{"updated": true}'
Ensure-Frontend $nodeExe
Assert-Commands 'ci,run'

# A failing build can recreate a partial index.html with the same source fingerprint.
Remove-Item -LiteralPath $script:Index
$script:FailBuild = $true
try {
    Ensure-Frontend $nodeExe
    throw 'Expected build failure'
}
catch {
    if ($_.Exception.Message -ne 'Failed test build') { throw }
}
Assert-Commands 'run'
$script:FailBuild = $false
Ensure-Frontend $nodeExe
Assert-Commands 'run'
