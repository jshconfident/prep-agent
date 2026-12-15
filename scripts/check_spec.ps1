# 로컬 LLM(Ollama qwen3) 실행 가능 여부 점검
# 사용법: PowerShell에서  powershell -ExecutionPolicy Bypass -File .\check_spec.ps1

$ram = [math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory / 1GB)
$cpu = (Get-CimInstance Win32_Processor | Select-Object -First 1).Name
Write-Host "CPU : $cpu"
Write-Host "RAM : ${ram} GB"

$vram = 0
$gpuName = ""
if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
    $line = (nvidia-smi --query-gpu=name,memory.total --format=csv,noheader,nounits | Select-Object -First 1)
    $gpuName, $mem = $line.Split(",") | ForEach-Object { $_.Trim() }
    $vram = [math]::Round([double]$mem / 1024)
    Write-Host "GPU : $gpuName (NVIDIA, VRAM ${vram} GB)"
} else {
    Get-CimInstance Win32_VideoController | ForEach-Object { Write-Host "GPU : $($_.Name) (NVIDIA 아님)" }
}

Write-Host ""
if ($vram -ge 16) {
    Write-Host "판정: 아주 좋음 - qwen3:14b 까지 권장" -ForegroundColor Green
} elseif ($vram -ge 10) {
    Write-Host "판정: 충분 - qwen3:8b 권장" -ForegroundColor Green
} elseif ($vram -ge 6) {
    Write-Host "판정: 가능하지만 느림 - qwen3:4b 또는 qwen3:8b(일부 CPU)" -ForegroundColor Yellow
} else {
    Write-Host "판정: 부족 - NVIDIA GPU가 없거나 VRAM이 작아 CPU로만 돌아감(매우 느림)" -ForegroundColor Red
}
