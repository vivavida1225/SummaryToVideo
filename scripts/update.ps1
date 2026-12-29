[CmdletBinding()]
param(
    [string]$ProjectFolder,
    [string]$SourceZip,
    [string]$SourceCommit,
    [switch]$NoPause
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
. (Join-Path $PSScriptRoot 'project-git.ps1')

$script:Origin = 'https://github.com/vivavida1225/SummaryToVideo.git'
$script:RemoteRef = 'refs/remotes/origin/master'

function Test-ProjectFolder {
    param([string]$Folder)
    return ((Test-Path -LiteralPath (Join-Path $Folder 'install.cmd') -PathType Leaf) -and
        (Test-Path -LiteralPath (Join-Path $Folder 'backend/server.py') -PathType Leaf) -and
        (Test-Path -LiteralPath (Join-Path $Folder 'scripts/launch.ps1') -PathType Leaf))
}

function Write-UpdateLog {
    param([string]$Message)
    Add-Content -LiteralPath $script:UpdateLog -Encoding UTF8 -Value "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] $Message"
}

function Assert-ServerStopped {
    $statePath = Join-Path $script:Root '.runtime/server.json'
    $recordedPid = 0
    if (Test-Path -LiteralPath $statePath) {
        try {
            $state = Get-Content -LiteralPath $statePath -Raw | ConvertFrom-Json
            if (-not [int]::TryParse([string]$state.pid, [ref]$recordedPid) -or $recordedPid -le 0) {
                throw 'Invalid server PID'
            }
        }
        catch {
            throw '서버 상태를 확인할 수 없습니다. stop.cmd로 상태를 확인한 뒤 업데이트하세요.'
        }
    }

    $venv = Join-Path $script:Root '.venv\Scripts\python.exe'
    $python = Join-Path $script:Root '.tools\python\tools\python.exe'
    $filter = "Name = 'python.exe'"
    if ($recordedPid) { $filter += " OR ProcessId = $recordedPid" }
    $processes = Get-CimInstance -ClassName Win32_Process -Filter $filter
    foreach ($process in $processes) {
        if ($process.ExecutablePath -in @($venv, $python) -and
            $process.CommandLine -match '(?:^|\s)-m\s+"?backend\.server"?(?:\s|$)') {
            throw '앱 서버가 실행 중입니다. 진행 중인 작업을 마친 뒤 stop.cmd로 서버를 종료하고 다시 실행하세요.'
        }
        if ($process.ProcessId -eq $recordedPid -and
            (-not $process.ExecutablePath -or -not $process.CommandLine)) {
            throw '기록된 서버의 종료 여부를 확인할 수 없습니다. stop.cmd로 상태를 확인하세요.'
        }
    }
}

function Invoke-UpdateGit {
    param([string[]]$Arguments, [string]$GitDirectory, [string]$Failure)
    $options = @('-c', 'credential.helper=', '-c', 'core.askPass=', '-c', 'core.quotepath=false',
        '-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=NUL', '-c', 'submodule.recurse=false')
    if ($GitDirectory) {
        $options += @('--git-dir', $GitDirectory, '--work-tree', $script:Root)
    }
    $startInfo = New-ProjectProcessStartInfo $script:GitExe ($options + $Arguments) $script:Root
    foreach ($name in @('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_COMMON_DIR', 'GIT_PREFIX',
        'GIT_OBJECT_DIRECTORY', 'GIT_ALTERNATE_OBJECT_DIRECTORIES', 'GIT_NAMESPACE')) {
        $startInfo.EnvironmentVariables.Remove($name)
    }
    $startInfo.EnvironmentVariables['GIT_TERMINAL_PROMPT'] = '0'
    $startInfo.EnvironmentVariables['GIT_ASKPASS'] = ''
    $result = Invoke-ProjectProcess $startInfo
    if ($result.Error) { Write-UpdateLog ($result.Error.TrimEnd()) }
    if ($result.ExitCode -ne 0) {
        if (-not $Failure) { $Failure = "Git $($Arguments[0]) 실패 (종료 코드 $($result.ExitCode))." }
        if ($result.Error) { $Failure += [Environment]::NewLine + $result.Error.TrimEnd() }
        throw $Failure
    }
    return $result.Output.TrimEnd()
}

function Get-ZipCommit {
    param([string]$ZipPath)
    $file = [System.IO.File]::OpenRead($ZipPath)
    try {
        # GitHub stores the source commit as the ZIP's end-of-central-directory comment.
        $tailSize = [int][Math]::Min($file.Length, 65557)
        [void]$file.Seek(-$tailSize, [System.IO.SeekOrigin]::End)
        $reader = New-Object System.IO.BinaryReader($file)
        $tail = $reader.ReadBytes($tailSize)
        for ($offset = $tail.Length - 22; $offset -ge 0; $offset--) {
            if ([BitConverter]::ToUInt32($tail, $offset) -ne 0x06054b50) { continue }
            $length = [BitConverter]::ToUInt16($tail, $offset + 20)
            if ($length -eq 40 -and ($offset + 22 + $length) -eq $tail.Length) {
                $commit = [System.Text.Encoding]::ASCII.GetString($tail, $offset + 22, $length)
                if ($commit -match '^[0-9a-f]{40}$') { return $commit }
            }
        }
    }
    finally {
        $file.Dispose()
    }
    throw 'ZIP에서 배포 커밋을 읽을 수 없습니다. GitHub 원본 ZIP 또는 배포 커밋 SHA를 지정하세요.'
}

function Assert-CleanSources {
    param([string]$GitDirectory)
    $changes = Invoke-UpdateGit @('status', '--porcelain=v1', '--untracked-files=no') $GitDirectory
    if ($changes) {
        throw "로컬 소스 또는 설정에 수정·누락이 있습니다. 원본과 대조한 뒤 다시 실행하세요.$([Environment]::NewLine)$changes"
    }
}

function Get-RemoteCommit {
    param([string]$GitDirectory)
    $configuredOrigin = Invoke-UpdateGit @('remote', 'get-url', '--all', 'origin') $GitDirectory
    if ($configuredOrigin -cnotin @($script:Origin, ($script:Origin -creplace '\.git$', ''))) {
        throw 'origin 주소가 SummaryToVideo 배포 저장소와 다릅니다.'
    }
    Write-Host 'GitHub에서 master의 최신 소스를 확인합니다...'
    $refspec = '+refs/heads/master:' + $script:RemoteRef
    [void](Invoke-UpdateGit @('fetch', '--no-tags', 'origin', $refspec) $GitDirectory -Failure 'GitHub 업데이트 조회에 실패했습니다. 네트워크 연결을 확인하세요.')
    return Invoke-UpdateGit @('rev-parse', '--verify', "$($script:RemoteRef)^{commit}") $GitDirectory
}

function Assert-FastForward {
    param([string]$Current, [string]$Target, [string]$GitDirectory)
    [void](Invoke-UpdateGit @('merge-base', '--is-ancestor', $Current, $Target) $GitDirectory -Failure '현재 버전에서 원격 master로 바로 업데이트할 수 없습니다. 배포 커밋 또는 로컬 커밋을 확인하세요.')
    $required = @('update.cmd', 'scripts/update.ps1', 'scripts/project-git.ps1')
    $protectedNames = @('.env', 'outputs', '.runtime', '.venv', '.tools',
        'frontend/node_modules', 'frontend/dist', 'frontend/test-results', 'src/infox_logs')
    $paths = (Invoke-UpdateGit @('ls-tree', '-r', '--name-only', $Target) $GitDirectory) -split '\r?\n'
    if (@($required | Where-Object { $_ -cnotin $paths }).Count) {
        throw '공개 master에 업데이트 파일이 아직 배포되지 않았습니다. 배포 후 다시 실행하세요.'
    }
    $protectedPattern = '^(?:' + (($protectedNames | ForEach-Object { [regex]::Escape($_) }) -join '|') + ')(?:/|$)'
    $protected = @($paths | Where-Object { $_ -match $protectedPattern })
    if ($protected) {
        throw "원격 소스에 사용자 데이터 또는 설치 경로가 포함되어 업데이트를 중단했습니다.$([Environment]::NewLine)$($protected -join ', ')"
    }
}

function Convert-ZipInstallation {
    param([string]$Commit)
    $staging = Join-Path $script:Root ".runtime/git-migration-$([guid]::NewGuid().ToString('N'))"
    try {
        [void](Invoke-UpdateGit @('init', '--bare', '--template=', $staging))
        [void](Invoke-UpdateGit @('remote', 'add', '-t', 'master', 'origin', $script:Origin) $staging)
        $target = Get-RemoteCommit $staging
        Assert-FastForward $Commit $target $staging

        [void](Invoke-UpdateGit @('symbolic-ref', 'HEAD', 'refs/heads/master') $staging)
        [void](Invoke-UpdateGit @('update-ref', 'refs/heads/master', $Commit) $staging)
        [void](Invoke-UpdateGit @('config', '--local', 'core.autocrlf', 'false') $staging)
        [void](Invoke-UpdateGit @('config', '--local', 'core.bare', 'false') $staging)
        [void](Invoke-UpdateGit @('branch', '--set-upstream-to=origin/master', 'master') $staging)
        [void](Invoke-UpdateGit @('read-tree', $Commit) $staging)
        Assert-CleanSources $staging
        if ($Commit -ne $target) {
            [void](Invoke-UpdateGit @('read-tree', '--dry-run', '-m', '-u', $Commit, $target) $staging -Failure '새 소스와 기존 파일이 충돌하여 ZIP 전환을 중단했습니다.')
        }
        # Move only the verified metadata. Git itself applies source changes afterward.
        [System.IO.Directory]::Move($staging, (Join-Path $script:Root '.git'))
        Write-UpdateLog "ZIP 전환 완료. 배포 커밋 $Commit"
        return $target
    }
    finally {
        if (Test-Path -LiteralPath $staging) {
            Remove-Item -LiteralPath $staging -Recurse -Force -ErrorAction SilentlyContinue
        }
    }
}

function Assert-UpdateCheckout {
    $top = Invoke-UpdateGit @('rev-parse', '--show-toplevel')
    if ([System.IO.Path]::GetFullPath($top) -ne $script:Root) {
        throw '선택한 폴더가 Git 작업 폴더의 루트와 다릅니다.'
    }
    if ((Invoke-UpdateGit @('branch', '--show-current')) -cne 'master') {
        throw 'master 브랜치에서만 업데이트할 수 있습니다.'
    }
    $operationPaths = Invoke-UpdateGit @('rev-parse', '--path-format=absolute', '--git-path', 'MERGE_HEAD',
        '--git-path', 'CHERRY_PICK_HEAD', '--git-path', 'REVERT_HEAD', '--git-path', 'rebase-apply',
        '--git-path', 'rebase-merge', '--git-path', 'sequencer')
    foreach ($path in ($operationPaths -split '\r?\n')) {
        if (Test-Path -LiteralPath $path) { throw '진행 중인 Git 작업을 완료한 뒤 업데이트하세요.' }
    }
    $indexPaths = Invoke-UpdateGit @('ls-files', '-v')
    if ($indexPaths -cmatch '(?m)^[a-zS] ') {
        throw '변경 감지를 건너뛰도록 설정된 파일이 있습니다. Git 인덱스 설정을 확인하세요.'
    }
    Assert-CleanSources
}

$mutex = $null
$exitCode = 1
$script:UpdateLog = $null
try {
    $bundledRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
    if (-not $ProjectFolder -and (Test-ProjectFolder $bundledRoot)) { $ProjectFolder = $bundledRoot }
    if (-not $ProjectFolder -and -not $NoPause) {
        $ProjectFolder = (Read-Host '기존 SummaryToVideo 프로젝트 폴더 경로를 입력하세요').Trim().Trim('"')
    }
    if (-not $ProjectFolder -or -not (Test-ProjectFolder $ProjectFolder)) {
        throw 'install.cmd가 있는 SummaryToVideo 프로젝트 폴더를 선택하세요.'
    }
    $script:Root = (Get-Item -LiteralPath $ProjectFolder).FullName
    $gitPath = Join-Path $script:Root '.git'
    if (-not (Test-Path -LiteralPath $gitPath)) {
        if (-not $SourceCommit -and -not $SourceZip -and -not $NoPause) {
            $source = (Read-Host '기존 설치에 사용한 GitHub ZIP 경로 또는 배포 커밋 SHA를 입력하세요').Trim().Trim('"')
            if ($source -match '^[0-9a-f]{40}$') { $SourceCommit = $source }
            else { $SourceZip = $source }
        }
        if ($SourceZip -and $SourceCommit) { throw '원본 ZIP과 배포 커밋 중 하나만 지정하세요.' }
        if ($SourceZip) {
            $SourceCommit = Get-ZipCommit (Get-Item -LiteralPath $SourceZip).FullName
        }
        if ($SourceCommit -notmatch '^[0-9a-f]{40}$') {
            throw 'ZIP 설치본 전환에는 원본 GitHub ZIP 또는 40자리 배포 커밋 SHA가 필요합니다.'
        }
    }

    $mutex = Enter-ProjectLock $script:Root ([TimeSpan]::Zero)
    Assert-ServerStopped
    New-Item -ItemType Directory -Path (Join-Path $script:Root '.runtime') -Force | Out-Null
    $script:UpdateLog = Join-Path $script:Root '.runtime/update.log'
    Write-UpdateLog '업데이트 시작'
    [System.Net.ServicePointManager]::SecurityProtocol = [System.Net.ServicePointManager]::SecurityProtocol -bor [System.Net.SecurityProtocolType]::Tls12
    $script:GitExe = Ensure-ProjectGit $script:Root

    if (Test-Path -LiteralPath $gitPath) {
        Assert-UpdateCheckout
        $target = Get-RemoteCommit
    }
    else {
        $target = Convert-ZipInstallation $SourceCommit
    }
    $before = Invoke-UpdateGit @('rev-parse', 'HEAD')
    Assert-FastForward $before $target
    if ($before -ne $target) {
        Write-UpdateLog "소스 반영 시도 $before -> $target"
        [void](Invoke-UpdateGit @('merge', '--ff-only', '--no-autostash', '--no-overwrite-ignore', $target))
        if ((Invoke-UpdateGit @('rev-parse', 'HEAD')) -ne $target) {
            throw '업데이트 후 커밋이 가져온 버전과 일치하지 않습니다.'
        }
        Write-Host "소스 업데이트 완료 $($before.Substring(0, 8)) -> $($target.Substring(0, 8))"
    }
    else {
        Write-Host "현재 소스가 최신입니다. $($target.Substring(0, 8))"
    }
    Write-UpdateLog "소스 확인 완료 $target"

    # Run the launcher from the new checkout in the same process so it can reenter the project lock.
    $global:LASTEXITCODE = 0
    try {
        & (Join-Path $script:Root 'scripts/launch.ps1') -InstallOnly -NoBrowser -NoDialog
        if ($LASTEXITCODE -ne 0) { throw "설치 종료 코드 $LASTEXITCODE" }
    }
    catch {
        throw "소스는 $($target.Substring(0, 8)) 버전입니다. 실행 환경 준비에 실패했습니다. .runtime/launcher.log를 확인하고 update.cmd를 다시 실행하세요. $($_.Exception.Message)"
    }
    Write-UpdateLog "업데이트 및 실행 환경 준비 완료 $target"
    Write-Host '업데이트가 완료되었습니다. start.cmd로 앱을 실행하세요.'
    $exitCode = 0
}
catch {
    $message = $_.Exception.Message
    if ($script:UpdateLog) {
        Write-UpdateLog "업데이트 실패 $message"
        $message += [Environment]::NewLine + "업데이트 로그 $script:UpdateLog"
    }
    [Console]::Error.WriteLine($message)
}
finally {
    if ($mutex) {
        $mutex.ReleaseMutex()
        $mutex.Dispose()
    }
    if (-not $NoPause) { [void](Read-Host 'Enter를 누르면 창이 닫힙니다') }
}
exit $exitCode
