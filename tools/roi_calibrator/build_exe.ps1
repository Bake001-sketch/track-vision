# 打包 RailResidualTool.exe（PyInstaller one-folder）
#
# 用法（在 PowerShell 中）：
#   powershell -ExecutionPolicy Bypass -File tools\roi_calibrator\build_exe.ps1
#   powershell -ExecutionPolicy Bypass -File tools\roi_calibrator\build_exe.ps1 -IncludeSamples
#
# -IncludeSamples 会把 视觉识别/ 样例图一起打进 EXE，便于没有相机时现场演示（体积更大）。
# 产物：dist\RailResidualTool\RailResidualTool.exe
# 数据保存在应用内部：dist\RailResidualTool\data（重新打包时会自动备份/恢复）。

param([switch]$IncludeSamples)

$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$root = Resolve-Path (Join-Path $here "..\..")
$appDir = Join-Path $root "dist\RailResidualTool"
$appData = Join-Path $appDir "data"
$backup = Join-Path $root "dist\_data_backup"

Push-Location $root
try {
    python -m pip install --upgrade pyinstaller opencv-python-headless numpy

    # 重新打包会清空 dist，先把已有数据挪出来
    if (Test-Path $appData) {
        if (Test-Path $backup) { Remove-Item $backup -Recurse -Force }
        Move-Item $appData $backup
        Write-Host "已暂存应用数据：$appData"
    }

    $pyArgs = @(
        "--noconfirm", "--clean",
        "--onedir", "--console",
        "--name", "RailResidualTool",
        "--specpath", "$root\build",
        "--paths", "$root",
        "--add-data", "$here\index.html;tools\roi_calibrator",
        "--add-data", "$here\field.html;tools\roi_calibrator",
        "--add-data", "$here\field.css;tools\roi_calibrator",
        "--add-data", "$here\field.js;tools\roi_calibrator",
        "--add-data", "$here\images;tools\roi_calibrator\images",
        "--add-data", "$here\roi_per_group.json;tools\roi_calibrator"
    )
    if ($IncludeSamples) {
        $pyArgs += @("--add-data", "$root\视觉识别;视觉识别")
    }
    $pyArgs += "$here\app.py"

    python -m PyInstaller @pyArgs

    if (Test-Path $backup) {
        Move-Item $backup $appData
        Write-Host "已恢复应用数据：$appData"
    }

    # 使用说明放在 exe 同级，方便现场直接打开
    $guide = Join-Path $here "使用说明.txt"
    if (Test-Path $guide) {
        Copy-Item $guide (Join-Path $appDir "使用说明.txt") -Force
    }

    Write-Host ""
    Write-Host "打包完成：$appDir\RailResidualTool.exe"
    Write-Host "双击即可运行；数据目录：$appData"
}
finally {
    if ((Test-Path $backup) -and -not (Test-Path $appData)) {
        Move-Item $backup $appData
    }
    Pop-Location
}
