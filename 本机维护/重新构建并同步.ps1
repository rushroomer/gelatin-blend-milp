$ErrorActionPreference = 'Stop'
$sourceDir = Split-Path -Parent $PSScriptRoot
$projectDir = Split-Path -Parent $sourceDir
$deliveryDir = (Get-Item -LiteralPath (Join-Path $projectDir '交付文件')).FullName
$prefix = $projectDir + '\'
if (!(Test-Path -LiteralPath (Join-Path $sourceDir 'desktop/build_exe.py')) -or
    !$sourceDir.StartsWith($prefix,[StringComparison]::OrdinalIgnoreCase) -or
    !$deliveryDir.StartsWith($prefix,[StringComparison]::OrdinalIgnoreCase)) { throw '未找到项目交付目录。' }
Push-Location -LiteralPath $sourceDir
try {
    & (Join-Path $sourceDir '.venv/Scripts/python.exe') -X utf8 desktop/build_exe.py
    if ($LASTEXITCODE -ne 0) { throw '构建失败，请查看上方输出。' }
    foreach ($name in @('项目方演示包.zip','配方智能体demo.zip','工厂配方验收包.zip')) {
        $from = Join-Path $sourceDir $name
        $to = Join-Path $deliveryDir $name
        $expected = (Get-FileHash -LiteralPath $from -Algorithm SHA256).Hash
        Move-Item -LiteralPath $from -Destination $to -Force
        if ((Get-FileHash -LiteralPath $to -Algorithm SHA256).Hash -ne $expected) { throw "文件核对失败 $name" }
    }
    Write-Host '已更新交付文件中的程序、文件夹和三个压缩包。'
} finally { Pop-Location }
