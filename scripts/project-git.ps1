function Get-StringSha256 {
    param([string]$Text)
    $algorithm = [System.Security.Cryptography.SHA256]::Create()
    try {
        $bytes = [System.Text.Encoding]::UTF8.GetBytes($Text)
        return ([BitConverter]::ToString($algorithm.ComputeHash($bytes))).Replace('-', '').ToLowerInvariant()
    }
    finally {
        $algorithm.Dispose()
    }
}

function Enter-ProjectLock {
    param([string]$Root, [TimeSpan]$Timeout = [TimeSpan]::FromMinutes(5))
    $name = 'Local\SummaryToVideo-' + (Get-StringSha256 $Root.ToLowerInvariant()).Substring(0, 24)
    $mutex = New-Object System.Threading.Mutex($false, $name)
    try {
        try {
            $acquired = $mutex.WaitOne($Timeout)
        }
        catch [System.Threading.AbandonedMutexException] {
            $acquired = $true
        }
        if (-not $acquired) {
            throw '다른 시작·종료·설치·업데이트 작업이 진행 중입니다. 완료 후 다시 실행하세요.'
        }
        return $mutex
    }
    catch {
        $mutex.Dispose()
        throw
    }
}

function ConvertTo-ProcessArgument {
    param([AllowEmptyString()][string]$Argument)
    if ($Argument.Length -gt 0 -and $Argument -notmatch '[\s"]') {
        return $Argument
    }
    $escaped = [regex]::Replace($Argument, '(\\*)"', '$1$1\"')
    $escaped = [regex]::Replace($escaped, '(\\+)$', '$1$1')
    return '"' + $escaped + '"'
}

function New-ProjectProcessStartInfo {
    param([string]$FilePath, [string[]]$Arguments, [string]$WorkingDirectory)
    $startInfo = New-Object System.Diagnostics.ProcessStartInfo
    $startInfo.FileName = $FilePath
    $startInfo.Arguments = ($Arguments | ForEach-Object { ConvertTo-ProcessArgument $_ }) -join ' '
    $startInfo.WorkingDirectory = $WorkingDirectory
    $startInfo.UseShellExecute = $false
    $startInfo.CreateNoWindow = $true
    $startInfo.RedirectStandardOutput = $true
    $startInfo.RedirectStandardError = $true
    $utf8 = New-Object System.Text.UTF8Encoding($false)
    $startInfo.StandardOutputEncoding = $utf8
    $startInfo.StandardErrorEncoding = $utf8
    return $startInfo
}

function Invoke-ProjectProcess {
    param([System.Diagnostics.ProcessStartInfo]$StartInfo)
    $process = New-Object System.Diagnostics.Process
    $process.StartInfo = $StartInfo
    try {
        if (-not $process.Start()) {
            throw "프로세스를 시작하지 못했습니다. $($StartInfo.FileName)"
        }
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.ReadToEndAsync()
        $process.WaitForExit()
        return @{ ExitCode = $process.ExitCode; Output = $stdout.Result; Error = $stderr.Result }
    }
    finally {
        $process.Dispose()
    }
}

function Test-ProjectGit {
    param([string]$Git, [string]$Root)
    if ($Git -and (Test-Path -LiteralPath $Git -PathType Leaf)) {
        try {
            $result = Invoke-ProjectProcess (New-ProjectProcessStartInfo $Git @('--version') $Root)
            return ($result.ExitCode -eq 0 -and $result.Output -match '^git version (\d+\.\d+\.\d+)' -and
                [version]$Matches[1] -ge [version]'2.31.0')
        }
        catch {
            return $false
        }
    }
    return $false
}

function Ensure-ProjectGit {
    param([string]$Root)
    $git = Get-Command -Name git.exe -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($git -and (Test-ProjectGit $git.Source $Root)) { return $git.Source }

    $tools = Join-Path $Root '.tools'
    $gitDirectory = Join-Path $tools 'git'
    $gitExe = Join-Path $gitDirectory 'cmd/git.exe'
    if (Test-ProjectGit $gitExe $Root) { return $gitExe }

    if ($env:PROCESSOR_ARCHITECTURE -notin @('AMD64', 'ARM64') -and
        $env:PROCESSOR_ARCHITEW6432 -notin @('AMD64', 'ARM64')) {
        throw '프로젝트용 Git 자동 설치에는 x64 프로그램을 실행할 수 있는 Windows가 필요합니다.'
    }
    # Keep the asset and its published digest pinned together.
    $url = 'https://github.com/git-for-windows/git/releases/download/v2.56.1.windows.2/MinGit-2.56.1.2-64-bit.zip'
    $expectedHash = 'e9a9cad9be796c049d2bf709aadb728d85615011675b8e0c67548bda66f30d28'
    $runtime = Join-Path $Root '.runtime'
    $nonce = [guid]::NewGuid().ToString('N')
    $staging = Join-Path $runtime "mingit-$nonce"
    $archive = Join-Path $staging 'MinGit.zip'
    $extracted = Join-Path $staging 'extracted'
    $previous = Join-Path $runtime "mingit-replaced-$nonce"
    New-Item -ItemType Directory -Path $tools, $staging -Force | Out-Null
    try {
        Write-Host '프로젝트용 Git을 다운로드합니다...'
        Invoke-WebRequest -Uri $url -OutFile $archive -UseBasicParsing -TimeoutSec 180
        if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $expectedHash) {
            throw 'MinGit ZIP의 SHA-256이 공식 배포 값과 일치하지 않습니다.'
        }
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        [System.IO.Compression.ZipFile]::ExtractToDirectory($archive, $extracted)
        if (-not (Test-ProjectGit (Join-Path $extracted 'cmd/git.exe') $Root)) {
            throw '압축을 푼 MinGit을 실행할 수 없습니다.'
        }

        if (Test-Path -LiteralPath $gitDirectory) {
            [System.IO.Directory]::Move($gitDirectory, $previous)
        }
        try {
            [System.IO.Directory]::Move($extracted, $gitDirectory)
        }
        catch {
            if (Test-Path -LiteralPath $previous) {
                [System.IO.Directory]::Move($previous, $gitDirectory)
            }
            throw
        }
        return $gitExe
    }
    finally {
        # Only remove the private directory created for this download.
        Remove-Item -LiteralPath $staging -Recurse -Force -ErrorAction SilentlyContinue
    }
}
