# tiniping:// 등록 해제 (라이브러리 버튼만 안 됨, 도커실행.bat 은 그대로)
$base = 'HKCU:\Software\Classes\tiniping'
if (Test-Path $base) { Remove-Item -Path $base -Recurse; Write-Host '해제 완료' } else { Write-Host '등록돼 있지 않아요' }
