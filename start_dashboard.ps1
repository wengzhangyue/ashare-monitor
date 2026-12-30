param(
  [int]$Port = 8866,
  [string]$BindHost = "127.0.0.1"
)
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
Set-Location -Path $PSScriptRoot
Write-Host "正在启动 A股宽基顶底预警监控看板: http://$BindHost`:$Port" -ForegroundColor Cyan
python -m app.server --host $BindHost --port $Port
