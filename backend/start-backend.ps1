$ErrorActionPreference = "Stop"

$backendDirectory = Split-Path -Parent $PSCommandPath
$repositoryDirectory = Split-Path -Parent $backendDirectory
$frontendDirectory = Join-Path $repositoryDirectory "frontend"
$envFile = Join-Path $backendDirectory ".env"
if (-not (Test-Path -LiteralPath $envFile)) {
    throw "Missing $envFile. Copy .env.example to .env and configure local services first."
}
if (-not (Test-Path -LiteralPath (Join-Path $frontendDirectory "index.html"))) {
    throw "Frontend files were not found in $frontendDirectory."
}

$localPython = Join-Path $backendDirectory ".venv\Scripts\python.exe"
if (Test-Path -LiteralPath $localPython) {
    $pythonPath = $localPython
} else {
    $pythonCommand = Get-Command python -ErrorAction Stop
    $pythonPath = $pythonCommand.Source
}

function Get-DotEnvValue {
    param([string]$Name)

    $value = [Environment]::GetEnvironmentVariable($Name, "Process")
    if (-not [string]::IsNullOrWhiteSpace($value)) {
        return $value
    }

    $value = & $pythonPath -c "from dotenv import dotenv_values; import sys; print(dotenv_values(sys.argv[1]).get(sys.argv[2], ''))" $envFile $Name
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($value)) {
        throw "Set $Name in backend/.env before starting the services."
    }
    return ([string]$value).TrimEnd("`r", "`n")
}

function Quote-PowerShellLiteral {
    param([string]$Value)
    return "'" + $Value.Replace("'", "''") + "'"
}

function Start-ConsoleService {
    param(
        [string]$Name,
        [string]$WorkingDirectory,
        [string]$Executable,
        [string[]]$Arguments
    )

    $quotedArguments = @(
        $Arguments | ForEach-Object { Quote-PowerShellLiteral $_ }
    ) -join " "
    $command = "Set-Location -LiteralPath $(Quote-PowerShellLiteral $WorkingDirectory); & $(Quote-PowerShellLiteral $Executable) $quotedArguments"
    $encodedCommand = [Convert]::ToBase64String(
        [Text.Encoding]::Unicode.GetBytes($command)
    )
    $process = Start-Process `
        -FilePath "powershell.exe" `
        -ArgumentList @("-NoExit", "-EncodedCommand", $encodedCommand) `
        -PassThru
    Write-Host ("Started {0} in a new window (PID {1})" -f $Name, $process.Id)
}

function Test-LocalPort {
    param([int]$Port)

    return Test-NetConnection `
        -ComputerName "127.0.0.1" `
        -Port $Port `
        -InformationLevel Quiet `
        -WarningAction SilentlyContinue
}

function Wait-ForLocalPort {
    param(
        [string]$Name,
        [int]$Port
    )

    for ($attempt = 0; $attempt -lt 30; $attempt++) {
        if (Test-LocalPort $Port) {
            return
        }
        Start-Sleep -Seconds 1
    }
    throw "$Name did not start listening on 127.0.0.1:$Port within 30 seconds."
}

$minioDirectory = "C:\Users\USER\Desktop\descktop\minio"
$minioExecutable = Join-Path $minioDirectory "minio.exe"
$minioDataDirectory = Join-Path $minioDirectory "data"
$mailpitDirectory = "C:\Users\USER\Desktop\descktop\mail_pit\mailpit"
$mailpitExecutable = Join-Path $mailpitDirectory "mailpit.exe"
foreach ($requiredPath in @(
    $minioExecutable,
    $minioDataDirectory,
    $mailpitExecutable
)) {
    if (-not (Test-Path -LiteralPath $requiredPath)) {
        throw "Required local service path was not found: $requiredPath"
    }
}

$minioRootUser = Get-DotEnvValue "MINIO_ROOT_USER"
$minioRootPassword = Get-DotEnvValue "MINIO_ROOT_PASSWORD"
$minioAlreadyRunning = Test-LocalPort 9000
if ($minioAlreadyRunning) {
    Write-Host "MinIO is already listening on port 9000; reusing it."
} else {
    $oldMinioRootUser = $env:MINIO_ROOT_USER
    $oldMinioRootPassword = $env:MINIO_ROOT_PASSWORD
    try {
        $env:MINIO_ROOT_USER = $minioRootUser
        $env:MINIO_ROOT_PASSWORD = $minioRootPassword
        Start-ConsoleService `
            -Name "MinIO" `
            -WorkingDirectory $minioDirectory `
            -Executable $minioExecutable `
            -Arguments @(
                "server",
                $minioDataDirectory,
                "--address",
                "127.0.0.1:9000",
                "--console-address",
                ":9001"
            )
    } finally {
        if ($null -eq $oldMinioRootUser) {
            Remove-Item Env:MINIO_ROOT_USER -ErrorAction SilentlyContinue
        } else {
            $env:MINIO_ROOT_USER = $oldMinioRootUser
        }
        if ($null -eq $oldMinioRootPassword) {
            Remove-Item Env:MINIO_ROOT_PASSWORD -ErrorAction SilentlyContinue
        } else {
            $env:MINIO_ROOT_PASSWORD = $oldMinioRootPassword
        }
    }
    Wait-ForLocalPort -Name "MinIO" -Port 9000
}

$mailpitAlreadyRunning = Test-LocalPort 1025
if ($mailpitAlreadyRunning) {
    Write-Host "Mailpit is already listening on port 1025; reusing it."
} else {
    Start-ConsoleService `
        -Name "Mailpit" `
        -WorkingDirectory $mailpitDirectory `
        -Executable $mailpitExecutable `
        -Arguments @()
    Wait-ForLocalPort -Name "Mailpit" -Port 1025
}

$services = @(
    [pscustomobject]@{
        Name = "FastAPI"
        Arguments = @("-m", "uvicorn", "main:app", "--reload", "--host", "127.0.0.1", "--port", "8000")
    },
    [pscustomobject]@{
        Name = "Click worker"
        Arguments = @("-m", "src.jobs.click_worker")
    },
    [pscustomobject]@{
        Name = "Report worker"
        Arguments = @("-m", "src.jobs.report_worker")
    },
    [pscustomobject]@{
        Name = "Task worker"
        Arguments = @("-m", "src.jobs.task_worker")
    },
    [pscustomobject]@{
        Name = "Email worker"
        Arguments = @("-m", "src.jobs.email_worker")
    },
    [pscustomobject]@{
        Name = "Link-expiry worker"
        Arguments = @("-m", "src.jobs.link_expiry_worker")
    }
)

foreach ($service in $services) {
    Start-ConsoleService `
        -Name $service.Name `
        -WorkingDirectory $backendDirectory `
        -Executable $pythonPath `
        -Arguments $service.Arguments
}

Start-ConsoleService `
    -Name "Frontend" `
    -WorkingDirectory $frontendDirectory `
    -Executable $pythonPath `
    -Arguments @("-m", "http.server", "5500", "--bind", "127.0.0.1")

Write-Host "MinIO, Mailpit, the backend API, workers, and frontend launched."
Write-Host "Close each window or press Ctrl+C in it to stop that process."
