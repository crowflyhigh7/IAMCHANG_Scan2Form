$ErrorActionPreference = "Stop"

$TunnelName = "scan2form"
$Hostname = "scan2form.iamchang.me"
$ServiceUrl = "http://127.0.0.1:8000"

$CloudflaredCmd = Get-Command cloudflared -ErrorAction SilentlyContinue
if (-not $CloudflaredCmd) {
    $FallbackExe = "C:\Program Files (x86)\cloudflared\cloudflared.exe"
    if (Test-Path $FallbackExe) {
        $CloudflaredExe = $FallbackExe
    } else {
        Write-Error "cloudflared is not installed. Run: winget install --id Cloudflare.cloudflared -e"
    }
} else {
    $CloudflaredExe = $CloudflaredCmd.Source
}

$CfDir = Join-Path $env:USERPROFILE ".cloudflared"
$CertPath = Join-Path $CfDir "cert.pem"

if (-not (Test-Path $CertPath)) {
    Write-Host "1) Opening Cloudflare browser login to authorize iamchang.me ..." -ForegroundColor Yellow
    & $CloudflaredExe tunnel login
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

Write-Host "2) Checking/creating Cloudflare Tunnel '$TunnelName' ..." -ForegroundColor Cyan
$Existing = @(& $CloudflaredExe tunnel list --output json | ConvertFrom-Json | Where-Object { $_.name -eq $TunnelName -and -not $_.deleted_at })
if (-not $Existing) {
    & $CloudflaredExe tunnel create $TunnelName
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    $Existing = @(& $CloudflaredExe tunnel list --output json | ConvertFrom-Json | Where-Object { $_.name -eq $TunnelName -and -not $_.deleted_at })
}

$TunnelId = $Existing[0].id
$CredFile = Join-Path $CfDir "$TunnelId.json"
$ConfigFile = Join-Path $CfDir "config.yml"

Write-Host "3) Writing $ConfigFile ..." -ForegroundColor Cyan
$ConfigContent = @"
tunnel: $TunnelId
credentials-file: $CredFile

ingress:
  - hostname: $Hostname
    service: $ServiceUrl
  - service: http_status:404
"@
Set-Content -Path $ConfigFile -Value $ConfigContent -Encoding UTF8

Write-Host "4) Routing DNS $Hostname -> $TunnelName ..." -ForegroundColor Cyan
& $CloudflaredExe tunnel route dns $TunnelName $Hostname

Write-Host "5) Starting tunnel! Keep scripts\start_webapp.ps1 running in another terminal." -ForegroundColor Green
Write-Host "   Public URL: https://$Hostname" -ForegroundColor Green
& $CloudflaredExe tunnel run $TunnelName
