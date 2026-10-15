# tiniping:// 주소를 이 PC의 내 계정에 등록 → 브라우저 버튼으로 도커 켜기/끄기 (관리자 권한 불필요)
$launcher = Join-Path $PSScriptRoot 'tiniping_launcher.bat'
$base = 'HKCU:\Software\Classes\tiniping'
if (-not (Test-Path $base)) { New-Item -Path $base | Out-Null }
Set-ItemProperty -Path $base -Name '(default)' -Value 'URL:Tiniping Docker'
Set-ItemProperty -Path $base -Name 'URL Protocol' -Value ''
$cmd = "$base\shell\open\command"
if (-not (Test-Path $cmd)) { New-Item -Path $cmd -Force | Out-Null }
Set-ItemProperty -Path $cmd -Name '(default)' -Value ('"' + $env:ComSpec + '" /c ""' + $launcher + '" "%1""')
Write-Host "등록 완료: tiniping://start (켜기) · tiniping://stop (끄기)"
